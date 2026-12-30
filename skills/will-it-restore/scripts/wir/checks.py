"""Turn measurements into PASS, WARN and FAIL.

Rules a person confirmed in the config can FAIL. Anything inferred from the
repository or from defaults only WARNs, because code may be ahead of the backup.
"""
import json
import os
import time

from .databases import choose_image, restore_database, split_image
from .detect import inspect, label
from .errors import BENIGN, ENVIRONMENT, FAIL as FATAL
from .expect import missing_tables
from .files import restore_files
from .util import CannotTest, clean, human_hours, human_size, major, names, plural, version_key

PASS, INFO, WARN, FAIL, UNTESTED = "PASS", "INFO", "WARN", "FAIL", "UNTESTED"
CONFIG_KEYS = {
    "max_backup_age_hours": (int, float), "max_data_age_hours": (int, float), "max_restore_seconds": (int, float),
    "min_size_bytes": int, "image": str, "tables": dict, "allow_empty": list, "freshness": dict,
    "required_paths": list, "min_files": int, "covered_elsewhere": list,
}
DEFAULT_BACKUP_AGE = 48
DEFAULT_DATA_LAG = 7 * 24


def load_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            config = json.load(f)
    except (OSError, ValueError) as e:
        raise CannotTest(f"cannot read config {path}: {e}")
    if not isinstance(config, dict):
        raise CannotTest("the config must be a JSON object")
    for key, value in config.items():
        if key not in CONFIG_KEYS:
            raise CannotTest(f"unknown config key: {key}")
        if not isinstance(value, CONFIG_KEYS[key]) or isinstance(value, bool):
            raise CannotTest(f"config key {key} has the wrong type")
    for name, rule in config.get("tables", {}).items():
        if not isinstance(rule, dict) or set(rule) - {"min_rows"} or not isinstance(rule.get("min_rows", 0), int):
            raise CannotTest(f'config tables.{name} must look like {{"min_rows": 1}}')
    return config


class Report:
    def __init__(self):
        self.checks = []

    def add(self, status, check, text):
        self.checks.append({"status": status, "check": check, "text": text})

    @property
    def verdict(self):
        statuses = {c["status"] for c in self.checks}
        return next((s for s in (FAIL, UNTESTED, WARN) if s in statuses), PASS)


def verify(path, config, expected, limits, image=None, now=None):
    now = now or time.time()
    report = Report()
    info = inspect(path, full=True)
    result = {"backup": info, "label": label(info), "restore": None}
    age(info, config, report, now)
    if info["problem"]:
        report.add(FAIL, "integrity", info["problem"])
        if info["kind"] in ("unknown", "pg-archive") or not info["engine"] and info["kind"] != "files":
            return finish(result, report)
    elif info["kind"] in ("unknown", "unsupported") or info["kind"] == "sql" and not info["engine"]:
        report.add(UNTESTED, "format", f"{label(info)}: this version cannot restore it")
        return finish(result, report)
    elif info["complete"]:
        report.add(PASS, "integrity", "read to the end, the end marker is present")
    elif info["kind"] == "sql":
        report.add(WARN, "integrity", "no dump header or end marker, so a cut-off file could go unnoticed")
    if info["size"] < config.get("min_size_bytes", 0):
        report.add(FAIL, "size", f"{human_size(info['size'])}, expected at least {human_size(config['min_size_bytes'])}")

    try:
        if info["kind"] == "files":
            restored, errors = restore_files(info, image, limits, config.get("required_paths", []))
        else:
            declared = next((d for d in (expected or {}).get("databases", []) if d["engine"] == info["engine"]), None)
            chosen = image or config.get("image") or choose_image(info, declared and declared["image"])
            restored, errors = restore_database(info, chosen, limits, config.get("freshness", {}))
    except CannotTest as e:
        report.add(UNTESTED, "restore", str(e))
        return finish(result, report)
    result["restore"] = restored
    restore_errors(errors, restored, report)
    rto(restored, config, report)
    if info["kind"] == "files":
        file_checks(restored, config, report)
    else:
        table_checks(info, restored, config, report, now)
        version_checks(info, restored, expected, report)
        if info["roles"]:
            report.add(INFO, "roles", f"needs roles that are not in this file: {names(info['roles'])}. "
                                      "Empty stand-ins were used; keep pg_dumpall --globals-only as well")
        if expected:
            schema_checks(restored, expected, info["engine"], report)
    return finish(result, report)


def finish(result, report):
    return dict(result, verdict=report.verdict, checks=report.checks)


