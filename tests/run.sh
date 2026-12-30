#!/usr/bin/env bash
# Runs every suite, a few at a time so a laptop stays usable.
set -u
cd "$(dirname "$0")/.." || exit 1
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT
export logs
suites="test_docker.MySQLTest test_docker.MariaDBTest test_docker.PostgresTest test_docker.LimitsTest
  test_docker.FilesTest test_docker.PostgresVersionTest test_unit"
# shellcheck disable=SC2016,SC2086
printf '%s\n' $suites | xargs -P "${JOBS:-4}" -n 1 sh -c '
  if python3 -W ignore -m unittest "tests.$1" >"$logs/$1" 2>&1; then echo "ok    $1  $(tail -3 "$logs/$1" | head -1)"
  else echo "FAIL  $1"; cat "$logs/$1"; exit 1; fi' run
