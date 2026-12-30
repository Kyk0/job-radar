-- Career pages outside hiring platforms, and the parser agent. Run: deploy/psql.sh -f reports/career_pages.sql
\echo 1. Companies checked, by outcome
SELECT outcome, count(*) AS sites, count(*) FILTER (WHERE country IN ('LT','LV','EE')) AS baltic
FROM career_checks k JOIN companies c ON c.id = k.company_id GROUP BY 1 ORDER BY 2 DESC;
\echo 2. Hiring platforms found behind career pages
SELECT platform, count(*) AS sites, count(*) FILTER (WHERE detail LIKE 'new board%') AS new_sources
FROM career_checks WHERE outcome = 'platform' GROUP BY 1 ORDER BY 2 DESC;
\echo 3. Parser agent: sites tried, sites accepted, attempts
WITH a AS (SELECT * FROM parser_attempts WHERE attempt > 0),
s AS (SELECT site, bool_or(status = 'accepted') AS ok, bool_or(reason LIKE 'agent: no job list%') AS no_jobs FROM a GROUP BY 1)
SELECT count(*) AS sites_tried, count(*) FILTER (WHERE ok) AS accepted_sites,
       count(*) FILTER (WHERE NOT ok AND no_jobs) AS agent_said_no_job_list,
       count(*) FILTER (WHERE NOT ok AND NOT no_jobs) AS failed_sites,
       (SELECT count(*) FROM a) AS attempts, (SELECT count(*) FROM a WHERE status = 'accepted') AS accepted_attempts
FROM s;
\echo 3b. Attempts by harness version, and what they cost
SELECT 'rules ' || coalesce(substring(agent from 'harness (\d+)'), '1') || CASE WHEN agent LIKE '%repair' THEN ', repair' ELSE '' END AS agent, count(*) AS attempts, count(DISTINCT site) AS sites, count(*) FILTER (WHERE status = 'accepted') AS accepted,
       count(*) FILTER (WHERE status = 'rejected') AS rejected, count(*) FILTER (WHERE status = 'error') AS errors,
       round(sum((train_result->'usage'->>'cost_usd')::numeric), 2) AS cost_usd
FROM parser_attempts WHERE attempt > 0 GROUP BY 1 ORDER BY 1;
\echo 4. Sites accepted with the generic JSON-LD parser, without an agent
SELECT count(*) AS generic_sites FROM parser_attempts WHERE attempt = 0 AND status = 'accepted';
\echo 5. Independent reference used for the parsers of active sources
SELECT CASE WHEN attempt = 0 THEN 'generic' ELSE 'agent' END AS parser, reference_result->>'reference' AS reference,
       count(*) AS sites, count(*) FILTER (WHERE (reference_result->>'listed_in_sitemap')::int > 0) AS also_in_sitemap,
       count(*) FILTER (WHERE (train_result->>'page_count_agrees')::boolean) AS also_count_on_page,
       sum((holdout_result->>'details_checked')::int) AS holdout_pages, sum((holdout_result->>'details_ok')::int) AS holdout_ok
FROM (SELECT DISTINCT ON (a.site) a.* FROM parser_attempts a JOIN sources s ON s.id = a.source_id
      WHERE a.status = 'accepted' AND s.status = 'active' ORDER BY a.site, (a.attempt = 0) DESC, a.attempt DESC) x
GROUP BY 1, 2 ORDER BY 1, 3 DESC;
\echo 6. Active career page sources
SELECT CASE WHEN parser = 'jsonld' THEN 'generic' ELSE 'agent' END AS parser, status, coalesce(status_reason, '') AS reason,
       count(*) AS sources, count(*) FILTER (WHERE needs_js) AS need_playwright
FROM sources WHERE kind = 'career_page' GROUP BY 1, 2, 3 ORDER BY 1, 2;
\echo 7. Open jobs from career pages, by country of the company
SELECT c.country, count(DISTINCT s.id) AS sources, count(DISTINCT s.id) FILTER (WHERE j.id IS NOT NULL) AS with_jobs,
       count(j.id) AS jobs, count(j.description) AS with_description, count(j.published_at) AS with_date
FROM sources s JOIN companies c ON c.id = s.company_id LEFT JOIN jobs j ON j.source_id = s.id AND j.is_open
WHERE s.kind = 'career_page' AND s.status = 'active' GROUP BY ROLLUP (1) ORDER BY 4 DESC;
\echo 8. Requests of the search for career pages
SELECT purpose, count(*) AS urls, count(*) FILTER (WHERE q.status = 'done') AS ok,
       count(*) FILTER (WHERE q.status = 'skipped') AS skipped_by_policy, count(*) FILTER (WHERE q.status = 'failed') AS failed
FROM requests q JOIN runs r ON r.id = q.run_id WHERE r.run_key LIKE 'validate:career:%' GROUP BY 1 ORDER BY 2 DESC;
\echo 9. Terms of use of the sites with an accepted parser
SELECT terms->>'result' AS result, count(*) FROM career_checks WHERE terms IS NOT NULL GROUP BY 1 ORDER BY 2 DESC;