def age(info, config, report, now):
    # Copying resets the mtime, so a clearly older embedded date wins. Dumps store it
    # without a time zone, so a gap of up to 14 hours proves nothing.
    created = info["mtime"]
    if info["created"] and created - info["created"] > 14 * 3600:
        created = info["created"]
    info["age_hours"] = round((now - created) / 3600, 1)
    limit = config.get("max_backup_age_hours")
    text = f"the backup is {human_hours(info['age_hours'])} old"
    if info["age_hours"] > (limit or DEFAULT_BACKUP_AGE):
        report.add(FAIL if limit else WARN, "backup age", f"{text}, limit {human_hours(limit or DEFAULT_BACKUP_AGE)}")
    else:
        report.add(PASS, "backup age", text)


def restore_errors(errors, restored, report):
    def show(items):
        return "; ".join(f"{e['message']} [{e['code']}]" + (f" ×{e['count']}" if e["count"] > 1 else "") for e in items[:6])

    environment, fatal, benign = errors.of(ENVIRONMENT), errors.of(FATAL), errors.of(BENIGN)
    restored["errors"] = {"fatal": fatal, "environment": environment, "benign": benign}
    if environment:
        # Follow-up errors are caused by the image, so they say nothing about the backup.
        report.add(UNTESTED, "restore", f"{restored['image']} could not host this backup: {show(environment)}. "
                                        "Pass --image with the extensions and limits production has")
    elif fatal:
        report.add(FAIL, "restore", f"{plural(sum(e['count'] for e in fatal), 'error')}: {show(fatal)}")
    elif not restored["exit_codes"] or any(restored["exit_codes"]) and not benign:
        report.add(FAIL, "restore", f"the restore exited with {restored['exit_codes']}")
    else:
        report.add(PASS, "restore", f"no errors in {restored['image']}")
    if benign:
        report.add(INFO, "restore notes", show(benign))


def rto(restored, config, report):
    limit, seconds = config.get("max_restore_seconds"), restored["restore_seconds"]
    text = f"restored in {seconds} s on this machine"
    if limit and seconds > limit:
        report.add(FAIL, "restore time", f"{text}, limit {limit} s")
    else:
        report.add(PASS if limit else INFO, "restore time", text)


def match(name, tables):
    return [t for t in tables if name in (t["name"], f"{t['schema']}.{t['name']}", f"{t['database']}.{t['schema']}.{t['name']}")]


def table_checks(info, restored, config, report, now):
    tables = restored["tables"]
    if not tables:
        report.add(FAIL, "tables", "the restored database has no tables")
        return
    unread = [t["name"] for t in tables if t["rows"] is None]
    if unread:
        report.add(FAIL, "tables", f"cannot be read after the restore: {names(unread)}")
    total = sum(t["rows"] or 0 for t in tables)
    restored["rows"] = total
    if total == 0:
        report.add(FAIL, "rows", f"{plural(len(tables), 'table')}, all empty")
    else:
        report.add(PASS, "rows", f"{plural(len(tables), 'table')}, {plural(total, 'row')}")

    rules = config.get("tables", {})
    problems = []
    for name, rule in rules.items():
        found, need = match(name, tables), rule.get("min_rows", 0)
        if not found:
            problems.append(f"{clean(name)} is missing")
        elif max(t["rows"] or 0 for t in found) < need:
            problems.append(f"{clean(name)} has {max(t['rows'] or 0 for t in found):,} rows, expected at least {need:,}")
    if problems:
        report.add(FAIL, "expected tables", "; ".join(problems))
    elif rules:
        report.add(PASS, "expected tables", f"all {len(rules)} match the config")

    allowed = [id(t) for n in list(config.get("allow_empty", [])) + list(rules) for t in match(n, tables)]
    empty = [t["name"] for t in tables if t["rows"] == 0 and id(t) not in allowed]
    if empty and total:
        report.add(WARN, "empty tables", f"{len(empty)} of {len(tables)}: {names(empty)}")

    dated = [t for t in tables if t["newest"]]
    if not dated:
        if total:
            report.add(INFO, "data freshness", "no created_at-like column with data; set freshness in the config")
        return
    newest = max(dated, key=lambda t: t["newest"])
    data_age = (now - newest["newest"]) / 3600
    restored["data_age_hours"] = round(data_age, 1)
    limit = config.get("max_data_age_hours")
    text = f"the newest row is {human_hours(data_age)} old ({clean(newest['name'])})"
    if limit and data_age > limit:
        report.add(FAIL, "data freshness", f"{text}, limit {human_hours(limit)}")
    elif not limit and data_age - info["age_hours"] > DEFAULT_DATA_LAG:
        report.add(WARN, "data freshness", f"{text}, much older than the backup itself; is this the right database?")
    else:
        report.add(PASS, "data freshness", text)


