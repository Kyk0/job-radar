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
- Workable has no published rate limit. At 1 request/s its first 429 came after about 530 requests, so its floor was
  2.5 s per request (`migrations/0002_host_floor.sql`). The quota over a longer time is about 50 requests in 10 minutes, so
  the floor is 12 s now (`0050_workable_floor.sql`). Reading all its boards once takes more than a day.
- robots.txt is checked for redirect targets as well (added in the evening; 40 redirects to another host came before it).
- Personal data: names are removed after a contact label, beside contact data, before a role, and wherever the same name
  appears again in the advert. Removing every name would also remove company, product and city names. Bodies are cleaned
  before they are saved; the hash is that of the cleaned body. Some names remain: `reports/pii_check.md`.
- The first cleaning rules were not enough. A second check with other patterns found addresses and phone numbers in saved
  pages, so all old files were cleaned again and the originals deleted after a comparison of the parsed jobs.
- Six phone numbers from real adverts were in an old version of a test. The local git history was rewritten once before
  the first upload to replace them with made-up numbers. Commit dates, authors and messages did not change.
- The daily crawl has a budget of 4 hours. Known boards come first, boards never read come after them. What does not fit
  is marked "time budget" and tried the next day. Only Workable needs more than that.
- Closing a run counted snapshots with one subquery per board. That was fine for 50 boards and did not finish in
  minutes for 17,000. It is one grouped join now, about 3 seconds. Found only when the full amount of data was there.
- The parser agent's pst_lt parser followed links to a job board (cvbankas.lt): 6 pages were fetched. The parser was
  withdrawn, its jobs and captures deleted, and links to other sites are dropped now.
- Run 1 (`live:2026-12-26`) was stopped by the owner. Its `finished_at` is the time of its last request, not the later
  time at which the row was closed.
- Docker is not used on this machine. Only the CI file describes a PostgreSQL service container; CI has not run yet.
- The first full Airflow run hung for 47 minutes after its time budget was over. Forked parse workers had a copy of the
  pipe of the Playwright helper, so the helper never saw its input close. It was closed by hand and the run went on.
  Workers come from a fork server now, closing the browser has a time limit, and `tests/test_browser_close.py` covers it.
- Ashby and Greenhouse board names from Common Crawl differ in upper and lower case (`Acme`, `acme`), but both open the
  same board. 80 boards and 1,704 open jobs were counted twice until 27 December. `pipeline/mirrors.py` drops them now.
- robots.txt lines with `@` (such as `Disallow: /@user/`) were lost when stored until 26 December.
- An independent review on 27 December found these errors, all fixed the same day with a test in
  `tests/test_review_findings.py`: a robots.txt that redirects on its own host stopped that host; jobs of a vanished board
  stayed open; two bad days closed a board (now a much smaller list must hold for three days); unread Workable boards never got
  a turn; ads with different requisition numbers were merged; an error after a download was retried without end; a redirect did
  not take a time slot; robots.txt files with a byte order mark lost their first line.
- robots.txt lines with `@`: checked in the same review. No logged request or redirect target has `@` in its address, so
  none of them broke such a rule.
- 50 boards with a test or demo name were removed (`excluded_boards.csv`). Some may show real ads, but we cannot tell.
