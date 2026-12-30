# Job Radar

Job Radar collects open jobs directly from company job boards and career pages every day, keeps their history in
PostgreSQL, finds duplicates and reposts, and serves a fast search page with alerts for jobs that match a profile.

![Search page](docs/search.png)

## In numbers

| Measured on 30 December 2026 | |
|---|--:|
| Open jobs / unique | 452,309 / 446,135 |
| Company boards with open jobs | 19,525 |
| Hiring platforms supported | 7 |
| Company career pages with their own parser | 223, of them 184 written by the parser agent |
| Answered requests, dead links (404/410) not counted | 99.88 % |
| History from web archives | 14 months, 42,768 jobs |
| Load test on a local mock server | 100,000 pages, 0 lost, 423 pages/s, 89 MB memory |
| `kill -9` in the middle of a real crawl | 0 requests lost, 0 sent twice |

The queries are in [`reports/`](reports), their saved results in [`reports/output/`](reports/output).

## Features

- **Search** by text, company, country, level and workplace, with a link to the original advert.
- **Alerts** once a day: jobs are scored against `profile.yaml`, and every score is explained.
- **History**: when a job appeared, when it closed, and whether it was posted again.
- **Duplicates** within one board and between boards of related companies.
- **Polite crawling**: robots.txt, `Retry-After`, and at most one request per second per host.
- **Privacy**: recruiter emails, phones and names are removed automatically before a page is saved
  ([measured here](reports/pii_check.md)).

## How it works

```mermaid
flowchart LR
  CC[Common Crawl URL index] --> D[discover]
  WD[Wikidata] --> D
  D --> Q[(queue in PostgreSQL)]
  Q --> F[async crawler<br/>one time slot per host]
  F --> C[remove contact data] --> R[(raw bodies, zstd)]
  R --> P[parsers] --> DB[(jobs, daily snapshots)]
  CA[Common Crawl old copies] --> C
  A[parser agent] -. writes, tested on unseen pages .-> P
  DB --> X[checks, duplicates, reposts]
  X --> S[FastAPI search]
  X --> L[alert files]
```

Airflow starts the chain once a day.

- **Exact resume.** The queue is a PostgreSQL table. "Request done" and "response saved" are one transaction, so a killed
  crawler goes on where it was ([crash test](reports/crash_proof.txt)).
- **Raw first.** Bodies are stored compressed. Parsers can run again without a new request.
- **"Not seen" is not "closed".** Only a complete list can close a job; a broken page closes nothing.
- **Parser agent.** An LLM coding agent gets saved pages of one site and writes a parser. The parser is accepted only if it
  is right on pages the agent has not seen ([results](reports/parser_agent.md)).
- **Real history.** Old copies of job boards come from Common Crawl with their true capture date
  ([method](reports/history.md)).

More: [design decisions](docs/DECISIONS.md) and [data sources with their terms](SOURCES.md).

## Stack

Python 3.12, asyncio, httpx, selectolax, Playwright, PostgreSQL 16, Airflow, FastAPI, spaCy, systemd, pytest, ruff, mypy.

## Project layout

| Path | Content |
|---|---|
| `src/jobradar/discovery` | finds company boards and career pages |
| `src/jobradar/crawler` | queue, rate limits, robots.txt, browser |
| `src/jobradar/parsers` | platform parsers and one file per career site |
| `src/jobradar/parser_agent` | writes and judges site parsers |
| `src/jobradar/pipeline` | parsing, checks, duplicates, reposts, alerts |
| `src/jobradar/archive` | history from Common Crawl |
| `src/jobradar/api` | search page and API |
| `dags`, `deploy`, `migrations` | Airflow, systemd units, database schema |

## Run it

You need Linux with systemd, the PostgreSQL 16 server programs, Python 3.12 and [uv](https://docs.astral.sh/uv/).
The unit files expect the project in `~/job-radar`.

```sh
uv sync
cp .env.example .env                     # then set a password and your repository link
mkdir -p var/run
/usr/lib/postgresql/16/bin/initdb -D var/pg -U jobradar -A scram-sha-256 -W   # type the password from .env
printf "port=54329\nlisten_addresses='127.0.0.1'\nunix_socket_directories='$PWD/var/run'\n" >> var/pg/postgresql.conf
systemctl --user enable --now $PWD/deploy/jobradar-postgres.service
createdb -h 127.0.0.1 -p 54329 -U jobradar jobradar
.venv/bin/jobradar migrate
.venv/bin/python -m jobradar.discovery.candidates   # company names from Common Crawl, about 7 minutes
.venv/bin/jobradar discover
.venv/bin/jobradar fetch --limit 50 && .venv/bin/jobradar finalize      # a small first run
systemctl --user enable --now $PWD/deploy/jobradar-api.service          # search on http://127.0.0.1:8090
```

For the daily schedule install Airflow into `.venv-airflow`, run `deploy/setup-airflow.sh` and unpause `jobradar_daily`.
Run all checks with `deploy/test.sh`.

## Data credits

Cities: GeoNames, CC BY 4.0. Companies with their own career page: Wikidata, CC0. Archive pages: Common Crawl.
