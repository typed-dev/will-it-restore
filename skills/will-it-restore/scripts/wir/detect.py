"""Work out what a backup file is without running anything from it."""
import calendar
import gzip
import hashlib
import io
import os
import re
import tarfile
import time
import zlib

from .util import clean

GZIP_ERRORS = (EOFError, zlib.error, gzip.BadGzipFile)
OTHER_COMPRESSION = {b"BZh": "bzip2", b"\xfd7zXZ\x00": "xz", b"\x28\xb5\x2f\xfd": "zstd", b"PK\x03\x04": "zip"}
ROLE = rb'(?:"(?:[^"]|"")+"|[A-Za-z_][\w$]*)'
ROLE_PATTERNS = [
    re.compile(rb"^ALTER .* OWNER TO (" + ROLE + rb");"),
    re.compile(rb"^CREATE SCHEMA .*AUTHORIZATION (" + ROLE + rb");"),
    re.compile(rb"^ALTER DEFAULT PRIVILEGES FOR ROLE (" + ROLE + rb") "),
    re.compile(rb"^(?:GRANT|ALTER DEFAULT PRIVILEGES) .* TO (" + ROLE + rb")(?: WITH GRANT OPTION)?;"),
    re.compile(rb"^REVOKE .* FROM (" + ROLE + rb");"),
    re.compile(rb"^CREATE POLICY .*? TO (" + ROLE + rb")(?: |;)"),
]
NOT_ROLES = {"PUBLIC", "CURRENT_USER", "SESSION_USER", "CURRENT_ROLE", "postgres"}


def open_backup(path, compressed):
    return gzip.open(path, "rb") if compressed else open(path, "rb")


def find_roles(lines):
    """Role names used by ownership and grants. Skips COPY data, which is user content."""
    roles, in_copy = set(), False
    for line in lines:
        if in_copy:
            in_copy = line.rstrip(b"\r\n") != b"\\."
            continue
        if line.startswith(b"COPY ") and line.rstrip().endswith(b"FROM stdin;"):
            in_copy = True
            continue
        if line[:6] not in (b"ALTER ", b"CREATE", b"GRANT ", b"REVOKE"):
            continue
        for pattern in ROLE_PATTERNS:
            m = pattern.match(line)
            if m:
                raw = m[1].decode("utf-8", "replace")
                role = raw[1:-1].replace('""', '"') if raw[0] == '"' else raw
                if raw not in NOT_ROLES and not role.startswith("pg_"):
                    roles.add(role)
    return sorted(roles)


def parse_pg_archive(data):
    """Read the pg_dump archive header: creation time and versions."""
    f = io.BytesIO(data)

    def byte():
        b = f.read(1)
        if not b:
            raise ValueError("header is cut off")
        return b[0]

    if f.read(5) != b"PGDMP":
        raise ValueError("not a pg_dump archive")
    fmt = (byte(), byte(), byte())
    int_size = byte()
    byte()  # offset size
    byte()  # archive format

    def integer():
        negative = byte()
        value = sum(byte() << (8 * i) for i in range(int_size))
        return -value if negative else value

    def string():
        size = integer()
        if size < 0:
            return ""
        value = f.read(size)
        if len(value) != size:
            raise ValueError("header is cut off")
        return value.decode("utf-8", "replace")

    byte() if fmt >= (1, 15, 0) else integer()  # compression
    sec, minute, hour, day, month, year, _dst = (integer() for _ in range(7))
    string()  # database name
    server, client = string(), string()
    return {
        "source_version": clean(server.split(" ")[0], 30),
        "tool_version": clean(client.split(" ")[0], 30),
        "created": calendar.timegm((year + 1900, month + 1, day, hour, minute, sec)),
    }


