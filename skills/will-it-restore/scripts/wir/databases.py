"""Restore a database dump in the sandbox and count what came back."""
import json
import re
import time

from .detect import find_roles
from .errors import Errors
from .sandbox import Sandbox
from .util import CannotTest, major

FRESH_NAMES = (
    "created_at", "updated_at", "inserted_at", "modified_at", "createdat", "updatedat", "insertedat", "modifiedat",
    "created", "updated", "modified", "created_on", "updated_on", "date_created", "date_updated", "date_joined",
    "last_modified", "timestamp",
)
# Other images named in a repository are not trusted enough to run automatically.
KNOWN_IMAGES = {
    "postgres": ("postgres", "postgis/postgis", "pgvector/pgvector", "timescale/timescaledb"),
    "mysql": ("mysql",),
    "mariadb": ("mariadb",),
}
DEFAULT_IMAGES = {"postgres": "postgres:18", "mysql": "mysql:8.4", "mariadb": "mariadb:11.4"}


def split_image(image):
    name = image.split("@")[0]
    repo, _, tag = name.rpartition(":")
    if not repo or "/" in tag:
        repo, tag = name, ""
    for prefix in ("docker.io/library/", "docker.io/", "library/"):
        if repo.startswith(prefix):
            repo = repo[len(prefix):]
    return repo, tag


def choose_image(info, declared):
    """Prefer what the project runs, so the test answers 'does it restore there?'."""
    engine = info["engine"]
    if declared and "$" not in declared and split_image(declared)[0] in KNOWN_IMAGES[engine]:
        return declared
    version = major(info["source_version"], engine)
    return f"{engine}:{version}" if version else DEFAULT_IMAGES[engine]


def qi(name):
    return '"' + name.replace('"', '""') + '"'


def qb(name):
    return "`" + name.replace("`", "``") + "`"


class Postgres:
    env = ("POSTGRES_HOST_AUTH_METHOD=trust",)
    data_dir = "/var/lib/postgresql"

    def __init__(self, box, info):
        self.box, self.info = box, info

    def sql(self, query, db="postgres"):
        r = self.box.run("psql", "-XAtq", "-U", "postgres", "-d", db, "-f", "-", stdin=query)
        return r.stdout.splitlines()

    def ready(self):
        # The image's first-run server listens only on the socket, so TCP means the real one is up.
        self.box.wait_ready("pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres")

    def version(self):
        return "postgres", "".join(self.sql("SHOW server_version")).split(" ")[0]

    def prepare(self):
        if self.info["kind"] == "pg-archive":
            reader = "gunzip -c /backup/in | pg_restore" if self.info["compressed"] else "pg_restore"
            source = "" if self.info["compressed"] else " /backup/in"
            r = self.box.run("bash", "-c", f"{reader} --schema-only -f -{source} 2>/dev/null")
            self.info["roles"] = find_roles(r.stdout.encode().splitlines(keepends=True))
        roles = "".join(f"CREATE ROLE {qi(r)};\n" for r in self.info["roles"])
        self.sql(roles + "CREATE DATABASE restored TEMPLATE template0;")

    def restore(self, errors):
        psql = "psql -Xq -v VERBOSITY=verbose -U postgres -d restored"
        archive, gz = self.info["kind"] == "pg-archive", self.info["compressed"]
        steps = (["gunzip -c /backup/in"] if gz else []) + (["pg_restore -f -" + ("" if gz else " /backup/in")] if archive else [])
        pipeline = " | ".join(steps + [psql]) + (" < /backup/in" if not steps else "")
        return self.box.restore(f'{pipeline} >/dev/null; echo "${{PIPESTATUS[@]}}"', errors)

    def tables(self, wanted):
        result = []
        for db in self.sql("SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate ORDER BY 1"):
            listed = self.sql("""
                SELECT json_build_array(n.nspname, c.relname, (
                  SELECT coalesce(json_agg(a.attname), '[]') FROM pg_attribute a
                  WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                    AND a.atttypid IN ('timestamp'::regtype, 'timestamptz'::regtype, 'date'::regtype)))
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
                  AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_t'
                  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')
                ORDER BY 1::text""", db)
            tables = []
            for line in listed:
                schema, name, dates = json.loads(line)
                tables.append({"schema": schema, "name": name, "dates": pick_dates(schema, name, dates, wanted)})
            queries = []
            for i, t in enumerate(tables):
                newest = [f"extract(epoch FROM max({qi(d)}) FILTER (WHERE {qi(d)} BETWEEN '1980-01-01' AND now() + interval '1 day'))"
                          for d in t["dates"]]
                fresh = f"greatest({', '.join(newest)})" if newest else "NULL"
                queries.append(f"SELECT {i}, count(*), {fresh} FROM {qi(t['schema'])}.{qi(t['name'])};")
            fill(tables, self.sql("\n".join(queries), db), "|")
            result += [dict(t, database=db) for t in tables]
        return result


