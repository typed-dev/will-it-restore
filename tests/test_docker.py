"""End-to-end tests against real databases, on synthetic data only.

Each class is independent: run them in parallel with tests/run.sh.
"""
import gzip
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "skills", "will-it-restore", "scripts", "will_it_restore.py")
sys.path.insert(0, os.path.dirname(SCRIPT))

from wir.sandbox import Sandbox  # noqa: E402

SECRET = "jane.secret@example.test"
PG_SCHEMA = f"""
CREATE ROLE app; CREATE EXTENSION pgcrypto;
CREATE TABLE users (id int PRIMARY KEY, email text UNIQUE, created_at timestamptz);
CREATE TABLE "Orders" (id int PRIMARY KEY, user_id int REFERENCES users, created_at timestamp);
CREATE TABLE audit_log (id int);
CREATE TABLE events (id int, day date) PARTITION BY RANGE (day);
CREATE TABLE events_all PARTITION OF events DEFAULT;
ALTER TABLE users OWNER TO app; GRANT SELECT ON "Orders" TO app;
INSERT INTO users SELECT i, 'user' || i || '@example.test', now() - interval '1 hour' FROM generate_series(1, 5000) i;
UPDATE users SET email = '{SECRET}' WHERE id = 7;
INSERT INTO "Orders" SELECT i, i, now() - interval '2 hours' FROM generate_series(1, 3000) i;
INSERT INTO events SELECT i, current_date FROM generate_series(1, 10) i;
"""
MY_SCHEMA = f"""
CREATE DATABASE shop; USE shop;
CREATE TABLE users (id int PRIMARY KEY, email varchar(200) UNIQUE, created_at datetime);
CREATE TABLE audit_log (id int);
INSERT INTO users VALUES (1, '{SECRET}', NOW() - INTERVAL 1 HOUR), (2, 'b@example.test', NOW() - INTERVAL 2 HOUR);
CREATE DATABASE empty_db;
"""


