# Changelog

Versions follow [SemVer](https://semver.org).

## 0.1.1

- Demo recordings in the README. The tool itself has not changed

## 0.1.0

First version.

- Restores PostgreSQL, MySQL and MariaDB dumps and tar archives into a container without network, then counts tables, rows and files
- Compares the result with SQL migrations, a Prisma schema and Compose files
- Checks backup age, data freshness, versions and restore time, with optional limits in `.will-it-restore.json`
- Runs with `npx will-it-restore`, in CI, or as an agent skill
