"""Turn restore errors into facts that are safe to show.

Database errors quote row values, so a message is shown only when it matches a
known shape that carries nothing but schema names. Everything else is withheld.
"""
import re

from .util import clean

ID = r'"[^"]{1,100}"'
BENIGN, FAIL, ENVIRONMENT = "benign", "fail", "environment"

PG_RULES = [
    (rf"role {ID} (does not exist|already exists)", BENIGN),
    (rf"unrecognized configuration parameter {ID}", BENIGN),
    (rf'schema "public" already exists', BENIGN),
    (rf"extension {ID} is not available", ENVIRONMENT),
    (r"could not open extension control file", ENVIRONMENT),
    (r'could not access file "[\w$/.-]+"', ENVIRONMENT),
    (rf"extension {ID} (does not exist|must be loaded via shared_preload_libraries)", ENVIRONMENT),
    (r"could not extend file", ENVIRONMENT),
    (r"out of (shared )?memory", ENVIRONMENT),
    (r"No space left on device", ENVIRONMENT),
    (rf"(relation|schema|type|table|index|database|constraint|sequence|view|collation|language) {ID}( of relation {ID}| for relation {ID})? (does not exist|already exists)", FAIL),
    (rf"column {ID}( of relation {ID})? (does not exist|already exists)", FAIL),
    (rf"duplicate key value violates unique constraint {ID}", FAIL),
    (rf"insert or update on table {ID} violates foreign key constraint {ID}", FAIL),
    (rf"could not create unique index {ID}", FAIL),
    (rf"invalid (LC_COLLATE |LC_CTYPE )?locale name", FAIL),
    (r"missing data for column", FAIL),
    (r"extra data after last expected column", FAIL),
    (r"unexpected EOF|unterminated COPY data|unterminated quoted (string|identifier)|syntax error", FAIL),
]
TOOL_RULES = [
    (r"unsupported version \([\d.]+\) in file header", FAIL),
    (r"could not read from input file: end of file", FAIL),
    (r"could not read from input file", FAIL),
    (r"could not uncompress data", FAIL),
    (r"input file (is too short|does not appear to be a valid archive|appears to be a text format dump)", FAIL),
    (r"found unexpected block ID", FAIL),
    (r"(could not find|unexpected end of|corrupt)( \w+){0,4}", FAIL),
    (r"unexpected end of file|crc error|invalid compressed data", FAIL),
]
MYSQL_BENIGN = {1193: "unknown system variable", 1396: "user operation failed"}
MYSQL_FAIL = {
    1005: "cannot create table", 1050: "table already exists", 1054: "unknown column", 1062: "duplicate key value",
    1064: "SQL syntax error", 1071: "key too long", 1115: "unknown character set", 1136: "column count mismatch",
    1146: "table does not exist", 1217: "foreign key violation", 1231: "invalid value for a system variable",
    1273: "unknown collation", 1286: "unknown storage engine", 1366: "invalid value for column type",
    1406: "value too long", 1452: "foreign key violation", 1824: "referenced table is missing", 3780: "incompatible foreign key columns",
}
MYSQL_ENVIRONMENT = {1021: "disk full", 1114: "table is full", 2006: "server went away", 2013: "connection lost", 2002: "cannot connect"}
TAR_RULES = [
    (r"Removing leading", BENIGN),
    (r"Cannot mknod", BENIGN),
    (r"Ignoring unknown extended header", BENIGN),
    (r"time stamp .* in the future", BENIGN),
    (r"No space left on device", ENVIRONMENT),
    (r"Unexpected EOF in archive", FAIL),
    (r"Skipping to next header", FAIL),
    (r"This does not look like a tar archive", FAIL),
    (r"Member name contains '\.\.'", FAIL),
    (r"A lone zero block", FAIL),
    (r"unexpected end of file|crc error|invalid compressed data", FAIL),
    (r"Child returned status \d+|Exiting with failure status|Error is not recoverable", None),
]
LOST = re.compile(r"server closed the connection|connection to server was lost|terminating connection|could not connect")


class Errors:
    def __init__(self, engine):
        self.engine = engine
        self.found = {}

    def add(self, code, message, kind):
        key = (code, message, kind)
        self.found[key] = self.found.get(key, 0) + 1

    def feed(self, line):
        line = line.rstrip()
        if self.engine == "files":
            if line.startswith(("tar: ", "gzip: ")):
                self._match("tar", line, TAR_RULES)
        elif self.engine == "postgres":
            self._postgres(line)
        else:
            self._mysql(line)

    def _match(self, code, text, rules):
        for pattern, kind in rules:
            m = re.search(pattern, text)
            if m:
                if kind:
                    self.add(code, clean(m[0]), kind)
                return
        self.add(code, "message withheld, it may quote data", FAIL)

    def _postgres(self, line):
        m = re.match(r"(?:psql:.{0,300}?:\d+: )?(?:ERROR|FATAL|PANIC):\s+(\w{5}): (.*)", line)
        if m:
            if m[1] in ("57P01", "57P02", "57P03"):
                self.add(m[1], "the database process stopped", ENVIRONMENT)
            else:
                self._match(m[1], m[2], PG_RULES)
        elif LOST.search(line):
            self.add("connection", "the database process stopped", ENVIRONMENT)
        elif re.match(r"(pg_restore|gzip|gunzip|bash)\b.*: ", line):
            if "pg_restore: warning" not in line:
                self._match(line.split(":")[0].split(" ")[0], line, TOOL_RULES)
        elif re.match(r"psql:.{0,300}?: error: ", line):
            self.add("psql", "invalid psql command", FAIL)

    def _mysql(self, line):
        m = re.match(r"ERROR (\d+)(?: \(\w+\))?(?: at line \d+)?:", line)
        if m:
            code = int(m[1])
            for table, kind in ((MYSQL_BENIGN, BENIGN), (MYSQL_ENVIRONMENT, ENVIRONMENT), (MYSQL_FAIL, FAIL)):
                if code in table:
                    return self.add(str(code), table[code], kind)
            self.add(str(code), "message withheld, it may quote data", FAIL)
        elif re.match(r"ERROR\b", line):
            self.add("client", "message withheld, it may quote data", FAIL)
        elif re.match(r"(gzip|gunzip): ", line):
            self._match("gzip", line, TOOL_RULES)

    def of(self, kind):
        return [{"code": c, "message": m, "count": n} for (c, m, k), n in self.found.items() if k == kind]