def sh(*args, stdin=None, check=True):
    r = subprocess.run(args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and r.returncode:
        raise AssertionError(r.stderr.decode()[-800:])
    return r.stdout


class Zeros:
    """A large file that costs no memory."""

    def __init__(self, size):
        self.size = size

    def __len__(self):
        return self.size

    def read(self, n):
        return bytes(n)


def cut(data, share=0.6):
    return data[: int(len(data) * share)]


class Case(unittest.TestCase):
    source_image = None

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = tmp.name
        if cls.source_image:
            name = f"wir-test-{uuid.uuid4().hex[:10]}"
            cls.addClassCleanup(sh, "docker", "rm", "-f", "-v", name, check=False)
            sh("docker", "run", "-d", "--network", "none", "--memory", "1g", "--name", name, "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
               "-e", "MYSQL_ALLOW_EMPTY_PASSWORD=yes", "-e", "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=yes", cls.source_image)
            cls.source = name

    @classmethod
    def wait(cls, *probe):
        for _ in range(240):
            if subprocess.run(["docker", "exec", cls.source, *probe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                return
            time.sleep(0.5)
        raise AssertionError("source database did not start")

    def file(self, name, data):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def verify(self, *args, code=0):
        out = os.path.join(self.dir, uuid.uuid4().hex + ".json")
        r = subprocess.run([sys.executable, SCRIPT, "verify", *args, "--memory", "1g", "--json", out], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        with open(out) as f:
            raw = f.read()
        self.assertNotIn("jane", r.stdout + r.stderr + raw)
        self.result = json.loads(raw)
        return r.stdout

    def status(self, check, index=0):
        return next((c["status"] for c in self.result["results"][index]["checks"] if c["check"] == check), None)


class PostgresTest(Case):
    source_image = "postgres:17"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wait("pg_isready", "-q", "-h", "127.0.0.1")
        cls.psql("CREATE DATABASE shop", "postgres")
        cls.psql("CREATE DATABASE nothing", "postgres")
        cls.psql(PG_SCHEMA, "shop")
        cls.custom, cls.plain, cls.nothing = cls.dump("-Fc", "shop"), cls.dump("-Fp", "shop"), cls.dump("-Fp", "nothing")

    @classmethod
    def psql(cls, sql, db):
        sh("docker", "exec", "-i", cls.source, "psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", db, stdin=sql.encode())

    @classmethod
    def dump(cls, *args):
        return sh("docker", "exec", cls.source, "pg_dump", "-U", "postgres", *args)

    def test_good_custom_and_repo_comparison(self):
        path = self.file("good/shop.dump", self.custom)
        before = hashlib.sha256(self.custom).hexdigest()
        self.file("repo/migrations/1.sql", b'CREATE TABLE users (id int); CREATE TABLE "Orders" (id int); CREATE TABLE audit_log (id int); CREATE TABLE events (id int); CREATE TABLE invoices (id int);')
        self.file("repo/compose.yaml", b"services:\n  db:\n    image: postgres:${PG:-17}\n  web:\n    image: app\n    volumes: [uploads:/app/uploads]\nvolumes:\n  uploads:\n")
        out = self.verify(path, "--repo", os.path.join(self.dir, "repo"))
        self.assertIn("invoices", out)
        self.assertIn("volume uploads", out)
        self.assertEqual(self.result["verdict"], "WARN")
        restore = self.result["results"][0]["restore"]
        self.assertEqual({t["name"]: t["rows"] for t in restore["tables"]}, {"users": 5000, "Orders": 3000, "audit_log": 0, "events": 10})
        self.assertEqual([m["table"] for m in restore["missing_tables"]], ["invoices"])
        self.assertEqual((self.status("restore"), self.status("data freshness"), self.status("version")), ("PASS",) * 3)
        self.assertEqual(self.result["results"][0]["backup"]["roles"], ["app"])
        with open(path, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), before)

    def test_good_plain_gzip_passes_with_config(self):
        path = self.file("plain.sql.gz", gzip.compress(self.plain))
        config = self.file("c.json", json.dumps({"tables": {"users": {"min_rows": 5000}, "Orders": {"min_rows": 1}}, "allow_empty": ["audit_log"], "max_data_age_hours": 24}).encode())
        self.verify(path, "--config", config)
        self.assertEqual(self.result["verdict"], "PASS")
        strict = self.file("d.json", b'{"tables": {"users": {"min_rows": 5001}, "gone": {}}}')
        self.verify(path, "--config", strict, code=1)
        self.assertEqual(self.status("expected tables"), "FAIL")

    def test_gzipped_custom(self):
        self.verify(self.file("shop.dump.gz", gzip.compress(self.custom)))
        self.assertEqual(self.status("restore"), "PASS")

    def test_other_pg_formats(self):
        self.psql("CREATE DATABASE odd", "postgres")
        self.psql("""CREATE TABLE "we""ird na|me" (id int); INSERT INTO "we""ird na|me" VALUES (1);
                     CREATE SCHEMA s2; CREATE TABLE s2.t (id int, updated_at date);
                     INSERT INTO s2.t VALUES (1, 'infinity'), (2, current_date);""", "odd")
        cluster = sh("docker", "exec", self.source, "pg_dumpall", "-U", "postgres")
        for name, data in (("odd.tar", self.dump("-Ft", "odd")), ("create.sql", self.dump("--create", "odd")), ("all.sql", cluster)):
            with self.subTest(name):
                self.verify(self.file(name, data))
                self.assertEqual((self.status("restore"), self.status("data freshness")), ("PASS", "PASS"))
                rows = {t["name"]: t["rows"] for t in self.result["results"][0]["restore"]["tables"]}
                self.assertEqual((rows['we"ird na|me'], rows["t"]), (1, 2))

    def test_truncated(self):
        self.verify(self.file("cut.dump", cut(self.custom)), code=1)
        self.assertEqual(self.status("restore"), "FAIL")
        self.verify(self.file("cut.sql", cut(self.plain)), code=1)
        self.assertEqual(self.status("integrity"), "FAIL")
        self.verify(self.file("cut.sql.gz", cut(gzip.compress(self.plain))), code=1)
        self.assertEqual(self.status("integrity"), "FAIL")

    def test_empty(self):
        self.verify(self.file("zero.sql", b""), code=1)
        self.verify(self.file("nothing.sql", self.nothing), code=1)
        self.assertEqual(self.status("tables"), "FAIL")
        self.verify(self.file("schema.sql", self.dump("-s", "shop")), code=1)
        self.assertEqual(self.status("rows"), "FAIL")

    def test_stale(self):
        path = self.file("old.sql", self.plain)
        old = time.time() - 40 * 86400
        os.utime(path, (old, old))
        self.verify(path)
        self.assertEqual(self.status("backup age"), "WARN")
        self.verify(path, "--config", self.file("e.json", b'{"max_backup_age_hours": 26}'), code=1)
        self.assertEqual(self.status("backup age"), "FAIL")

    def test_broken_row_does_not_leak(self):
        lines = self.plain.decode().splitlines(keepends=True)
        row = next(line for line in lines if SECRET in line)
        lines.insert(lines.index(row), row)
        self.verify(self.file("dup.sql", "".join(lines).encode()), code=1)
        self.assertEqual(self.status("restore"), "FAIL")

    def test_stale_data_in_fresh_backup(self):
        self.psql("CREATE DATABASE stale", "postgres")
        self.psql("CREATE TABLE t (id int, created_at timestamptz); INSERT INTO t VALUES (1, now() - interval '90 days')", "stale")
        path = self.file("stale.dump", self.dump("-Fc", "stale"))
        self.verify(path)
        self.assertEqual(self.status("data freshness"), "WARN")
        self.verify(path, "--config", self.file("f.json", b'{"max_data_age_hours": 48}'), code=1)


class PostgresVersionTest(PostgresTest):
    """Dumps made by 17, restored where production runs 14."""

    def test_custom_is_unreadable(self):
        out = self.verify(self.file("v.dump", self.custom), "--image", "postgres:14", code=1)
        self.assertIn("unsupported version", out)
        self.assertEqual(self.status("version"), "WARN")

    def test_plain_restores_with_warning(self):
        self.verify(self.file("v.sql", self.plain), "--image", "postgres:14")
        self.assertEqual((self.status("restore"), self.status("version")), ("PASS", "WARN"))

    def test_missing_extension_is_not_blamed_on_backup(self):
        sql = self.plain.replace(b"CREATE EXTENSION IF NOT EXISTS pgcrypto", b"CREATE EXTENSION IF NOT EXISTS postgis")
        self.verify(self.file("ext.sql", sql), code=2)
        self.assertEqual(self.result["verdict"], "UNTESTED")


# The version class only reuses the fixtures.
for _name in [n for n in vars(PostgresTest) if n.startswith("test_")]:
    setattr(PostgresVersionTest, _name, None)


class MySQLBase:
    dump_tool = admin = client = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wait(cls.admin, "-uroot", "-h127.0.0.1", "ping")
        sh("docker", "exec", "-i", cls.source, cls.client, "-uroot", stdin=MY_SCHEMA.encode())
        cls.good = sh("docker", "exec", cls.source, cls.dump_tool, "-uroot", "shop")

    def test_good(self):
        self.verify(self.file("shop.sql.gz", gzip.compress(self.good)))
        restore = self.result["results"][0]["restore"]
        self.assertEqual({t["name"]: t["rows"] for t in restore["tables"]}, {"users": 2, "audit_log": 0})
        self.assertEqual((self.status("restore"), self.status("data freshness"), self.status("version")), ("PASS",) * 3)
        self.assertEqual(self.result["results"][0]["backup"]["engine"], self.engine)

    def test_truncated(self):
        self.verify(self.file("cut.sql", cut(self.good)), code=1)
        self.assertEqual(self.status("integrity"), "FAIL")

    def test_all_databases(self):
        self.verify(self.file("all.sql", sh("docker", "exec", self.source, self.dump_tool, "-uroot", "--all-databases")))
        self.assertEqual(self.status("restore"), "PASS")
        self.assertEqual(len(self.result["results"][0]["restore"]["tables"]), 2)

    def test_empty(self):
        self.verify(self.file("e.sql", sh("docker", "exec", self.source, self.dump_tool, "-uroot", "empty_db")), code=1)
        self.assertEqual(self.status("tables"), "FAIL")

    def test_duplicate_does_not_leak(self):
        self.verify(self.file("dup.sql", self.good.replace(b"(2,'b@example.test'", b"(2,'" + SECRET.encode() + b"'")), code=1)
        self.assertEqual(self.status("restore"), "FAIL")


class MySQLTest(MySQLBase, Case):
    source_image, engine = "mysql:8.4", "mysql"
    dump_tool, admin, client = "mysqldump", "mysqladmin", "mysql"

    def test_wrong_engine(self):
        self.verify(self.file("w.sql", self.good), "--image", "mariadb:11.4")
        self.assertEqual(self.status("version"), "WARN")


class MariaDBTest(MySQLBase, Case):
    source_image, engine = "mariadb:11.4", "mariadb"
    dump_tool, admin, client = "mariadb-dump", "mariadb-admin", "mariadb"


class FilesBase(Case):
    def tar(self, files, mode="w:gz"):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode=mode) as t:
            for name, data in files.items():
                item = tarfile.TarInfo(name)
                item.size, item.mtime = len(data), int(time.time())
                t.addfile(item, data if isinstance(data, Zeros) else io.BytesIO(data))
        return buf.getvalue()


class FilesTest(FilesBase):
    def test_good_covers_volume(self):
        path = self.file("files.tar.gz", self.tar({"uploads/a.png": os.urandom(5000), "uploads/b.png": b"x", "db.sql": b"--"}))
        self.file("r/compose.yml", b"services:\n  web:\n    image: app\n    volumes: [uploads:/srv/uploads, media:/srv/media]\nvolumes: {uploads: {}, media: {}}\n")
        out = self.verify(path, "--repo", os.path.join(self.dir, "r"), "--config", self.file("p.json", b'{"required_paths": ["uploads/a.png"]}'))
        self.assertIn("volume media", out)
        self.assertNotIn("volume uploads", out)
        self.assertEqual((self.status("files"), self.status("expected paths")), ("PASS", "PASS"))

    def test_broken(self):
        good = self.tar({f"f{i}": os.urandom(4000) for i in range(50)})
        self.verify(self.file("cut.tar.gz", cut(good)), code=1)
        self.assertEqual(self.status("integrity"), "FAIL")
        self.verify(self.file("none.tar.gz", self.tar({})), code=1)
        self.verify(self.file("m.tar", self.tar({"a": b"1"}, "w")), "--config", self.file("q.json", b'{"required_paths": ["uploads"]}'), code=1)
        self.assertEqual(self.status("expected paths"), "FAIL")

    def test_sandbox_is_isolated(self):
        path = self.file("odd, name.tar", self.tar({"a": b"1"}, "w"))
        with Sandbox("debian:stable-slim", os.path.realpath(path), "/restore", command=("sleep", "60"), volumes=("/restore",)) as box:
            spec = json.loads(sh("docker", "inspect", box.cid))[0]
            host = spec["HostConfig"]
            self.assertEqual((host["NetworkMode"], host["PortBindings"] or {}, host["Privileged"]), ("none", {}, False))
            self.assertEqual((host["Memory"], host["NanoCpus"], host["PidsLimit"], host["CapDrop"]), (2 << 30, 2 * 10**9, 512, ["ALL"]))
            self.assertEqual([m["RW"] for m in spec["Mounts"] if m["Destination"] == "/backup/in"], [False])
            self.assertNotEqual(box.run("sh", "-c", "echo x >> /backup/in").returncode, 0)
            volume = next(m["Name"] for m in spec["Mounts"] if m["Type"] == "volume")
        self.assertNotIn(volume, sh("docker", "volume", "ls", "-q").decode())
        self.assertNotIn(box.name, sh("docker", "ps", "-a", "--format", "{{.Names}}").decode())


class LimitsTest(FilesBase):
    def test_time_and_disk_limits_are_not_failures(self):
        path = self.file("big.tar.gz", self.tar({"zeros": Zeros(1500 << 20)}))
        self.verify(path, "--max-disk-gb", "1", "--cpus", "0.2", code=2)
        self.assertIn("grew past 1 GB", json.dumps(self.result))
        self.verify(path, "--timeout", "1", "--cpus", "0.1", code=2)
        self.assertIn("time limit", json.dumps(self.result))

    def test_cleanup_after_kill(self):
        path = self.file("killed.tar.gz", self.tar({"zeros": Zeros(300 << 20)}))
        proc = subprocess.Popen([sys.executable, SCRIPT, "verify", path, "--cpus", "0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        mine = ["docker", "ps", "-q", "--filter", f"label=will-it-restore.pid={proc.pid}"]
        for _ in range(100):
            if sh(*mine):
                break
            time.sleep(0.2)
        cid = sh(*mine).decode().strip()
        self.assertTrue(cid)
        self.assertNotIn(cid, sh(sys.executable, SCRIPT, "cleanup").decode())
        proc.kill()
        proc.wait()
        self.assertIn(cid, sh(sys.executable, SCRIPT, "cleanup").decode())
        # Removed directly: cleanup --yes could also take leftovers of other runs.
        sh("docker", "rm", "-f", "-v", cid)

    def sigterm(self, *command):
        path = self.file(f"{uuid.uuid4().hex}.tar.gz", self.tar({"zeros": Zeros(300 << 20)}))
        proc = subprocess.Popen([*command, "verify", path, "--cpus", "0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def mine():
            # Matched by the mounted file, since the launcher hides the script's own process id.
            ids = sh("docker", "ps", "-aq", "--filter", "label=will-it-restore.run").decode().split()
            return [i for i in ids if os.path.basename(path) in sh("docker", "inspect", i, check=False).decode()]

        for _ in range(100):
            if mine():
                break
            time.sleep(0.2)
        self.assertTrue(mine())
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(60), 143)
        self.assertEqual(mine(), [])

    def test_sigterm_removes_container(self):
        self.sigterm(sys.executable, SCRIPT)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_sigterm_through_npm_launcher(self):
        self.sigterm(shutil.which("node"), os.path.join(ROOT, "bin", "will-it-restore.mjs"))


if __name__ == "__main__":
    unittest.main()
