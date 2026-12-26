# Load test on a local mock server

**These numbers come from made-up pages served on 127.0.0.1. They are not real jobs or sites.**
They show what the crawler and the database can do; a real run is limited by the polite
interval between requests to one host (1 second by default).
Written by `python -m jobradar.loadtest --pages 100000` at 2026-12-26T02:30:50+00:00; raw
numbers in `loadtest.json`. The test database and raw files are deleted after the test.

Faults on the first answer of a URL: 1.0% 429 with Retry-After 1 s,
2.0% 500, 0.5% slow (2.0 s), 0.5% broken off in the
middle. Every other answer waits 20 ms. 200 connections.
The machine is shared; its load at the start was 10.1 on
64 CPUs.

| | |
|---|---|
| Pages requested | 100000 |
| Pages fetched in the end | 100000 (100.000%) |
| HTTP attempts, of them failed | 103468, 3468 |
| Crawl time | 236.5 s, 422.8 pages/s |
| Peak memory of the crawler | 89.2 MB |
| Parse time | 101.7 s, 983.6 jobs/s with 16 workers |
| Peak memory of the parser | 112.3 MB |
| Peak memory of the largest parse worker | 159.8 MB |
| Jobs published by the mock / in the database | 100000 / 100000 |
| Lost / unexpected jobs | 0 / 0 |
| Captures / job snapshots | 100000 / 100000 |

Response time per attempt, seen by the crawler (includes waiting in the client):

| Answer | Attempts | p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|
| all | 103468 | 30 | 40 | 122 |
| 200 | 100000 | 30 | 40 | 123 |
| 500 | 1991 | 30 | 39 | 108 |
| 429 | 1000 | 30 | 40 | 56 |
| 200 (broken body) | 477 | 35 | 47 | 111 |