def version_checks(info, restored, expected, report):
    engine = info["engine"]
    source, target = major(info["source_version"], engine), major(restored["server_version"], engine)
    declared = [d for d in (expected or {}).get("databases", []) if d["engine"] == engine]
    wanted = {major(d["version"], engine) for d in declared if d["version"]}
    if restored["engine"] != engine:
        report.add(WARN, "version", f"a {engine} dump restored into {restored['engine']}; types and collations may differ")
    elif source and target and version_key(source) > version_key(target):
        report.add(WARN, "version", f"made by {source} but restored into older {target}; downgrades are not supported by the vendor")
    elif source and wanted and source not in wanted:
        report.add(WARN, "version", f"made by {source}, but {declared[0]['file']} runs {', '.join(sorted(wanted))}")
    elif source:
        report.add(PASS, "version", f"made by {source}, restored into {target}")
    if declared and split_image(declared[0]["image"]) != split_image(restored["image"]):
        report.add(INFO, "image", f"{declared[0]['file']} uses {clean(declared[0]['image'])}, tested in {restored['image']}")


def schema_checks(restored, expected, engine, report):
    sources = [s for s in expected["sources"] if s["engine"] in (None, engine)]
    if not sources:
        report.add(INFO, "schema vs code", "no SQL migrations or Prisma schema found to compare with")
        return
    if len(sources) > 1:
        report.add(WARN, "schema vs code", "several schemas found, choose one with --schema-from: " + names([s["path"] for s in sources]))
        return
    source = sources[0]
    missing = missing_tables(source["tables"], restored["tables"], engine)
    restored["missing_tables"] = [{"table": t, "defined_in": f} for t, f in missing]
    if missing:
        listed = [f"{t} ({os.path.basename(f) if source['kind'] == 'sql' else f})" for t, f in missing]
        report.add(WARN, "schema vs code", f"{len(missing)} of {len(source['tables'])} tables in {source['path']} are not in the backup: {names(listed)}")
    else:
        report.add(PASS, "schema vs code", f"all {len(source['tables'])} tables in {source['path']} are in the backup")


def file_checks(restored, config, report):
    count = restored["files"]
    text = f"{plural(count, 'file')}, {human_size(restored['bytes'])}"
    if not count:
        report.add(FAIL, "files", "the archive contains no files")
    elif count < config.get("min_files", 0):
        report.add(FAIL, "files", f"{text}, expected at least {config['min_files']:,} files")
    elif not restored["bytes"]:
        report.add(FAIL, "files", f"{count:,} files, all empty")
    else:
        report.add(PASS, "files", text)
    if restored["missing_paths"]:
        report.add(FAIL, "expected paths", f"missing: {names(restored['missing_paths'])}")
    elif config.get("required_paths"):
        report.add(PASS, "expected paths", f"all {len(config['required_paths'])} are present")
    if restored["raw_databases"]:
        report.add(WARN, "raw database", "contains raw database files, which were extracted but not started; "
                                         "a copy taken from a running server may be corrupt")
    if restored["inner_dumps"]:
        report.add(INFO, "nested dumps", f"{restored['inner_dumps']} database dumps inside were not restored; verify them separately")


def coverage(results, expected, config):
    """Data the project declares that none of the checked backups contains."""
    report = Report()
    ignored = set(config.get("covered_elsewhere", []))
    engines = {r["backup"]["engine"] for r in results}
    archives = [r for r in results if r["backup"]["kind"] == "files"]
    for d in expected["databases"]:
        if d["engine"] not in engines and d["service"] not in ignored:
            report.add(WARN, "not covered", f"database {clean(d['service'])} ({d['engine']}, {d['file']}) has no backup among those checked")
    for v in expected["volumes"]:
        wanted = {v["name"].lower(), os.path.basename(v["target"].rstrip("/")).lower()} - {"data", ""}
        covered = any(
            v["name"].lower() in os.path.basename(r["backup"]["path"]).lower()
            or wanted & {part.lower() for d in (r["restore"] or {}).get("dirs", []) for part in d.split("/")}
            for r in archives)
        if not covered and v["name"] not in ignored:
            report.add(WARN, "not covered", f"volume {clean(v['name'])} ({clean(v['service'])} writes {clean(v['target'])}, {v['file']}) "
                                            "has no backup among those checked")
    for path in expected["unread"]:
        report.add(INFO, "compose", f"{path} could not be read by docker compose, so its services were not compared")
    if (expected["databases"] or expected["volumes"]) and report.verdict == PASS:
        report.add(PASS, "coverage", "every database and volume in Compose has a checked backup or is marked as covered")
    return report
