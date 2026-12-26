"""Time the search API on the real data: python reports/search_latency.py

Local requests to our own service, one at a time. Prints the first call and the median of six.
"""

from __future__ import annotations

import json
import statistics
import time
import urllib.request

from jobradar.config import settings

BASE = f"http://127.0.0.1:{settings.api_port}"
PATHS = [
    "/api/jobs",
    "/api/jobs?country=LT&country=LV&country=EE", "/api/jobs?country=US", "/api/jobs?remote=true",
    "/api/jobs?workplace=remote&country=DE&level=senior", "/api/jobs?skills=python",
    "/api/jobs?skills=python&skills=airflow&skills=sql", "/api/jobs?q=engineer",
    "/api/jobs?q=engineer&sort=date",
    "/api/jobs?q=data+engineer", "/api/jobs?q=%22web+scraping%22", "/api/jobs?q=zookeeper",
    "/api/jobs?q=python+-senior&posted_within_days=7", "/api/jobs?q=python&level=junior&level=unknown",
    "/api/jobs?company=stripe", "/api/jobs?company=a&q=sales", "/api/jobs?posted_within_days=1",
    "/api/jobs?include_closed=true", "/api/jobs?q=engineer&include_closed=true", "/",
]


def get(path: str) -> bytes:
    with urllib.request.urlopen(BASE + path, timeout=30) as reply:
        return bytes(reply.read())


def main() -> None:
    stats = json.loads(get("/api/stats"))
    print(f"{stats['all_jobs']} jobs, {stats['open_jobs']} open, counted at {stats['computed_at']}")
    print("first ms  median ms  request")
    for path in PATHS:
        times = []
        for _ in range(6):
            start = time.perf_counter()
            get(path)
            times.append((time.perf_counter() - start) * 1000)
        print(f"{times[0]:8.0f}  {statistics.median(times):9.0f}  {path}")


if __name__ == "__main__":
    main()
