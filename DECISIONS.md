# Decisions

Dates in the database are UTC. Work started on the evening of 2026-12-25 local time, which was already
2026-12-26 in UTC, so the first live run has the key `live:2026-12-26`.

| # | Decision | Why |
|---|---|---|
| 1 | PostgreSQL 16 from the system's own binaries, private cluster in `var/pg`, port 54329, localhost only | No sudo, no Docker image on a nearly full disk; does not touch the other PostgreSQL on this machine |
| 2 | All services are systemd *user* units in one slice: at most 28 of 64 CPUs and 50 GB memory | "At most half" is enforced by the kernel, not by good behaviour. The only files outside the project folder are the symlinks made by `systemctl --user link` |
| 3 | The queue is a PostgreSQL table (`FOR UPDATE SKIP LOCKED`), not Redis or Celery | One database to run and back up; "request done" and "response stored" commit together, which makes resume exact |
| 4 | Rate limit slots live in the table `host_state` | Two processes (live crawl, archive load) share one limit; it survives restarts |
| 5 | A platform with one subdomain per company counts as one host | It is the same server; 1 request/s is for the platform, robots.txt fetches included |
| 6 | Raw body is saved before parsing, named by its hash | Parsers can be fixed and run again without new requests; equal bodies are stored once |
| 7 | A job is closed only if a *complete* listing no longer has it; a listing that falls below 20% of its last size (from 20 jobs up) is not trusted | A broken page must not close every job of a company |
| 8 | HTTP 404 on a board name from Common Crawl is a normal answer ("this board is gone"), not a failed request. It is still reported separately | Otherwise the success rate would measure how old the name list is |
| 9 | SmartRecruiters skipped although the task named it | Its robots.txt and its API policy do not allow it, see SOURCES.md |
| 10 | Internet Archive skipped; Common Crawl used | See SOURCES.md. Common Crawl's robots.txt disallows `*`, but its own text invites direct downloads; this is a judgement call and is written down there |
| 11 | Level is taken from the title only; unknown stays empty | A guess from the description is often wrong |
| 12 | Names are removed only after a contact label ("Recruiter: ...") or a self-introduction | A rule cannot tell a person's name from a brand; so some names can remain in free text |
| 13 | Plain SQL migrations with a 40-line runner instead of Alembic | Readable, and there is no ORM to generate them from |

## Mistakes made on the way
- The first version built Personio addresses wrongly (`acme.de/xml` instead of `acme.jobs.personio.de/xml`).
  15 requests went to unrelated websites before it was noticed and stopped. Those rows were deleted, so
  they are not in the request numbers.
- For the first ~40 seconds of the large run, robots.txt files of subdomains were fetched outside the rate limit. Fixed.
- Personio answers for one tenant under both `.de` and `.com`. For the first 15 minutes both were collected, so
  jobs were counted twice. Now one address is kept, and `pipeline/mirrors.py` finds such copies on other platforms.
- `jobgether` (2,462 ads at that moment) is a job aggregator that uses Lever and Workable as its own site. The rule is "no job boards", so it is excluded by name in `excluded_boards.csv`. Staffing agencies with their own board stay.
- Unpausing the daily DAG made Airflow start yesterday's missed slot at once, with yesterday's date as run key.
  It ran for about one minute (711 answered requests, all with their true capture time). The answers were moved to
  today's run, the requests stay in the log under `live:2026-12-26:second-start`. The run key is now the real start date.
- Workable has no published rate limit. At 1 request/s its first 429 came after about 530 requests, so its floor is
  2.5 s per request (`migrations/0002_host_floor.sql`).
- robots.txt is checked for redirect targets as well (added in the evening; 40 redirects to another host came before it).
- Personal data: names are searched only near contact data or contact words. Removing every name would also remove
  company, product and city names. Bodies are cleaned before they are saved; the hash is that of the cleaned body.
- The daily crawl has a budget of 4 hours. Known boards come first, boards never read come after them. What does not fit
  is marked "time budget" and tried the next day. Only Workable needs more than that.
- Closing a run counted snapshots with one subquery per board. That was fine for 50 boards and did not finish in
  minutes for 17,000. It is one grouped join now, about 3 seconds. Found only when the full amount of data was there.
- The parser agent's pst_lt parser followed links to a job board (cvbankas.lt): 6 pages were fetched. The parser was
  withdrawn, its jobs and captures deleted, and links to other sites are dropped now.
- Run 1 (`live:2026-12-26`) was stopped by the owner. Its `finished_at` is the time of its last request, not the later
  time at which the row was closed.
- Docker is not used on this machine. Only the CI file describes a PostgreSQL service container; CI has not run yet.
