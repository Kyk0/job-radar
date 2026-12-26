-- Coverage of the history loaded from Common Crawl. Run: deploy/psql.sh -f reports/coverage_archive.sql
\echo '1. Requests to the archive (skipped = other pages of a company whose first page was not the full list)'
SELECT q.status, coalesce(q.error,'') AS error, count(*) FROM requests q JOIN runs r ON r.id=q.run_id
WHERE r.kind='archive' GROUP BY 1,2 ORDER BY 3 DESC;
\echo '2. Archived pages by platform and parse result'
SELECT s.kind, c.page_type, count(*) AS pages, count(*) FILTER (WHERE parse_status='ok') AS ok,
       count(*) FILTER (WHERE parse_status='empty') AS no_jobs, count(*) FILTER (WHERE parse_status='error') AS errors,
       count(*) FILTER (WHERE parse_status='pending') AS waiting,
       count(*) FILTER (WHERE (c.meta->>'complete')::boolean) AS full_list, sum(jobs_found) AS job_rows
FROM captures c JOIN sources s ON s.id=c.source_id WHERE origin='archive' GROUP BY 1,2 ORDER BY 1,2;
\echo '3. Parse errors'
SELECT s.kind, c.page_type, left(parse_error,80) AS error, count(*) FROM captures c JOIN sources s ON s.id=c.source_id
WHERE origin='archive' AND parse_status='error' GROUP BY 1,2,3 ORDER BY 4 DESC LIMIT 20;
\echo '4. Companies by number of archived list days (any list / full lists with at least one job)'
WITH n AS (SELECT source_id, count(*) AS any_list, count(*) FILTER (WHERE complete AND job_count>0) AS full_list
           FROM source_snapshots WHERE origin='archive' GROUP BY 1)
SELECT k AS days, count(*) FILTER (WHERE any_list=k) AS companies_any, count(*) FILTER (WHERE full_list=k) AS companies_full
FROM n, generate_series(0,14) k GROUP BY 1 HAVING count(*) FILTER (WHERE any_list=k OR full_list=k)>0 ORDER BY 1;
\echo '5. Companies with 3 or more full list days: archive only / archive and live together'
SELECT (SELECT count(*) FROM (SELECT 1 FROM source_snapshots WHERE origin='archive' AND complete AND job_count>0
        GROUP BY source_id HAVING count(*)>=3) x) AS archive_only,
       (SELECT count(*) FROM repost_sources) AS with_live;
\echo '6. Months covered (month of the capture date)'
SELECT to_char(snapshot_date,'YYYY-MM') AS month, count(*) AS list_days, count(DISTINCT source_id) AS companies,
       count(*) FILTER (WHERE complete) AS full_lists, sum(job_count) AS jobs_seen
FROM source_snapshots WHERE origin='archive' GROUP BY 1 ORDER BY 1;
\echo '7. Jobs known from archives'
SELECT count(*) AS jobs, count(*) FILTER (WHERE seen_live) AS also_live, count(*) FILTER (WHERE desc_hash IS NOT NULL) AS with_text,
       count(*) FILTER (WHERE published_at IS NOT NULL) AS with_publish_date
FROM jobs j WHERE EXISTS (SELECT 1 FROM job_snapshots js WHERE js.job_id=j.id AND js.origin='archive');
\echo '8. Jobs seen both in an archive and live: is the text the same?'
SELECT s.kind, count(DISTINCT a.job_id) AS jobs_in_both,
       count(DISTINCT a.job_id) FILTER (WHERE a.desc_hash IS NOT NULL AND l.desc_hash IS NOT NULL) AS text_on_both_sides,
       count(DISTINCT a.job_id) FILTER (WHERE a.desc_hash = l.desc_hash) AS same_text_in_a_copy
FROM job_snapshots a JOIN job_snapshots l ON l.job_id=a.job_id AND l.origin='live' JOIN jobs j ON j.id=a.job_id
JOIN sources s ON s.id=j.source_id WHERE a.origin='archive' GROUP BY 1 ORDER BY 1;
