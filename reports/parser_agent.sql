-- The parser agent: every site attempted, what became of it, and the test on unseen pages.
-- Run: deploy/psql.sh -f reports/parser_agent.sql   (parser_checks is filled by jobradar.parser_agent.verify)
\pset footer off
CREATE TEMP VIEW tried AS
SELECT a.site, count(*) AS attempts, bool_or(a.status = 'accepted') AS accepted,
       bool_or(a.reason LIKE 'agent: no job list%') AS said_no_jobs,
       (array_agg(a.reason ORDER BY a.attempt DESC))[1] AS last_reason,
       (array_agg(a.status ORDER BY a.attempt DESC))[1] AS last_status
FROM parser_attempts a WHERE a.attempt > 0 GROUP BY 1;
CREATE TEMP VIEW fate AS
SELECT t.*, k.outcome, k.platform, k.needs_js, s.id AS source_id, s.status AS source_status, s.status_reason,
       CASE WHEN NOT t.accepted THEN NULL
            WHEN s.status = 'active' AND s.parser = 'site:' || t.site THEN '1 active with the agent''s parser'
            WHEN s.status = 'active' AND s.parser = 'jsonld' THEN '2 active, but the generic parser passes too and is used'
            WHEN k.outcome = 'platform' THEN '3 dropped: a hiring platform serves the page'
            WHEN k.outcome = 'excluded' THEN '4 dropped: job board, staffing agency or wrong list'
            WHEN s.status_reason = 'terms of use' THEN '5 dropped: terms of use ban automated access'
            WHEN k.outcome <> 'candidate' THEN '6 dropped: ' || k.outcome
            WHEN s.id IS NULL THEN '7 same list page as another company, used once'
            ELSE '8 other: ' || coalesce(s.status_reason, '') END AS fate
FROM tried t LEFT JOIN career_checks k ON k.site = t.site
LEFT JOIN sources s ON s.company_id = k.company_id AND s.kind = 'career_page';

\echo 1. Sites attempted by the agent and the result
SELECT count(*) AS attempted, count(*) FILTER (WHERE accepted) AS accepted, count(*) FILTER (WHERE NOT accepted) AS not_accepted,
       round(100.0 * count(*) FILTER (WHERE accepted) / count(*), 1) AS accepted_pct, sum(attempts) AS attempts FROM tried;
\echo 2. Why the other sites were not accepted (last attempt)
SELECT CASE WHEN said_no_jobs THEN 'agent: the saved pages hold no list of jobs' ELSE last_status || ': ' ||
         regexp_replace(left(last_reason, 90), '\s+', ' ', 'g') END AS reason,
       count(*) AS sites, string_agg(site, ', ' ORDER BY site) AS names
FROM tried WHERE NOT accepted GROUP BY 1 ORDER BY 2 DESC, 1;
\echo 3. Where the accepted sites are now
SELECT fate, count(*) AS sites, CASE WHEN fate !~ '^[12]' THEN string_agg(site, ', ' ORDER BY site) END AS names
FROM fate WHERE accepted GROUP BY 1 ORDER BY 1;
\echo 4. Attempts needed until the first accepted version
SELECT n AS attempts_needed, count(*) AS sites FROM (
  SELECT site, count(*) FILTER (WHERE attempt <= f) AS n FROM (
    SELECT site, attempt, min(attempt) FILTER (WHERE status = 'accepted') OVER (PARTITION BY site) AS f
    FROM parser_attempts WHERE attempt > 0) x WHERE f IS NOT NULL GROUP BY site) y GROUP BY 1 ORDER BY 1;
\echo 5. Attempts by rules version and status, and cost
SELECT 'rules ' || coalesce(substring(agent from 'harness (\d+)'), '1') || CASE WHEN agent LIKE '%repair' THEN ', repair' ELSE '' END AS agent, count(*) AS attempts, count(DISTINCT site) AS sites, count(*) FILTER (WHERE status = 'accepted') AS accepted,
       count(*) FILTER (WHERE status = 'rejected') AS rejected, count(*) FILTER (WHERE status = 'error') AS error,
       round(sum((coalesce(train_result->'usage', '{}')->>'cost_usd')::numeric), 2) AS cost_usd