class MySQL:
    env = ("MYSQL_ALLOW_EMPTY_PASSWORD=yes", "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=yes")
    data_dir = "/var/lib/mysql"
    client = 'C=$(command -v mariadb || command -v mysql); '

    def __init__(self, box, info):
        self.box, self.info = box, info

    def sql(self, query):
        return self.box.run("bash", "-c", self.client + '"$C" -uroot -N -B --force', stdin=query).stdout.splitlines()

    def ready(self):
        self.box.wait_ready("bash", "-c", '"$(command -v mariadb-admin || command -v mysqladmin)" -uroot -h127.0.0.1 --silent ping')

    def version(self):
        version = "".join(self.sql("SELECT VERSION()"))
        return "mariadb" if "mariadb" in version.lower() else "mysql", re.match(r"[\d.]*", version)[0]

    def prepare(self):
        self.sql("CREATE DATABASE restored;")

    def restore(self, errors):
        client = '"$C" -uroot --binary-mode --force -D restored'
        pipeline = f"gunzip -c /backup/in | {client}" if self.info["compressed"] else f"{client} < /backup/in"
        return self.box.restore(f'{self.client}{pipeline} >/dev/null; echo "${{PIPESTATUS[@]}}"', errors)

    def tables(self, wanted):
        def text(value):
            return bytes.fromhex(value).decode("utf-8", "replace")

        system = "('mysql', 'sys', 'information_schema', 'performance_schema')"
        tables = {}
        for line in self.sql(f"""SELECT HEX(table_schema), HEX(table_name) FROM information_schema.tables
                WHERE table_type = 'BASE TABLE' AND table_schema NOT IN {system} ORDER BY 1, 2;"""):
            schema, name = (text(v) for v in line.split("\t"))
            tables[schema, name] = []
        for line in self.sql(f"""SELECT HEX(table_schema), HEX(table_name), HEX(column_name) FROM information_schema.columns
                WHERE data_type IN ('datetime', 'timestamp', 'date') AND table_schema NOT IN {system};"""):
            schema, name, column = (text(v) for v in line.split("\t"))
            if (schema, name) in tables:
                tables[schema, name].append(column)
        rows = [{"database": s, "schema": s, "name": n, "dates": pick_dates(s, n, d, wanted)} for (s, n), d in tables.items()]
        queries = []
        for i, t in enumerate(rows):
            newest = [f"COALESCE(UNIX_TIMESTAMP(MAX(CASE WHEN {qb(d)} BETWEEN '1980-01-01' AND NOW() + INTERVAL 1 DAY THEN {qb(d)} END)), 0)"
                      for d in t["dates"]]
            fresh = "NULL" if not newest else newest[0] if len(newest) == 1 else f"GREATEST({', '.join(newest)})"
            queries.append(f"SELECT {i}, COUNT(*), {fresh} FROM {qb(t['schema'])}.{qb(t['name'])};")
        fill(rows, self.sql("\n".join(queries)), "\t")
        return rows


def pick_dates(schema, name, dates, wanted):
    chosen = wanted.get(name) or wanted.get(f"{schema}.{name}")
    if chosen:
        return [chosen] if chosen in dates else []
    return [d for d in dates if d.lower() in FRESH_NAMES]


def fill(tables, lines, sep):
    """rows stays None for a table that could not be read."""
    for t in tables:
        t.update(rows=None, newest=None)
    for line in lines:
        index, rows, newest = line.split(sep)
        tables[int(index)]["rows"] = int(rows)
        if newest not in ("", "NULL") and float(newest) > 0:
            tables[int(index)]["newest"] = float(newest)


def restore_database(info, image, limits, freshness):
    engine_class = Postgres if info["engine"] == "postgres" else MySQL
    errors = Errors(info["engine"])
    with Sandbox(image, info["path"], engine_class.data_dir, env=engine_class.env, **limits) as box:
        started = time.monotonic()
        db = engine_class(box, info)
        db.ready()
        startup = time.monotonic() - started
        engine, version = db.version()
        db.prepare()
        seconds, codes = db.restore(errors)
        tables = db.tables(freshness)
        box.check_alive()
        if not version:
            raise CannotTest("could not query the database in the container")
    return {"image": image, "engine": engine, "server_version": version, "startup_seconds": round(startup, 1),
            "restore_seconds": round(seconds, 1), "exit_codes": codes, "tables": tables}, errors
