"""Daily run: discover -> fetch -> parse -> finalize -> check -> duplicates -> reposts -> alerts.

Airflow only decides when and in what order. All logic is in the jobradar package, in its own
virtual environment, so every step can also be started by hand with the same command.
Each task is safe to repeat: the run key is the date, and a second start continues the same run.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG
from airflow.timetables.trigger import CronTriggerTimetable

ROOT = os.environ["JOBRADAR_HOME"]
BIN = f"cd {ROOT} && exec .venv/bin"
# The day this run really started (UTC). Not the slot date: after a pause Airflow also starts the last
# missed slot, and data collected today must not carry yesterday's date.
KEY = "live:{{ dag_run.start_date.strftime('%Y-%m-%d') }}"

with DAG(
    dag_id="jobradar_daily",
    description="Collect open jobs, check them, find duplicates, write alerts",
    # Trigger timetable: the run dated today starts today, not one day later.
    schedule=CronTriggerTimetable("0 6 * * *", timezone="UTC"),
    start_date=datetime(2026, 12, 26, 1),
    catchup=False,  # a missed day cannot be collected later; old data comes from the archive DAG
    max_active_runs=1,
    default_args={"retries": 3, "retry_delay": timedelta(minutes=5)},
    tags=["jobradar"],
) as dag:
    def step(name: str, command: str, hours: float = 1) -> BashOperator:
        return BashOperator(
            task_id=name, bash_command=f"{BIN}/{command}", append_env=True,
            execution_timeout=timedelta(hours=hours),
        )

    discover = step("discover", "jobradar discover")
    fetch = step("fetch", f"jobradar fetch --max-hours 11 --run-key {KEY}", hours=12)
    parse = step("parse", "jobradar parse", hours=2)
    mirrors = step("drop_mirrors", "python -m jobradar.pipeline.mirrors")
    finalize = step("finalize", f"jobradar finalize --run-key {KEY}")
    check = step("check", f"python -m jobradar.pipeline.checks --run-key {KEY}")
    duplicates = step("find_duplicates", "python -m jobradar.pipeline.dedupe")
    reposts = step("find_reposts", "python -m jobradar.pipeline.reposts")
    alerts = step("write_alerts", "python -m jobradar.pipeline.alerts")
    clean = step("delete_old_raw_files", "python -m jobradar.pipeline.cleanup")
    discover >> fetch >> parse >> mirrors >> finalize >> check >> duplicates >> reposts >> alerts >> clean
