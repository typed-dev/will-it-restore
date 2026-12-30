#!/usr/bin/env bash
# Makes a synthetic shop database, forgets a table in its backup, and checks that backup.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
name="will-it-restore-demo-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1; rm -rf "$tmp"' EXIT
docker run -d --name "$name" --network none -e POSTGRES_HOST_AUTH_METHOD=trust postgres:17 >/dev/null
until docker exec "$name" pg_isready -q -h 127.0.0.1; do sleep 0.5; done
cat "$here"/repo/migrations/*.sql - <<'SQL' | docker exec -i "$name" psql -qX -v ON_ERROR_STOP=1 -U postgres
INSERT INTO customers SELECT i, 'user' || i || '@example.test', now() - i * interval '1 minute' FROM generate_series(1, 2000) i;
INSERT INTO orders SELECT i, 1 + i % 2000, now() - i * interval '1 minute' FROM generate_series(1, 12000) i;
INSERT INTO invoices SELECT i, i, now() FROM generate_series(1, 12000) i;
SQL
# The mistake: a table list that nobody updated when invoices were added.
docker exec "$name" pg_dump -U postgres -Fc -t customers -t orders postgres > "$tmp/shop.dump"
python3 "$here/../skills/will-it-restore/scripts/will_it_restore.py" verify "$tmp/shop.dump" --repo "$here/repo"