FROM parser_attempts WHERE attempt > 0 GROUP BY ROLLUP (1) ORDER BY 1;
\echo 6. Test of the file in use now, on pages the agent never had
SELECT CASE WHEN parser = 'jsonld' THEN 'generic' ELSE 'agent' END AS parser, kind, count(*) AS sources,
       count(*) FILTER (WHERE ok) AS passed, count(*) FILTER (WHERE NOT ok) AS failed,
       count(*) FILTER (WHERE ok IS NULL) AS no_unseen_page, sum((result->>'details_checked')::int) AS job_pages,
       sum((result->>'details_ok')::int) AS job_pages_right, min(checked_at)::timestamp(0) AS checked_from
FROM parser_checks GROUP BY 1, 2 ORDER BY 1, 2;
\echo 7. Pages shared by training and test, compared by SHA-256 (must be 0), and active sources without a check (must be 0)
SELECT (SELECT count(*) FROM parser_checks WHERE train_hashes && test_hashes) AS checks_with_shared_pages,
       (SELECT count(*) FROM sources s WHERE s.kind = 'career_page' AND s.status = 'active' AND NOT EXISTS
         (SELECT 1 FROM parser_checks c WHERE c.source_id = s.id AND c.kind = 'holdout')) AS sources_without_check,
       (SELECT sum(left_out) FROM parser_checks WHERE kind = 'holdout') AS pages_left_out_as_already_seen;
\echo 8. Held-back job pages per agent parser
SELECT (result->>'details_checked')::int AS job_pages, count(*) AS parsers FROM parser_checks
WHERE kind = 'holdout' AND parser <> 'jsonld' GROUP BY 1 ORDER BY 1;
\echo 9. Files that differ from the accepted attempt
SELECT site, accepted_attempt FROM parser_checks WHERE kind = 'holdout' AND parser <> 'jsonld'
AND parser_sha256 IS DISTINCT FROM accepted_sha256 ORDER BY 1;
\echo 10. Parsers the agent repaired after a failure in the real crawl
SELECT a.site, a.attempt, a.status, c.ok AS passes_now, c.result->>'details_checked' AS held_back_pages
FROM parser_attempts a LEFT JOIN parser_checks c ON c.site = a.site AND c.kind = 'holdout'
WHERE a.agent LIKE '%repair' ORDER BY 1;
\echo 11. Playwright: result of the second look at pages without jobs in plain HTML
SELECT outcome, count(*) AS sites FROM career_checks WHERE needs_js OR detail = 'rendered' GROUP BY 1 ORDER BY 2 DESC;
\echo 12. Playwright: active sources that need it
SELECT CASE WHEN s.parser = 'jsonld' THEN 'generic' ELSE 'agent' END AS parser, count(*) AS sources,
       count(*) FILTER (WHERE (c.result->>'listed_with_playwright')::int > 0) AS list_readable_on_last_test,
       sum((c.result->>'listed_with_playwright')::int) AS jobs_on_first_list_pages
FROM sources s LEFT JOIN parser_checks c ON c.source_id = s.id AND c.kind = 'live'
WHERE s.kind = 'career_page' AND s.status = 'active' AND s.needs_js GROUP BY ROLLUP (1) ORDER BY 1;
\echo 13. Every active agent parser
SELECT h.site, h.accepted_attempt AS attempt, cardinality(h.train_hashes) AS train_pages,
       h.result->>'details_checked' AS held_back, h.result->>'details_ok' AS held_back_ok, h.result->>'reference' AS reference,
       l.result->>'details_checked' AS live, l.result->>'details_ok' AS live_ok, left(h.parser_sha256, 12) AS file
FROM parser_checks h LEFT JOIN parser_checks l ON l.site = h.site AND l.kind = 'live'
WHERE h.kind = 'holdout' AND h.parser <> 'jsonld' ORDER BY 1;
