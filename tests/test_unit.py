"""Fast tests, no Docker."""
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skills", "will-it-restore", "scripts"))

from wir import __version__, checks, cli, databases, detect, expect  # noqa: E402
from wir.errors import BENIGN, ENVIRONMENT, FAIL, Errors  # noqa: E402
from wir.util import CannotTest, clean, major  # noqa: E402

PG = "--\n-- PostgreSQL database dump\n--\n\n-- Dumped from database version 17.2\n\nCREATE TABLE a (id int);\n"
PG_END = "--\n-- PostgreSQL database dump complete\n--\n\n"


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path


class Detect(Temp):
    def test_complete_and_truncated_sql(self):
        good = detect.inspect(self.write("a.sql", PG + PG_END), full=True)
        self.assertEqual((good["engine"], good["source_version"], good["complete"]), ("postgres", "17.2", True))
        cut = detect.inspect(self.write("b.sql", PG), full=True)
        self.assertFalse(cut["complete"])
        self.assertIn("cut off", cut["problem"])

    def test_truncated_gzip_keeps_engine(self):
        body = PG + "".join(f"INSERT INTO a VALUES ({i * 7919});\n" for i in range(50000)) + PG_END
        data = gzip.compress(body.encode())
        for size in (len(data) // 2, len(data) - 4):
            info = detect.inspect(self.write("a.sql.gz", data[:size]), full=True)
            self.assertEqual((info["engine"], info["complete"]), ("postgres", False))

    def test_empty(self):
        self.assertIn("empty", detect.inspect(self.write("a.dump", b""))["problem"])
        self.assertIn("empty", detect.inspect(self.write("a.gz", gzip.compress(b"")))["problem"])

    def test_mariadb_and_mysql(self):
        maria = "/*M!999999\\- enable the sandbox mode */ \n-- MariaDB dump 10.19  Distrib 11.4.2-MariaDB\n-- Server version\t11.4.2-MariaDB-ubu2404\n"
        self.assertEqual(detect.inspect(self.write("m.sql", maria))["engine"], "mariadb")
        mysql = "-- MySQL dump 10.13  Distrib 8.4.3, for Linux\n-- Server version\t8.4.3\n-- Dump completed on 2026-12-01  2:00:00\n"
        info = detect.inspect(self.write("n.sql", mysql), full=True)
        self.assertEqual((info["engine"], info["source_version"], info["complete"]), ("mysql", "8.4.3", True))
        self.assertIsNotNone(info["created"])

    def test_tar_end_marker(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            item = tarfile.TarInfo("a.txt")
            item.size = 512
            t.addfile(item, io.BytesIO(b"x" * 512))
        self.assertTrue(detect.inspect(self.write("a.tar", buf.getvalue()), full=True)["complete"])
        # Cut exactly after a member: tar itself reports no error here.
        self.assertFalse(detect.inspect(self.write("b.tar", buf.getvalue()[:1024]), full=True)["complete"])

    def test_roles_ignore_row_data(self):
        dump = b'ALTER TABLE public.a OWNER TO app;\nCOPY public.a (t) FROM stdin;\nGRANT x TO secret_person;\n\\.\nGRANT ALL ON TABLE a TO "Read Only";\nREVOKE ALL ON SCHEMA public FROM PUBLIC;\n'
        self.assertEqual(detect.find_roles(dump.splitlines(True)), ["Read Only", "app"])

    def test_find_skips_migrations_and_symlinks(self):
        backup = self.write("b/a.sql", PG + PG_END)
        self.write("b/001_init.sql", "CREATE TABLE x (id int);")
        os.symlink(backup, os.path.join(self.dir, "b", "link.sql"))
        self.assertEqual([os.path.basename(i["path"]) for i in detect.find([self.dir])], ["a.sql"])


class ErrorPrivacy(unittest.TestCase):
    def feed(self, engine, *lines):
        errors = Errors(engine)
        for line in lines:
            errors.feed(line)
        return errors

    def test_row_values_never_survive(self):
        secret = "jane@example.com"
        cases = {
            "postgres": [
                f'psql:<stdin>:9: ERROR:  22P02: invalid input syntax for type integer: "{secret}"', f"CONTEXT:  COPY users, line 1, column id: \"{secret}\"",
                f'ERROR:  23505: duplicate key value violates unique constraint "users_email_key"', f"DETAIL:  Key (email)=({secret}) already exists.",
                f'ERROR:  42601: syntax error at or near "{secret}"', f"pg_restore: error: something {secret}", f"psql:<stdin>:3: error: invalid command \\{secret}",
            ],
            "mysql": [f"ERROR 1062 (23000) at line 25: Duplicate entry '{secret}' for key 'users.email'", f"ERROR 9999 (HY000) at line 2: {secret}", f"ERROR: {secret}"],
            "files": [f"tar: {secret}: Cannot open: Not permitted", f"tar: {secret}: time stamp 2030 is 9 s in the future"],
        }
        for engine, lines in cases.items():
            for line in lines:
                errors = self.feed(engine, line)
                if engine == "files" and "stamp" in line:
                    continue
                self.assertNotIn("jane", json.dumps([errors.of(k) for k in (BENIGN, FAIL, ENVIRONMENT)]), line)

    def test_classes(self):
        self.assertTrue(self.feed("postgres", 'psql:<stdin>:1: ERROR:  42704: role "app" does not exist').of(BENIGN))
        self.assertTrue(self.feed("postgres", 'psql:<stdin>:1: ERROR:  0A000: extension "postgis" is not available').of(ENVIRONMENT))
        self.assertTrue(self.feed("postgres", "pg_restore: error: could not read from input file: end of file").of(FAIL))
        self.assertTrue(self.feed("postgres", "pg_restore: error: unsupported version (1.16) in file header").of(FAIL))


class Expect(Temp):
    def test_replays_migrations(self):
        files = [
            ("1.sql", "CREATE TABLE users (note text DEFAULT 'CREATE TABLE fake (id int);'); -- CREATE TABLE nope\nCREATE TABLE IF NOT EXISTS \"Orders\" (id int);"),
            ("2.sql", "ALTER TABLE users RENAME TO accounts; ALTER TABLE accounts RENAME COLUMN a TO b; CREATE TEMP TABLE t (id int);"),
            ("3.sql", "CREATE TABLE old (id int); CREATE FUNCTION f() RETURNS void AS $$ CREATE TABLE inner_t (id int); $$ LANGUAGE sql;"),
            ("4.sql", "DROP TABLE IF EXISTS old CASCADE; CREATE TABLE billing.invoices (id int);\n-- migrate:down\nDROP TABLE accounts;"),
            ("5.sql", "CREATE TABLE p1 PARTITION OF accounts FOR VALUES IN (1);"),
        ]
        self.assertEqual(set(expect.tables_from_sql(files)), {(None, "accounts"), (None, "Orders"), ("billing", "invoices")})

    def test_prisma(self):
        text = 'datasource db {\n provider = "postgresql"\n}\nmodel User {\n id Int @id\n @@map("users")\n}\n// model Gone {\n//}\nmodel Post {\n id Int @id\n}\n'
        tables, engine = expect.tables_from_prisma([("schema.prisma", text)])
        self.assertEqual((set(tables), engine), ({(None, "users"), (None, "Post")}, "postgres"))

    def test_sources(self):
        self.write("prisma/schema.prisma", "model A {\n id Int @id\n}\n")
        self.write("prisma/migrations/1/migration.sql", "CREATE TABLE a (id int);")
        self.write("svc/migrations/10_b.sql", "DROP TABLE x;")
        self.write("svc/migrations/9_a.sql", "CREATE TABLE x (id int); CREATE TABLE y (id int);")
        self.write("svc/migrations/9_a.down.sql", "DROP TABLE y;")
        self.write("tests/migrations/1.sql", "CREATE TABLE only_in_tests (id int);")
        got = {s["path"]: {expect.table_name(k) for k in s["tables"]} for s in expect.schema_sources(self.dir)}
        self.assertEqual(got, {"prisma": {"A"}, os.path.join("svc", "migrations"): {"y"}})

    def test_missing_tables_case_rules(self):
        have = [{"schema": "public", "name": "users"}]
        self.assertEqual(expect.missing_tables({(None, "Users"): "f"}, have, "postgres"), [("Users", "f")])
        self.assertEqual(expect.missing_tables({(None, "Users"): "f"}, have, "mysql"), [])

    def test_images(self):
        self.assertEqual(expect.resolve_default("postgres:${PG:-17}"), "postgres:17")
        self.assertEqual(databases.split_image("localhost:5000/pg"), ("localhost:5000/pg", ""))
        info = {"engine": "postgres", "source_version": "16.1"}
        self.assertEqual(databases.choose_image(info, "postgres:17-alpine"), "postgres:17-alpine")
        self.assertEqual(databases.choose_image(info, "evil/postgres:17"), "postgres:16")
        self.assertEqual(databases.choose_image(info, "postgres:${PG}"), "postgres:16")
        self.assertEqual([major("9.6.2", "postgres"), major("17.2", "postgres"), major("8.4.3", "mysql")], ["9.6", "17", "8.4"])


class Age(unittest.TestCase):
    def hours(self, created, mtime):
        info = {"created": created and created * 3600, "mtime": mtime * 3600}
        checks.age(info, {}, checks.Report(), 1000 * 3600)
        return info["age_hours"]

    def test_time_zone_gap_is_ignored_but_copies_are_not(self):
        self.assertEqual(self.hours(991, 999), 1)
        self.assertEqual(self.hours(500, 999), 500)
        self.assertEqual(self.hours(None, 990), 10)


class Render(unittest.TestCase):
    def test_color_changes_nothing_but_color(self):
        result = {"backup": {"path": "/x/a.dump", "size": 1}, "label": "tar archive", "verdict": "FAIL",
                  "checks": [{"status": s, "check": "c", "text": "t"} for s in ("PASS", "INFO", "UNTESTED", "WARN", "FAIL")]}
        plain, color = (cli.render([result], result["checks"], "FAIL", c) for c in (False, True))
        self.assertNotIn("\x1b", plain)
        self.assertNotEqual(plain, color)
        self.assertEqual(re.sub(r"\x1b\[[\d;]*m", "", color), plain)


class Config(Temp):
    def test_rejects_typos(self):
        with self.assertRaises(CannotTest):
            checks.load_config(self.write("c.json", '{"max_age": 3}'))
        with self.assertRaises(CannotTest):
            checks.load_config(self.write("c.json", '{"tables": {"users": 3}}'))
        self.assertEqual(checks.load_config(self.write("c.json", '{"tables": {"users": {"min_rows": 3}}}'))["tables"]["users"], {"min_rows": 3})

    def test_control_characters(self):
        self.assertEqual(clean("a\x1b[2Jb\nc"), "a?[2Jb?c")


class Package(unittest.TestCase):
    def read(self, *path):
        with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
            return json.load(f)

    def test_versions_match(self):
        self.assertEqual({self.read("package.json")["version"], self.read(".claude-plugin", "plugin.json")["version"]}, {__version__})

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_launcher(self):
        def run(*args, **kw):
            return subprocess.run([shutil.which("node"), os.path.join(ROOT, "bin", "will-it-restore.mjs"), *args],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)

        self.assertEqual(run("--version").stdout.strip(), __version__)
        missing = run("/no/such/backup")
        self.assertEqual((missing.returncode, "not a file" in missing.stderr), (2, True))
        no_python = run("--version", env={"PATH": "/nonexistent"})
        self.assertEqual((no_python.returncode, "Python 3.9" in no_python.stderr), (2, True))


if __name__ == "__main__":
    unittest.main()
