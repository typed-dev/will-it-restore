"""Work out from a repository what its backup should contain."""
import json
import os
import re
import subprocess

from .databases import split_image

SKIP = {"node_modules", ".git", "vendor", ".venv", "venv", "dist", "build", ".next", "target", "__pycache__"}
# Test and example trees describe data that is never in a production backup.
SKIP_SCHEMA = {"test", "tests", "__tests__", "examples", "example", "fixtures", "testdata", "e2e"}
MIGRATION_DIRS = {"migrations", "migration", "migrate", "drizzle"}
CACHE = re.compile(r"node_modules|cache|\.next|\.venv|tmp|/run/|sock", re.I)
STATELESS = {"redis", "valkey", "memcached", "nginx", "traefik", "caddy", "prometheus", "grafana/grafana"}
DB_IMAGES = [
    ("postgres", re.compile(r"(^|/)(postgres|postgis|pgvector|timescaledb)(-ha)?$")),
    ("mariadb", re.compile(r"(^|/)mariadb$")),
    ("mysql", re.compile(r"(^|/)mysql(-server)?$")),
    ("mongo", re.compile(r"(^|/)mongo(db)?$")),
]

IDENT = r'(?:"(?:[^"]|"")+"|`[^`]+`|[A-Za-z_][\w$]*)'
NAME = rf"{IDENT}(?:\s*\.\s*{IDENT})?"
CREATE = re.compile(rf"CREATE\s+(?:UNLOGGED\s+|FOREIGN\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?({NAME})(\s+PARTITION\s+OF\b)?", re.I)
DROP = re.compile(rf"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?({NAME}(?:\s*,\s*{NAME})*)", re.I)
RENAME = re.compile(rf"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?({NAME})\s+RENAME\s+(?:TO|AS)\s+({NAME})\s*$", re.I)
RENAME_MYSQL = re.compile(rf"RENAME\s+TABLE\s+({NAME})\s+TO\s+({NAME})", re.I)


def strip_sql(text):
    """Blank out comments, strings and dollar-quoted bodies so only statements remain."""
    pattern = re.compile(
        r"--[^\n]*|/\*(?!!).*?\*/|(\$\w*\$).*?\1|'(?:[^'\\]|''|\\.)*'", re.S)
    return pattern.sub(lambda m: "''" if m[0][0] in "$'" else " ", text)


def split_name(raw):
    parts = []
    for p in re.findall(IDENT, raw):
        parts.append(p[1:-1].replace('""', '"') if p[0] in '"`' else p.lower())
    return (parts[0], parts[1]) if len(parts) > 1 else (None, parts[0])


def natural(path):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", path)]


def forward_part(text):
    """Drop the rollback half of goose, dbmate and sql-migrate files."""
    return re.split(r"^--\s*(?:\+goose\s+Down|migrate:down|\+migrate\s+Down)\b.*$", text, maxsplit=1, flags=re.M | re.I)[0]


def tables_from_sql(files):
    """Replay CREATE, DROP and RENAME in order. files is [(name, text)]."""
    tables = {}
    for file, text in files:
        for statement in strip_sql(forward_part(text)).split(";"):
            statement = statement.strip()
            m = CREATE.search(statement)
            if m and not m[2]:
                tables[split_name(m[1])] = file
            m = DROP.match(statement)
            if m:
                for name in re.findall(NAME, m[1]):
                    tables.pop(split_name(name), None)
            m = RENAME.match(statement) or RENAME_MYSQL.match(statement)
            if m:
                old, new = split_name(m[1]), split_name(m[2])
                if old in tables:
                    del tables[old]
                    tables[(new[0] or old[0], new[1])] = file
    return tables


def tables_from_prisma(files):
    tables, provider = {}, None
    for file, text in files:
        text = re.sub(r"//[^\n]*", "", text)
        m = re.search(r'datasource\s+\w+\s*\{[^}]*?provider\s*=\s*"(\w+)"', text, re.S)
        provider = m[1] if m else provider
        for m in re.finditer(r"^\s*model\s+(\w+)\s*\{(.*?)^\s*\}", text, re.S | re.M):
            mapped = re.search(r'@@map\(\s*(?:name:\s*)?"([^"]+)"', m[2])
            schema = re.search(r'@@schema\(\s*"([^"]+)"', m[2])
            tables[(schema[1] if schema else None, mapped[1] if mapped else m[1])] = file
    return tables, {"postgresql": "postgres", "postgres": "postgres"}.get(provider, provider)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def walk(repo):
    for folder, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        yield folder, dirs, files


