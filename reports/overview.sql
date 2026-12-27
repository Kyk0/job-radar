-- Main numbers for README.md and RESULTS.md:  deploy/psql.sh -f reports/overview.sql
-- Run it after finalize, mirrors, dedupe and reposts. Live and archive are never added together.
\pset null '-'
\echo '1. Collected live: open jobs, companies, sources'
SELECT count(*) AS open_jobs, count(DISTINCT j.source_id) AS boards_with_open_jobs,
       count(DISTINCT s.company_id) AS companies_with_open_jobs,
       count(DISTINCT j.desc_hash) AS different_texts
FROM jobs j JOIN sources s ON s.id=j.source_id WHERE j.is_open;

\echo '1c. Open jobs left when every duplicate group counts once'
SELECT count(*) AS open_jobs, count(DISTINCT coalesce(dup_group,-id)) AS unique_jobs,
       count(*)-count(DISTINCT coalesce(dup_group,-id)) AS surplus FROM jobs WHERE is_open;

\echo '1a. A company with two boards has two rows above. The same count by cleaned company name:'
SELECT count(DISTINCT c.name_norm) AS different_company_names FROM jobs j JOIN sources s ON s.id=j.source_id
JOIN companies c ON c.id=s.company_id WHERE j.is_open;

\echo '1b. All jobs in the table: seen live, seen only in the archive'
SELECT count(*) AS all_jobs, count(*) FILTER (WHERE seen_live) AS seen_live,
       count(*) FILTER (WHERE NOT seen_live) AS archive_only FROM jobs;

\echo '2. Boards by platform (active = answered and could be read)'
SELECT s.kind, count(*) AS known, count(*) FILTER (WHERE s.status='active') AS active,
       count(*) FILTER (WHERE s.status='dead') AS dead, count(*) FILTER (WHERE s.status='blocked') AS blocked,
       count(*) FILTER (WHERE s.status='disabled') AS disabled,
       count(*) FILTER (WHERE s.status='candidate') AS not_reached_yet,
       sum((SELECT count(*) FROM jobs j WHERE j.source_id=s.id AND j.is_open)) AS open_jobs
FROM sources s GROUP BY 1 ORDER BY 8 DESC NULLS LAST;

\echo '3. Live requests. A 404 for a board name is an answer (the board is gone), shown apart'
SELECT count(*) AS sent, count(*) FILTER (WHERE q.status='done') AS ok,
       count(*) FILTER (WHERE q.status='failed' AND q.http_status IN (404,410)) AS not_found,
       count(*) FILTER (WHERE q.status='failed' AND coalesce(q.http_status,0) NOT IN (404,410)) AS failed,
       round(100.0*count(*) FILTER (WHERE q.status='done')/count(*),2) AS ok_pct_strict,
       round(100.0*count(*) FILTER (WHERE q.status='done')
         /nullif(count(*) FILTER (WHERE coalesce(q.http_status,0) NOT IN (404,410)),0),2) AS ok_pct_without_404
FROM requests q JOIN runs r ON r.id=q.run_id WHERE r.kind='live' AND q.status IN ('done','failed');

\echo '3a. The same with requests that ended as "time budget" after an error answer counted as failures. This is the headline rate'
WITH q AS (SELECT q.id, q.status, q.http_status, (SELECT coalesce(a.http_status::text, a.error) FROM request_attempts a
             WHERE a.request_id=q.id ORDER BY a.id DESC LIMIT 1) AS last
           FROM requests q JOIN runs r ON r.id=q.run_id WHERE r.kind='live'),
n AS (SELECT count(*) FILTER (WHERE status='done') AS ok,
             count(*) FILTER (WHERE status='failed' AND coalesce(http_status,0) NOT IN (404,410)) AS failed,
             count(*) FILTER (WHERE status='skipped' AND last IS NOT NULL) AS gave_up_after_error FROM q)
SELECT *, round(100.0*ok/(ok+failed+gave_up_after_error),2) AS ok_pct FROM n;

\echo '3b. Live HTTP attempts by result'
SELECT coalesce(a.http_status::text, 'no answer') AS result, count(*) AS attempts
FROM request_attempts a JOIN requests q ON q.id=a.request_id JOIN runs r ON r.id=q.run_id
WHERE r.kind='live' GROUP BY 1 ORDER BY 2 DESC;

\echo '3c. Live requests not sent, by reason'
SELECT q.status, q.error, count(*) FROM requests q JOIN runs r ON r.id=q.run_id
WHERE r.kind='live' AND q.status NOT IN ('done','failed') GROUP BY 1,2 ORDER BY 3 DESC;

\echo '3d. Each run: requests by result'
SELECT r.run_key, count(*) FILTER (WHERE q.status='done') AS ok,
       count(*) FILTER (WHERE q.status='failed' AND q.http_status IN (404,410)) AS not_found,
       count(*) FILTER (WHERE q.status='failed' AND coalesce(q.http_status,0) NOT IN (404,410)) AS failed,
       count(*) FILTER (WHERE q.status='skipped' AND q.error='time budget') AS out_of_time,
       round(extract(epoch FROM max(q.finished_at) FILTER (WHERE q.status='done')
         - min(q.finished_at) FILTER (WHERE q.status='done'))/3600,2) AS hours_first_to_last_answer
