<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
    <img alt="will-it-restore" src="assets/banner-light.svg" width="760">
  </picture>
</h1>

<p align="center"><b>Restores your backup into a throwaway container, counts what came back,<br>and compares it with what your code expects.</b></p>

<p align="center">
  <a href="https://github.com/typed-dev/will-it-restore/actions/workflows/ci.yml"><img alt="Tests" src="https://github.com/typed-dev/will-it-restore/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <img alt="PostgreSQL, MySQL, MariaDB and tar" src="https://img.shields.io/badge/backups-PostgreSQL%20%7C%20MySQL%20%7C%20MariaDB%20%7C%20tar-4169E1">
  <img alt="No Python packages" src="https://img.shields.io/badge/python%20packages-none-brightgreen">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#in-ci">CI</a> ·
  <a href="#install-the-agent-skill">Agent skill</a> ·
  <a href="#what-it-checks">Checks</a> ·
  <a href="#safety">Safety</a> ·
  <a href="#limits">Limits</a> ·
  <a href="#alternatives">Alternatives</a>
</p>

A command-line check for your terminal and CI, and an agent skill for Claude Code, Codex, Cursor and other tools that read `SKILL.md`.

## What you get

<p align="center"><img src="assets/demo.gif" width="800" alt="An agent is asked whether the backups work. It restores the dump, finds that the invoices table and the uploads are missing, fixes backup.sh and checks again: 3 of 3 tables, 26,000 rows and 340 files."></p>

<p align="center"><sub>Condensed from a real run with Claude Code on a synthetic shop. The check took 24 seconds, the fix and second check 22.</sub></p>

`pg_restore` finishes this dump without a single error. It still has no invoices, because someone listed the tables by hand and nobody updated the list. The customers' uploads are not backed up at all.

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

This is the output of `demo/run.sh`, which uses synthetic data.

## Quick start

No AI agent needed. You need Node.js, Python 3.9+ and Docker running locally, on macOS or Linux:

```bash
npx will-it-restore backup.dump --repo .
```

<p align="center"><img src="assets/cli.gif" width="800" alt="npx will-it-restore warns that a table and a volume are missing from the backup, and passes after the backup script is fixed"></p>

`--repo` compares the backup with the code in that folder. Pass all backups of a project together, such as `shop.dump uploads.tar.gz`, to see what none of them covers.

### In CI

Run it on a schedule, on a runner that can read your backups. For GitHub Actions:

```yaml
on:
  schedule:
    - cron: "0 5 * * *"
jobs:
  restore:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - run: ./download-latest-backup.sh backup.dump   # yours: S3, SSH, ...
      - run: npx -y will-it-restore backup.dump --repo . --strict
```

| Exit code | Meaning |
|---|---|
| 0 | PASS, or WARN without `--strict` |
| 1 | FAIL, or WARN with `--strict` |
| 2 | Could not be tested: no Docker, missing extension, limit reached |

- **Set `max_data_age_hours`** in the [config](skills/will-it-restore/references/config.md). A download gives the file a new date, and plain `pg_dump` files do not store their own, so only the data shows that a backup is old.
- **`--json FILE`** saves the full result.
- **Docker-in-Docker is not supported**, which includes the usual GitLab setup with `DOCKER_HOST=tcp://docker`. The job must run directly on a machine with Docker.
- The runner holds a full copy of your data while it works. Use one you trust with that.
- Job logs show table names and row counts. In a public repository, anyone can read them.

## Install the agent skill

The agent goes further: it finds the backups, explains each warning from your code and git history, and suggests a fix.

```bash
npx skills add typed-dev/will-it-restore
```

Then ask: *"Do our backups actually work?"*

<details>
<summary><b>Other ways to install</b></summary>

As a Claude Code plugin:

```bash
claude plugin marketplace add typed-dev/will-it-restore
claude plugin install will-it-restore@will-it-restore
```

By hand: copy `skills/will-it-restore` into your agent's skills folder. Without Node.js, run `python3 skills/will-it-restore/scripts/will_it_restore.py` directly.
</details>

| | `npx will-it-restore` | Agent skill |
|---|---|---|
| Restore, counts, freshness, comparison with code | yes | yes |
| Finds the backups | with `find`, in folders you name | yes, from your scripts and configs |
| Explains why something is missing | no | yes |
| ORMs other than Prisma | no | reads the models |
| Data sent to an AI provider | none | table names, counts and other facts |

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
- **No native Windows support.** Use WSL.
- **Named Compose volumes only.** Bind mounts, object storage and Kubernetes are not checked.
- **The image must have your extensions.** Without them the result is UNTESTED; pass `--image`.
- **No encrypted, xz, zstd or bzip2 files, physical backups or point-in-time recovery.**
- **Table and role names are shown to the agent.** If those are secret, do not use it.
- **Containers are not a perfect boundary.** Test backups you made, not files from strangers.

## Alternatives

If you want built-in scheduling, alerts and history, look at [backup-restore-tester](https://github.com/heetdalsania/backup-restore-tester) (restic, Borg, Kopia), [restore-drill](https://github.com/RamazanKara/restore-drill) (Kubernetes, Redis, etcd), [pg-restore-check](https://github.com/coderion/pg-restore-check) (PostgreSQL) or [dumpproof](https://github.com/Guihakka2/dumpproof) (one command).

## Development

```bash
tests/run.sh          # everything, 4 suites at a time (JOBS=2 for less load)
python3 -m unittest tests.test_unit   # no Docker needed
```

The tests create their own databases and cover good, cut-off, empty, stale and wrong-version backups, plus isolation, limits, cleanup and row values leaking through errors.

## License

[MIT](LICENSE). The banner letters are outlines of [Inter](https://github.com/rsms/inter) (SIL Open Font License).