def _sql_info(head):
    text = head.decode("utf-8", "replace")

    def grab(pattern):
        m = re.search(pattern, text, re.M)
        return clean(m[1], 30) if m else None

    if "-- PostgreSQL database" in text:
        return {
            "engine": "postgres", "has_header": True,
            "source_version": grab(r"^-- Dumped from database version (\d[\w.]*)"),
            "tool_version": grab(r"^-- Dumped by pg_dump version (\d[\w.]*)"),
        }
    if re.search(r"^-- (MySQL|MariaDB) dump ", text, re.M):
        server = grab(r"^-- Server version\s+(\d\S*)") or ""
        maria = "mariadb" in server.lower() or (not server and "-- MariaDB dump" in text)
        version = re.match(r"[\d.]+", server)
        return {
            "engine": "mariadb" if maria else "mysql", "has_header": True,
            "source_version": version[0].rstrip(".") if version else None,
            "tool_version": None,
        }
    engine = None
    if re.search(r"pg_catalog|^COPY .* FROM stdin;|^SET (statement_timeout|client_encoding)", text, re.M):
        engine = "postgres"
    elif re.search(r"ENGINE=|^(CREATE TABLE|INSERT INTO|DROP TABLE IF EXISTS) `|/\*!\d{5}", text, re.M):
        engine = "mysql"
    return {"engine": engine, "has_header": False, "source_version": None, "tool_version": None}


def inspect(path, full=False):
    """Identify one file. full=True reads it to the end to catch truncation."""
    path = os.path.realpath(path)
    stat = os.stat(path)
    info = {
        "path": path, "size": stat.st_size, "mtime": stat.st_mtime, "kind": "unknown", "engine": None,
        "compressed": False, "source_version": None, "tool_version": None, "created": None,
        "complete": None, "problem": None, "roles": [],
    }
    if stat.st_size == 0:
        info["problem"] = "the file is empty (0 bytes)"
        return info
    with open(path, "rb") as f:
        magic = f.read(8)
    for prefix, name in OTHER_COMPRESSION.items():
        if magic.startswith(prefix):
            info.update(kind="unsupported", detail=name)
            return info
    info["compressed"] = magic.startswith(b"\x1f\x8b")
    try:
        with open_backup(path, info["compressed"]) as f:
            head = f.read1(65536) if info["compressed"] else f.read(65536)
            while info["compressed"] and len(head) < 65536:
                chunk = f.read1(65536 - len(head))
                if not chunk:
                    break
                head += chunk
    except GZIP_ERRORS:
        head = _salvage(path)
        info["problem"] = "the gzip stream is cut off or corrupt"
        info["complete"] = False
    _classify(info, head)
    if full:
        info["sha256"] = _sha256(path)
        if info["problem"] is None:
            _read_to_end(info)
    return info


def _salvage(path):
    with open(path, "rb") as f:
        try:
            return zlib.decompressobj(31).decompress(f.read(65536), 65536)
        except zlib.error:
            return b""


def _classify(info, head):
    if not head:
        info["problem"] = info["problem"] or "the archive is empty"
        return
    if head.startswith(b"PGDMP"):
        info.update(kind="pg-archive", engine="postgres")
        try:
            info.update(parse_pg_archive(head))
        except ValueError as e:
            info.update(problem=f"the pg_dump archive {e}", complete=False)
        return
    try:
        member = tarfile.TarInfo.frombuf(head[:512], "utf-8", "surrogateescape")
        info["kind"] = "files"
        if member.name == "toc.dat":
            info.update(kind="pg-archive", engine="postgres")
            info.update(parse_pg_archive(head[512:]))
        return
    except (tarfile.HeaderError, ValueError):
        pass
    if b"\0" in head[:4096]:
        # An all-zero start is what an empty tar archive or a sparse, failed write looks like.
        if not head.strip(b"\0"):
            info["problem"] = "the file contains only zero bytes or an empty archive"
        return
    sql = _sql_info(head)
    if sql["engine"] or re.search(rb"^\s*(CREATE|INSERT|SET|BEGIN|DROP)\s", head, re.M | re.I):
        info["kind"] = "sql"
        info.update(sql)


