#!/bin/sh
# Create the Airflow database and settings (LocalExecutor). Secrets stay in var/, outside git.
set -eu
cd "$(dirname "$0")/.."; ROOT=$PWD
set -a; . ./.env; set +a
mkdir -p var/airflow; umask 077
export PGPASSWORD=$JR_PG_PASSWORD
psql -h "$JR_PG_HOST" -p "$JR_PG_PORT" -U "$JR_PG_USER" -d postgres -Atc \
  "select 1 from pg_database where datname='airflow'" | grep -q 1 ||
  createdb -h "$JR_PG_HOST" -p "$JR_PG_PORT" -U "$JR_PG_USER" airflow
[ -f var/airflow/secret ] || openssl rand -hex 32 > var/airflow/secret
SECRET=$(cat var/airflow/secret)
cat > var/airflow/env <<EOF
JOBRADAR_HOME=$ROOT
AIRFLOW_HOME=$ROOT/var/airflow
AIRFLOW__CORE__EXECUTOR=LocalExecutor
AIRFLOW__CORE__PARALLELISM=8
AIRFLOW__CORE__DAGS_FOLDER=$ROOT/dags
AIRFLOW__CORE__LOAD_EXAMPLES=False
AIRFLOW__CORE__SIMPLE_AUTH_MANAGER_USERS=admin:admin
AIRFLOW__CORE__EXECUTION_API_SERVER_URL=http://127.0.0.1:$JR_AIRFLOW_PORT/execution/
AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=postgresql+psycopg2://$JR_PG_USER:$JR_PG_PASSWORD@$JR_PG_HOST:$JR_PG_PORT/airflow
AIRFLOW__DATABASE__SQL_ALCHEMY_POOL_SIZE=5
AIRFLOW__API__HOST=127.0.0.1
AIRFLOW__API__PORT=$JR_AIRFLOW_PORT
AIRFLOW__API__WORKERS=1
AIRFLOW__API__SECRET_KEY=$SECRET
AIRFLOW__API_AUTH__JWT_SECRET=$SECRET
AIRFLOW__API__BASE_URL=http://127.0.0.1:$JR_AIRFLOW_PORT
AIRFLOW__SCHEDULER__ENABLE_HEALTH_CHECK=False
EOF
set -a; . var/airflow/env; set +a
.venv-airflow/bin/airflow db migrate
for part in api-server scheduler dag-processor; do
  systemctl --user link "$ROOT/deploy/jobradar-airflow@.service" 2>/dev/null || true
  systemctl --user enable "jobradar-airflow@$part"
done
systemctl --user daemon-reload
systemctl --user start jobradar-airflow@api-server jobradar-airflow@scheduler jobradar-airflow@dag-processor
