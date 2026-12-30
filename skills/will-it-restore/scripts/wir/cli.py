import argparse
import json
import os
import signal
import sys
import time

from . import __version__
from .checks import FAIL, PASS, UNTESTED, WARN, coverage, load_config, verify
from .detect import find, label
from .expect import expectations, table_name
from .sandbox import docker, leftovers, require_local_docker
from .util import CannotTest, clean, human_hours, human_size

CONFIG_NAME = ".will-it-restore.json"
EXIT = {PASS: 0, WARN: 0, FAIL: 1, UNTESTED: 2}
ORDER = {s: i for i, s in enumerate((FAIL, UNTESTED, WARN, PASS, "INFO"))}


def parser():
    p = argparse.ArgumentParser(prog="will-it-restore", description="Restore a backup into a throwaway container and prove it is usable.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("find", help="list backup files under the given paths")
    c.add_argument("paths", nargs="+")
    c.add_argument("--json", action="store_true")

    c = sub.add_parser("expect", help="show what a repository says its backup should contain")
    c.add_argument("repo")
    c.add_argument("--schema-from", metavar="PATH")
    c.add_argument("--json", action="store_true")

    c = sub.add_parser("verify", help="restore backups and report")
    c.add_argument("backups", nargs="+")
    c.add_argument("--repo", help="compare with the migrations, Prisma schema and Compose files here")
    c.add_argument("--schema-from", metavar="PATH", help="schema folder inside --repo, when there are several")
    c.add_argument("--config", help=f"expectations (default: {CONFIG_NAME} in --repo)")
    c.add_argument("--image", help="restore into this image instead of the detected one")
    c.add_argument("--memory", default="2g")
    c.add_argument("--cpus", default="2")
    c.add_argument("--max-disk-gb", type=int, default=20)
    c.add_argument("--timeout", type=int, default=1800, help="seconds per backup")
    c.add_argument("--json", metavar="FILE", help="also write the full result here")
    c.add_argument("--strict", action="store_true", help="exit 1 on WARN too")

    c = sub.add_parser("cleanup", help="list containers left by runs that were killed")
    c.add_argument("--yes", action="store_true", help="remove them")
    return p


def cmd_find(args):
    for path in args.paths:
        if not os.path.exists(path):
            raise CannotTest(f"no such path: {path}")
    found = find(args.paths)
    if args.json:
        print(json.dumps([dict(i, label=label(i)) for i in found], indent=2))
        return 0
    if not found:
        print("No backups found.")
    for i in found[:50]:
        note = f"  !! {i['problem']}" if i["problem"] else ""
        print(f"{human_hours((time.time() - i['mtime']) / 3600):>9}  {human_size(i['size']):>9}  {label(i)}  {clean(i['path'], 300)}{note}")
    if len(found) > 50:
        print(f"... and {len(found) - 50} older")
    return 0


def cmd_expect(args):
    e = expectations(args.repo, args.schema_from)
    if args.json:
        for s in e["sources"]:
            s["tables"] = {table_name(k): f for k, f in s["tables"].items()}
        print(json.dumps(e, indent=2))
        return 0
    for s in e["sources"]:
        print(f"schema    {s['path']} ({s['kind']}{', ' + s['engine'] if s['engine'] else ''}): {len(s['tables'])} tables")
        print("          " + ", ".join(sorted(clean(table_name(k)) for k in s["tables"])))
    for d in e["databases"]:
        print(f"database  {clean(d['service'])}: {clean(d['image'])} ({d['file']})")
    for v in e["volumes"]:
        print(f"volume    {clean(v['name'])}: {clean(v['service'])} writes {clean(v['target'])} ({v['file']})")
    for path in e["unread"]:
        print(f"unread    {path}")
    if not any((e["sources"], e["databases"], e["volumes"], e["unread"])):
        print("No SQL migrations, Prisma schema or Compose files found.")
    return 0


COLORS = {PASS: "32", WARN: "33", FAIL: "31", UNTESTED: "35", "INFO": "2"}


def render(results, extra, verdict, color=False):
    def paint(status, width=0):
        padded = f"{status:<{width}}"
        return f"\033[1;{COLORS[status]}m{padded}\033[0m" if color else padded

    out = [f"will-it-restore: {paint(verdict)}"]

    def rows(checks):
        for c in sorted(checks, key=lambda c: ORDER[c["status"]]):
            out.append(f"  {paint(c['status'], 9)}{c['check']:<17}{c['text']}")

    for r in results:
        b = r["backup"]
        out += ["", f"{clean(os.path.basename(b['path']), 200)}: {paint(r['verdict'])}", f"  {r['label']}, {human_size(b['size'])}"]
        rows(r["checks"])
    if extra:
        out += ["", "project"]
        rows(extra)
    return "\n".join(out)


def cmd_verify(args):
    for path in args.backups:
        if not os.path.isfile(path):
            raise CannotTest(f"not a file: {path}")
    if args.repo and not os.path.isdir(args.repo):
        raise CannotTest(f"not a folder: {args.repo}")
    if args.max_disk_gb < 1 or args.timeout < 1:
        raise CannotTest("--max-disk-gb and --timeout must be positive")
    config_path = args.config
    if not config_path and args.repo and os.path.isfile(os.path.join(args.repo, CONFIG_NAME)):
        config_path = os.path.join(args.repo, CONFIG_NAME)
    config = load_config(config_path) if config_path else {}
    require_local_docker()
    expected = expectations(args.repo, args.schema_from) if args.repo else None
    if args.schema_from and not (expected and expected["sources"]):
        raise CannotTest(f"no schema found at {args.schema_from} inside --repo")
    limits = {"memory": args.memory, "cpus": args.cpus, "max_disk_gb": args.max_disk_gb, "timeout": args.timeout}
    results = [verify(p, config, expected, limits, args.image) for p in args.backups]
    extra = coverage(results, expected, config) if expected else None
    verdict = min([r["verdict"] for r in results] + ([extra.verdict] if extra else []), key=ORDER.get)
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
    print(render(results, extra.checks if extra else None, verdict, color))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"version": __version__, "verdict": verdict, "results": results, "project": extra.checks if extra else []}, f, indent=2)
    return 1 if args.strict and verdict == WARN else EXIT[verdict]


def cmd_cleanup(args):
    require_local_docker()
    found = leftovers()
    for cid in found:
        if args.yes:
            docker("rm", "-f", "-v", cid)
        print(("removed " if args.yes else "leftover ") + cid[:12])
    if not found:
        print("Nothing left behind.")
    return 0


COMMANDS = {"find": cmd_find, "expect": cmd_expect, "verify": cmd_verify, "cleanup": cmd_cleanup}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and not argv[0].startswith("-") and argv[0] not in COMMANDS:
        argv.insert(0, "verify")
    args = parser().parse_args(argv)
    # Turn SIGTERM into an exception so the container is still removed.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        return COMMANDS[args.command](args)
    except CannotTest as e:
        print(f"will-it-restore: UNTESTED\n  {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
