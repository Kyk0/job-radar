#!/bin/sh
# Open psql on the project database: deploy/psql.sh -c 'select 1'
cd "$(dirname "$0")/.." && set -a && . ./.env && set +a
PGPASSWORD=$JR_PG_PASSWORD exec psql -h "$JR_PG_HOST" -p "$JR_PG_PORT" -U "$JR_PG_USER" -d "${JR_DB_OVERRIDE:-$JR_PG_DB}" "$@"
