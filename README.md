# Job Radar

Job Radar reads open jobs straight from company job boards and career pages once a day, keeps the history in PostgreSQL,
finds duplicates and reposts, and offers a search page and alerts for jobs that match `profile.yaml`.

![Search page](docs/search.png)

## Results

All numbers, with the query behind each of them, are in [RESULTS.md](RESULTS.md).

| Measured on 27 December 2026 | |
|---|--:|
| Open jobs, live / unique | 428,690 / 421,288 |
| Company boards with open jobs | 18,736 |
| Own career pages with a tested parser | 223, of them 184 written by the parser agent |
| Requests that succeeded, without 404/410 | 99.94 % (86.20 % if 404/410 count as failures) |
| History from web archives | 14 months, 42,768 jobs |
| Reposted jobs in a sample of 1,036 boards | 3.45 % |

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

Airflow (LocalExecutor) starts the daily chain: discover, fetch, parse, drop mirrors, finalize, check, find duplicates,
find reposts, write alerts, delete old raw files.

- **Queue and resume.** Every request is a row in PostgreSQL. "Request done" and "response saved" are one transaction.
  After `kill -9` the crawler goes on where it was: [reports/crash_proof.txt](reports/crash_proof.txt).
- **Politeness.** At most one request per second per host, and a whole platform counts as one host. robots.txt is checked
  for every host and for redirect targets. `Retry-After` is obeyed. The user agent links to this repository.
- **Raw first.** Bodies are saved compressed, so parsers can run again without new requests. Contact data is removed
  before a body is written to disk.
- **"Not seen" is not "closed".** Only a complete list closes a job. A broken page closes nothing.
- **Parser agent.** A coding agent gets saved pages of one site and writes a parser. It is accepted only if it is right on
  pages the agent did not see: [reports/parser_agent.md](reports/parser_agent.md).
- **History.** Old copies of job boards come from Common Crawl with their real capture date:
  [reports/history.md](reports/history.md).

Sources, their terms and what was skipped: [SOURCES.md](SOURCES.md). Why things are built this way, and mistakes made on
the way: [DECISIONS.md](DECISIONS.md). The design in simple words: [INTERVIEW.md](INTERVIEW.md).

## Run it

You need Linux with systemd, the PostgreSQL 16 server programs, Python 3.12 and [uv](https://docs.astral.sh/uv/).
Docker is not used. The unit files expect the project in `~/job-radar`.

```sh
uv sync                                  # environment
cp .env.example .env                     # then set a password and your repository link
mkdir -p var/run                         # the database socket lives here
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

Checks: `deploy/test.sh` runs ruff, mypy and all tests. Test data is made up and lives in throwaway databases.

Stop everything:

```sh
systemctl --user disable --now jobradar-api jobradar-airflow@{api-server,scheduler,dag-processor} jobradar-postgres
```

## Limits

- Company names on Lever, Ashby and Personio are often the board name, because the feeds do not give another one.
- Workable has a hidden request quota, so only a part of its boards is read per day.
- Archive copies are weeks apart and long lists are cut there, so repost numbers are a lower limit for a biased sample.
- Rules and a small language model remove contact data. They miss some names; the measured rest is in
  [reports/pii_check.md](reports/pii_check.md).
- Level and country are derived from title and location. Unknown stays empty.

Cities: GeoNames, CC BY 4.0. Companies with their own career page: Wikidata, CC0.