def schema_sources(repo):
    """Every place that defines a database schema, as {path, kind, engine, tables}."""
    prisma, sql = {}, {}
    for folder, _, files in walk(repo):
        rel = os.path.relpath(folder, repo)
        parts = [] if rel == "." else rel.split(os.sep)
        if SKIP_SCHEMA & set(parts):
            continue
        for name in sorted(files):
            if name.endswith(".prisma"):
                # Prisma allows splitting a schema over prisma/ and its subfolders.
                root = os.sep.join(parts[: parts.index("prisma") + 1]) if "prisma" in parts else rel
                prisma.setdefault(root, []).append(os.path.join(rel, name))
            elif name.endswith(".sql") and MIGRATION_DIRS & set(parts):
                if re.search(r"(^|[._-])(down|undo|rollback)\.sql$", name, re.I) or re.match(r"U\d", name):
                    continue
                last = max(i for i, p in enumerate(parts) if p in MIGRATION_DIRS)
                sql.setdefault(os.sep.join(parts[: last + 1]), []).append(os.path.join(rel, name))
    sources = []
    for root, files in prisma.items():
        tables, engine = tables_from_prisma([(f, read(os.path.join(repo, f))) for f in files])
        sources.append({"path": root, "kind": "prisma", "engine": engine, "tables": tables})
    for root, files in sql.items():
        if any(root == p or root.startswith(p + os.sep) for p in prisma):
            continue  # schema.prisma already describes the result of these migrations
        files.sort(key=natural)
        texts = [(f, read(os.path.join(repo, f))) for f in files]
        sources.append({"path": root, "kind": "sql", "engine": None, "tables": tables_from_sql(texts)})
    return [s for s in sources if s["tables"]]


def resolve_default(value):
    """postgres:${PG:-17} becomes postgres:17. Without a default the variable stays."""
    return re.sub(r"\$\{\w+:?-([^}$]*)\}", r"\1", value or "")


def compose_facts(repo):
    """Databases and data volumes declared in Compose files."""
    databases, volumes, unread = [], [], []
    for folder, _, files in walk(repo):
        for name in sorted(files):
            if not re.fullmatch(r"(docker-)?compose([.-][\w.-]+)?\.ya?ml", name):
                continue
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, repo)
            # --no-interpolate keeps variables as names, so no secrets are read into the result.
            try:
                r = subprocess.run(["docker", "compose", "-f", path, "config", "--no-interpolate", "--no-path-resolution", "--format", "json"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
                services = json.loads(r.stdout).get("services") or {}
            except (OSError, subprocess.TimeoutExpired, ValueError):
                unread.append(rel)
                continue
            for service, spec in services.items():
                image = resolve_default(spec.get("image"))
                repo_name, tag = split_image(image)
                engine = next((e for e, p in DB_IMAGES if p.search(repo_name)), None)
                if engine:
                    m = re.search(r"\d+(\.\d+)?", tag.replace("pg", ""))
                    databases.append({"service": service, "engine": engine, "image": image, "version": m[0] if m else None, "file": rel})
                    continue
                if repo_name in STATELESS:
                    continue
                for v in spec.get("volumes") or []:
                    source, target = v.get("source") or "", v.get("target") or ""
                    if v.get("type") != "volume" or v.get("read_only") or not source or CACHE.search(source + target):
                        continue
                    volumes.append({"name": source, "target": target, "service": service, "file": rel})
    return databases, volumes, unread


def expectations(repo, schema_from=None):
    repo = os.path.realpath(repo)
    sources = schema_sources(repo)
    if schema_from:
        wanted = os.path.relpath(os.path.join(repo, schema_from), repo)
        sources = [s for s in sources if s["path"] == wanted]
    databases, volumes, unread = compose_facts(repo)
    unique = {}
    for v in volumes:
        unique.setdefault(v["name"], v)
    return {"repo": repo, "sources": sources, "databases": databases, "volumes": list(unique.values()), "unread": unread}


def table_name(key):
    return f"{key[0]}.{key[1]}" if key[0] else key[1]


def missing_tables(expected, restored, engine):
    fold = (lambda s: s) if engine == "postgres" else str.lower
    have = {(fold(t["schema"]), fold(t["name"])) for t in restored}
    bare = {name for _, name in have}
    result = []
    for (schema, name), file in expected.items():
        # MySQL migrations may qualify with the original database name, which a dump does not keep.
        found = fold(name) in bare if not schema or engine != "postgres" else (schema, name) in have
        if not found:
            result.append((table_name((schema, name)), file))
    return sorted(result)