def _read_to_end(info):
    tail = b""
    try:
        with open_backup(info["path"], info["compressed"]) as f:
            if info["kind"] == "sql" and info["engine"] == "postgres":
                def lines():
                    nonlocal tail
                    for line in iter(lambda: f.readline(1 << 20), b""):
                        tail = (tail + line)[-4096:]
                        yield line
                info["roles"] = find_roles(lines())
            else:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    tail = (tail + chunk)[-4096:]
    except GZIP_ERRORS:
        info.update(problem="the gzip stream is cut off or corrupt", complete=False)
        return
    if info["kind"] == "sql" and info.get("has_header"):
        info["complete"] = b"dump complete" in tail or b"-- Dump completed" in tail
        m = re.search(rb"-- Dump completed on (\d{4}-\d\d-\d\d +\d{1,2}:\d\d:\d\d)", tail)
        if m:
            info["created"] = calendar.timegm(time.strptime(" ".join(m[1].decode().split()), "%Y-%m-%d %H:%M:%S"))
        if not info["complete"]:
            info["problem"] = "the dump has no end marker, so it was cut off before the dump tool finished"
    elif info["kind"] == "files":
        info["complete"] = len(tail) >= 1024 and not tail[-1024:].strip(b"\0")
        if not info["complete"]:
            info["problem"] = "the tar archive has no end marker, so it was cut off"


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def label(info):
    engine = {"postgres": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB"}.get(info["engine"], "")
    if info["engine"] and info["source_version"]:
        engine += f" {info['source_version']}"
    kind = {"pg-archive": "pg_dump archive", "sql": "SQL dump", "files": "tar archive",
            "unsupported": f"{info.get('detail', '')} file (not supported yet)"}.get(info["kind"], "unrecognized file")
    return f"{engine} {kind}".strip() + (", gzip" if info["compressed"] else "")


BACKUP_NAME = re.compile(r"\.(sql|dump|backup|bak|pgdump|tar|tgz|dmp|gz|bz2|xz|zst|zip)$", re.I)
SKIP_DIRS = {"node_modules", ".git", "Library", "proc", "sys", "dev", ".venv", "venv", "__pycache__"}


def find(paths, max_depth=4, limit=5000):
    """Backup candidates under the given paths, newest first. Never follows symlinks."""
    found, seen = [], 0
    for root in paths:
        if os.path.isfile(root):
            found.append(inspect(root))
            continue
        base = root.rstrip(os.sep).count(os.sep)
        for folder, dirs, files in os.walk(root):
            if {"config", "data", "index", "keys", "snapshots"} <= set(dirs) | set(files):
                found.append(_repo(folder, "restic"))
                dirs[:] = []
                continue
            if "README" in files and "data" in dirs and "config" in files and _is_borg(folder):
                found.append(_repo(folder, "borg"))
                dirs[:] = []
                continue
            depth = folder.count(os.sep) - base
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS] if depth < max_depth else []
            for name in files:
                full = os.path.join(folder, name)
                if os.path.islink(full) or not os.path.isfile(full) or not BACKUP_NAME.search(name):
                    continue
                seen += 1
                if seen > limit:
                    break
                try:
                    info = inspect(full)
                except OSError:
                    continue
                # A plain .sql without a dump header is more likely a migration.
                if info["kind"] == "sql" and not info.get("has_header"):
                    continue
                if info["kind"] != "unknown" or info["problem"]:
                    found.append(info)
    return sorted(found, key=lambda i: -i["mtime"])


def _is_borg(folder):
    try:
        with open(os.path.join(folder, "config"), "rb") as f:
            return b"[repository]" in f.read(200)
    except OSError:
        return False


def _repo(folder, tool):
    return {"path": folder, "size": 0, "mtime": os.path.getmtime(folder), "kind": "unsupported", "detail": f"{tool} repository",
            "engine": None, "compressed": False, "source_version": None, "problem": None}
