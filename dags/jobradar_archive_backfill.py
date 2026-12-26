"""History by month, from Common Crawl. Paused by default; run it as an Airflow backfill:

    airflow backfill create --dag-id jobradar_archive_backfill \
        --from-date 2025-11-01 --to-date 2026-12-01 --max-active-runs 1

One DAG run = one month = the crawls that started in it. Records loaded before are skipped, so a
repeated backfill adds nothing. Capture dates come from the archive, never from the DAG run.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG
from airflow.timetables.trigger import CronTriggerTimetable

ROOT = os.environ["JOBRADAR_HOME"]

with DAG(
    dag_id="jobradar_archive_backfill",
    description="Load old copies of job boards as snapshots with their real capture date",
    schedule=CronTriggerTimetable("0 0 1 * *", timezone="UTC"),
    start_date=datetime(2025, 11, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    params={"max_records": 300},
    tags=["jobradar", "archive"],
) as dag:
    load = BashOperator(
        task_id="load_month",
        bash_command=(
            f"cd {ROOT} && CRAWLS=$(.venv/bin/python -m jobradar.archive.months "
            "{{ logical_date.strftime('%Y-%m') }}) && "
            '{ [ -n "$CRAWLS" ] || { echo "no crawl in this month"; exit 0; }; } && '
            ".venv/bin/python -m jobradar.archive.loader --crawls $CRAWLS "
            "--max-records {{ params.max_records }}"
        ),
        append_env=True,
        execution_timeout=timedelta(hours=3),
    )
    snapshots = BashOperator(
        task_id="rebuild_snapshots",
        bash_command=f"cd {ROOT} && .venv/bin/python -m jobradar.archive.loader --finalize",
        append_env=True,
    )
    load >> snapshots
