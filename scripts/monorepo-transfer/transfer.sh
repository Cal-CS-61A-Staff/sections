#!/bin/bash
# Copy the monorepo's MySQL `sections` database into an empty Postgres database
# and migrate it. See docs/migrations.md, "Moving data from the monorepo".
#
# Usage: scripts/monorepo-transfer/transfer.sh [--reset] <target postgres URL>
#
# Needs pgloader and psql, SOURCE_MYSQL_USER and SOURCE_MYSQL_PASSWORD in .env,
# and a Cloud SQL proxy to the monorepo's MySQL on 127.0.0.1:3307.
#
# The target must have no tables, unless --reset is given: then every table and
# type in its public schema that the connecting user owns is dropped first,
# with all of its data. Never use --reset on a database that's live.
set -euo pipefail
RESET=false
if [ "${1:-}" = --reset ]; then RESET=true; shift; fi
TARGET=${1:?usage: transfer.sh [--reset] <target postgres URL>}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
LOAD=$(mktemp -t sections-load)
chmod 600 "$LOAD"
trap 'rm -f "$LOAD"' EXIT

# The load file holds the MySQL password, so it's written here and deleted on exit.
python3 -I - "$REPO/.env" "$TARGET" > "$LOAD" <<'PY'
import sys, urllib.parse as u
env = dict(l.strip().split("=", 1) for l in open(sys.argv[1]) if "=" in l and not l.lstrip().startswith("#"))
q = lambda k: u.quote(env[k].strip('"\''), safe="")
# pgloader doesn't decode %40 and needs a password, so rewrite the target for it:
# "@@" is its escape for "@" (IAM users are emails), and a Cloud SQL proxy with
# --auto-iam-authn ignores the password it's given.
t = u.urlsplit(sys.argv[2])
user = u.unquote(t.username or "").replace("@", "@@")
password = t.password or "unused"
target = f"postgresql://{user}:{password}@{t.hostname}:{t.port or 5432}{t.path}"
print(f"""LOAD DATABASE
  FROM mysql://{q("SOURCE_MYSQL_USER")}:{q("SOURCE_MYSQL_PASSWORD")}@127.0.0.1:3307/sections
  INTO {target}
WITH include drop, create tables, create indexes, reset sequences, foreign keys
-- Match the models: integer and boolean, not pgloader's bigint and smallint.
CAST type int with extra auto_increment to serial drop typemod,
     type int to integer drop typemod,
     type tinyint to boolean drop default drop typemod using tinyint-to-boolean
-- Old login sessions (hundreds of MB); 0003_schema_cleanup drops the table anyway.
EXCLUDING TABLE NAMES MATCHING 'flask_sessions'
ALTER SCHEMA 'sections' RENAME TO 'public'
-- The monorepo defaulted course to 'cs61a'; the models have no default.
AFTER LOAD DO
  $$ ALTER TABLE attendance ALTER COLUMN course DROP DEFAULT; $$,
  $$ ALTER TABLE section ALTER COLUMN course DROP DEFAULT; $$,
  $$ ALTER TABLE session ALTER COLUMN course DROP DEFAULT; $$,
  $$ ALTER TABLE "user" ALTER COLUMN course DROP DEFAULT; $$;""")
PY

TABLES=$(psql -v ON_ERROR_STOP=1 -Atq "$TARGET" -c \
  "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
if [ "$TABLES" != 0 ] && [ "$RESET" != true ]; then
  echo "The target already has $TABLES tables. To replace them and all of their data, pass --reset." >&2
  exit 1
fi
if [ "$RESET" = true ]; then
  echo "== reset (dropping $TABLES tables)"
  # Drop objects one by one, not with DROP OWNED, which would also revoke the
  # user's CREATE on the public schema. Sequences go with their tables.
  psql -v ON_ERROR_STOP=1 -q "$TARGET" <<'SQL'
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT tablename FROM pg_tables
           WHERE schemaname = 'public' AND tableowner = current_user LOOP
    EXECUTE format('DROP TABLE IF EXISTS public.%I CASCADE', r.tablename);
  END LOOP;
  FOR r IN SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
           WHERE n.nspname = 'public' AND t.typtype = 'e' AND pg_get_userbyid(t.typowner) = current_user LOOP
    EXECUTE format('DROP TYPE IF EXISTS public.%I CASCADE', r.typname);
  END LOOP;
END $$;
SQL
  LEFT=$(psql -Atq "$TARGET" -c "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
  if [ "$LEFT" != 0 ]; then
    echo "$LEFT tables are left that this user doesn't own; drop them as their owner." >&2
    exit 1
  fi
fi

echo "== pgloader"
pgloader "$LOAD" 2>&1 | grep -vE 'mysql://' | tail -22
echo "== offerings"
psql -v ON_ERROR_STOP=1 -q "$TARGET" -f "$HERE/link-offerings.sql"
echo "== migrations"
cd "$REPO"
CLOUD_SQL_INSTANCE= DATABASE_URL="$TARGET" FLASK_ENV=development \
  venv/bin/flask --app server.main db upgrade