FROM requests q JOIN runs r ON r.id=q.run_id WHERE r.kind='live' GROUP BY 1 ORDER BY 1;

\echo '3e. Failed live requests that are not 404 or 410, by last error'
SELECT coalesce(q.http_status::text,'no answer') AS status, left(q.error,40) AS error, count(*)
FROM requests q JOIN runs r ON r.id=q.run_id WHERE r.kind='live' AND q.status='failed'
AND coalesce(q.http_status,0) NOT IN (404,410) GROUP BY 1,2 ORDER BY 3 DESC;

\echo '3f. Last full run per host group: requests answered and time from first to last'
SELECT CASE WHEN s.kind='career_page' THEN 'career pages' ELSE q.host_key END AS host_group, count(*) AS answered,
       (max(q.finished_at)-min(q.finished_at))::interval(0) AS span
FROM requests q JOIN runs r ON r.id=q.run_id JOIN sources s ON s.id=q.source_id
WHERE r.run_key='live:2026-12-27' AND q.status IN ('done','failed') GROUP BY 1 ORDER BY 2 DESC;

\echo '4. Time of the live run per host group (first to last request)'
SELECT CASE WHEN s.kind='career_page' THEN 'career pages' ELSE q.host_key END AS host_group,
       count(*) AS requests, min(a.started_at)::timestamp(0) AS first, max(a.started_at)::timestamp(0) AS last,
       (max(a.started_at)-min(a.started_at))::interval(0) AS span
FROM request_attempts a JOIN requests q ON q.id=a.request_id JOIN runs r ON r.id=q.run_id
LEFT JOIN sources s ON s.id=q.source_id WHERE r.kind='live' GROUP BY 1 ORDER BY 2 DESC;

\echo '5. Own career pages: written by the agent or generic parser, plain HTTP or Playwright'
SELECT CASE WHEN parser LIKE 'site:%' THEN 'written by the agent' ELSE 'generic JobPosting parser' END AS parser,
       count(*) AS active_sites, count(*) FILTER (WHERE needs_js) AS need_playwright,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM jobs j WHERE j.source_id=s.id AND j.is_open)) AS with_open_jobs,
       sum((SELECT count(*) FROM jobs j WHERE j.source_id=s.id AND j.is_open)) AS open_jobs
FROM sources s WHERE kind='career_page' AND status='active' GROUP BY 1;

-- The parser agent has its own report: reports/parser_agent.sql

\echo '6. Age of open jobs in days, from the publish date the platform gives'
SELECT count(*) AS open_jobs, count(published_at) AS with_date,
       percentile_disc(0.25) WITHIN GROUP (ORDER BY (last_seen_at::date-published_at::date)) AS p25,
       percentile_disc(0.5) WITHIN GROUP (ORDER BY (last_seen_at::date-published_at::date)) AS median,
       percentile_disc(0.75) WITHIN GROUP (ORDER BY (last_seen_at::date-published_at::date)) AS p75,
       round(100.0*count(*) FILTER (WHERE published_at < last_seen_at-interval '180 days')/count(published_at),1) AS older_180d_pct
FROM jobs WHERE is_open;

\echo '6b. Open jobs by month of publishing (jobs that closed before today are not in here)'
SELECT to_char(published_at AT TIME ZONE 'UTC','YYYY-MM') AS month, count(*) AS still_open
FROM jobs WHERE is_open AND published_at >= '2025-11-01' GROUP BY 1 ORDER BY 1;

\echo '7. Loaded from the archive (Common Crawl)'
SELECT count(*) AS pages, count(DISTINCT source_id) AS boards,
       count(*) FILTER (WHERE parse_status='ok') AS with_jobs, count(*) FILTER (WHERE parse_status='empty') AS empty,
       count(*) FILTER (WHERE parse_status='error') AS errors,
       min(captured_at)::date AS first_capture, max(captured_at)::date AS last_capture,
       count(DISTINCT to_char(captured_at,'YYYY-MM')) AS months
FROM captures WHERE origin='archive';

\echo '7b. Snapshots by origin'
SELECT origin, count(*) AS job_snapshots, count(DISTINCT job_id) AS jobs, min(snapshot_date), max(snapshot_date)
FROM job_snapshots GROUP BY 1;

\echo '8. Open jobs by country'
SELECT coalesce(country,'unknown') AS country, count(*) FROM jobs WHERE is_open GROUP BY 1 ORDER BY 2 DESC LIMIT 15;
SELECT country, count(*) FROM jobs WHERE is_open AND country IN ('LT','LV','EE') GROUP BY 1 ORDER BY 1;

\echo '9. Filled fields of open jobs, percent'
SELECT round(100.0*count(description)/count(*),2) AS description, round(100.0*count(location_raw)/count(*),2) AS location,
       round(100.0*count(country)/count(*),2) AS country, round(100.0*count(published_at)/count(*),2) AS publish_date,
       round(100.0*count(level)/count(*),2) AS level, round(100.0*count(workplace)/count(*),2) AS workplace,
       round(100.0*count(*) FILTER (WHERE salary_min IS NOT NULL OR salary_max IS NOT NULL)/count(*),2) AS salary
FROM jobs WHERE is_open;
\echo '10. Database size'
SELECT pg_size_pretty(pg_database_size(current_database())) AS size;
