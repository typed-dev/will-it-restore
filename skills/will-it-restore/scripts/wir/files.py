"""Extract a tar archive in the sandbox and describe the result."""
from .errors import Errors
from .sandbox import Sandbox

IMAGE = "debian:stable-slim"
STATS = r"""
find /restore -type f -printf '%s %T@\n' |
  awk '{n++; s+=$1; if ($1==0) z++; if ($2>m) m=$2} END {printf "%.0f %.0f %.0f %.0f\n", n, s, z, m}'
find /restore -mindepth 1 -maxdepth 4 -name PG_VERSION -o -maxdepth 4 -name ibdata1 | wc -l
find /restore -type f \( -name '*.sql' -o -name '*.sql.gz' -o -name '*.dump' \) | wc -l
"""


def restore_files(info, image, limits, required):
    errors = Errors("files")
    # An anonymous volume keeps the files off the host and is removed with the container.
    with Sandbox(image or IMAGE, info["path"], "/restore", volumes=("/restore",), command=("sleep", "infinity"), **limits) as box:
        flags = "-xzpf" if info["compressed"] else "-xpf"
        seconds, codes = box.restore(f'tar {flags} /backup/in -C /restore; echo "$?"', errors)
        stats, raw_db, dumps = box.run("bash", "-c", STATS).stdout.splitlines()
        count, size, empty, newest = (int(v) for v in stats.split())
        dirs = box.run("find", "/restore", "-mindepth", "1", "-maxdepth", "3", "-type", "d", "-printf", "%P\\n").stdout.splitlines()
        missing = [p for p in required if box.run("test", "-e", "/restore/" + p.lstrip("/")).returncode != 0]
        box.check_alive()
    return {"image": image or IMAGE, "restore_seconds": round(seconds, 1), "exit_codes": codes, "files": count, "bytes": size,
            "empty_files": empty, "newest": newest or None, "dirs": dirs, "missing_paths": missing,
            "raw_databases": int(raw_db), "inner_dumps": int(dumps)}, errors
