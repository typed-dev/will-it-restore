<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg">
    <img src="assets/hero-light.svg" width="100%" alt="Will it restore? A closed container marked exit code 0 is X-rayed: customers and orders are inside, invoices and uploads are missing.">
  </picture>
</p>

<h3 align="center">Your backup restores. But does it have everything your app needs?</h3>

<p align="center">
  An agent skill for Claude Code, Codex and Cursor. It restores your backup into a throwaway container,<br>
  counts what came back, and compares it with your migrations, Prisma schema and Compose files.
</p>

<p align="center">
  <a href="#install">Install</a> · <a href="#what-it-checks">What it checks</a> · <a href="#safety">Safety</a> · <a href="#limits">Limits</a> · <a href="#alternatives">Alternatives</a>
</p>

## A valid backup with a hole in it

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/report-dark.svg">
  <img src="assets/report-light.svg" width="100%" alt="Sample report: the dump restores without errors, but the invoices table and the uploads volume are missing.">
</picture>

`pg_restore` finishes this dump without a single error. It has no invoices, because someone listed the tables by hand and nobody updated the list. The customers' uploads are not backed up at all.

See it yourself with `demo/run.sh`. It uses synthetic data.

<details>
<summary>The same report as text</summary>

```
$ demo/run.sh
will-it-restore: WARN

shop.dump: WARN
  PostgreSQL 17.12 pg_dump archive, 92.2 KB
  WARN     schema vs code   1 of 3 tables in migrations are not in the backup: invoices (002_invoices.sql)
  PASS     backup age       the backup is 0 min old
  PASS     restore          no errors in postgres:17
  PASS     rows             2 tables, 14,000 rows
  PASS     data freshness   the newest row is 1 min old (orders)
  PASS     version          made by 17, restored into 17
  INFO     restore time     restored in 0.1 s on this machine

project
  WARN     not covered      volume uploads (web writes /app/uploads, compose.yaml) has no backup among those checked
```

</details>

## Install

You need Python 3.9+ and Docker running locally. There are no Python packages to install.

**Claude Code**

```
/plugin marketplace add OWNER/will-it-restore
/plugin install will-it-restore@will-it-restore
```

**Codex, Cursor and other agents that read `SKILL.md`**: copy `skills/will-it-restore` into the agent's skills folder, for example `~/.codex/skills/` or `~/.cursor/skills/`.

Then ask: *"Do our backups actually work?"*

**Without an agent**, for example in cron or CI:

```bash
python3 skills/will-it-restore/scripts/will_it_restore.py verify backup.dump uploads.tar.gz --repo .
```

Exit codes: `0` PASS or WARN, `1` FAIL, `2` could not be tested. `--strict` turns WARN into `1`, and `--json FILE` saves the full result.

## What it checks

| Question | How |
|---|---|
| Is the file whole? | Reads it to the end and looks for the end marker. `psql` can restore a cut-off dump without any error |
| Does it restore? | A real restore, with errors sorted into broken backup, wrong environment and harmless |
| Is the data there? | Exact row counts, empty tables, your minimum counts |
| Is it fresh? | Age of the backup, and of the newest `created_at`-like value |
| **Does it match the code?** | Tables from SQL migrations or Prisma that the backup lacks |
| **Is anything left out?** | Compose databases and volumes that none of the checked backups covers |
| Will it work in production? | Restores into the database image your Compose file names, and compares versions |
| How long does it take? | Measured restore time, with an optional limit |

What the tool works out from your code only produces a WARN, because code can be ahead of last night's backup. The agent then checks the git history to see which it is. Rules you confirm in [`.will-it-restore.json`](skills/will-it-restore/references/config.md) can FAIL.

## Supported backups

| | |
|---|---|
| PostgreSQL | `pg_dump` plain SQL, custom (`-Fc`) and tar (`-Ft`); `pg_dumpall` |
| MySQL, MariaDB | `mysqldump`, `mariadb-dump` |
| Files | tar |

All of them plain or gzipped. restic and Borg repositories are recognized but not restored yet.

## Safety

- **Never touches your databases.** It takes files, not connection strings.
- **The backup is mounted read-only** into a new container with no network, no published ports, minimal capabilities, and limits on memory, CPU, processes, disk and time.
- **Refuses remote Docker hosts**, so a restore cannot start on a server by accident.
- **Removes only its own container and volume**, also after Ctrl+C. After `kill -9`, `cleanup` lists what is left.
- **Row contents are not printed.** The agent sees names, counts, sizes and times. Database errors can quote rows, so only messages of known, safe shapes are shown and the rest are withheld.

## Limits

- **It cannot prove a backup is correct**, only that it restores and meets these checks. It does not compare rows with production.
- **Restore time is from your machine.** It is an estimate of recovery time, without downloading the backup or starting the app.
- **Only tables are compared with code**, not columns, indexes or types. Django, Rails, Alembic and other ORMs are not parsed; the agent can read them and write a config instead.
- **Migrations are read with patterns, not a full SQL parser.** Tables created by procedural code are missed.
- **Named Compose volumes only.** Bind mounts, object storage and Kubernetes are not checked.
- **The image must have your extensions.** Without them the result is UNTESTED; pass `--image`.
- **No encrypted, xz, zstd or bzip2 files, physical backups or point-in-time recovery.**
- **Table and role names are shown to the agent.** If those are secret, do not use it.
- **Containers are not a perfect boundary.** Test backups you made, not files from strangers.

## Alternatives

If you want scheduled checks with alerts rather than an agent skill, look at [backup-restore-tester](https://github.com/heetdalsania/backup-restore-tester) (restic, Borg, Kopia), [restore-drill](https://github.com/RamazanKara/restore-drill) (Kubernetes, Redis, etcd), [pg-restore-check](https://github.com/coderion/pg-restore-check) (PostgreSQL) or [dumpproof](https://github.com/Guihakka2/dumpproof) (one command).

## Development

```bash
tests/run.sh          # everything, 4 suites at a time (JOBS=2 for less load)
python3 -m unittest tests.test_unit   # no Docker needed
```

The tests create their own databases and cover good, cut-off, empty, stale and wrong-version backups, plus isolation, limits, cleanup and row values leaking through errors.

## License

[MIT](LICENSE)
