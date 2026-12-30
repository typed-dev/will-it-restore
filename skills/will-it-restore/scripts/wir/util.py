import re


class CannotTest(Exception):
    """The environment failed, so nothing was learned about the backup."""


def clean(text, limit=120):
    """Make a name taken from a backup safe to print."""
    text = "".join(c if c.isprintable() else "?" for c in str(text))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def human_hours(hours):
    if hours < 1:
        return f"{max(hours, 0) * 60:.0f} min"
    return f"{hours:.1f} h" if hours < 72 else f"{hours / 24:.0f} days"


def plural(n, word):
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def major(version, engine):
    """The release line that decides compatibility: 17 for PostgreSQL, 8.4 for MySQL."""
    m = re.match(r"(\d+)(?:\.(\d+))?", version or "")
    if not m:
        return None
    if engine == "postgres" and int(m[1]) >= 10:
        return m[1]
    return f"{m[1]}.{m[2]}" if m[2] else m[1]


def version_key(version):
    return tuple(int(x) for x in re.findall(r"\d+", version or "")[:2])


def names(items, limit=8):
    items = [clean(i, 80) for i in items]
    more = f" and {len(items) - limit} more" if len(items) > limit else ""
    return ", ".join(items[:limit]) + more
