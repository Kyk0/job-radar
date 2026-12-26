-- Reposts. First run: python -m jobradar.archive.loader --finalize && python -m jobradar.pipeline.reposts
-- Then: deploy/psql.sh -f reports/reposts.sql      Rules: src/jobradar/pipeline/reposts.py
-- Live and archived snapshots together. "Full list day" = a day on which the whole job list of a board was seen.
\pset null '-'
CREATE TEMP TABLE jd AS SELECT * FROM repost_job_days;
CREATE INDEX ON jd (job_id); ANALYZE jd;
CREATE TEMP TABLE covered AS
SELECT d.source_id, d.job_id, s.kind, min(d.day) AS first_day, max(d.day) AS last_day,
  -- the job was missing from a full list after it had been seen: only such a job can be a repost
  EXISTS (SELECT 1 FROM complete_days c WHERE c.source_id=d.source_id AND c.day > min(d.day)
          AND NOT EXISTS (SELECT 1 FROM jd x WHERE x.job_id=d.job_id AND x.day=c.day)) AS left_list
FROM jd d JOIN sources s ON s.id=d.source_id GROUP BY 1,2,3;
CREATE INDEX ON covered (job_id); ANALYZE covered;

\echo '1. Sample: boards with at least 3 full list days, and their jobs'
SELECT count(DISTINCT rs.source_id) AS boards, count(DISTINCT s.company_id) AS companies, sum(rs.days) AS full_list_days,
  percentile_disc(0.5) WITHIN GROUP (ORDER BY rs.days) AS median_days_per_board,
  (SELECT count(*) FROM covered) AS jobs, (SELECT count(*) FROM covered WHERE left_list) AS jobs_seen_to_leave,
  min(first_day) AS first_day, max(last_day) AS last_day
FROM repost_sources rs JOIN sources s ON s.id=rs.source_id;

\echo '2. Reposted jobs by kind (a job counts once per kind) and share of all jobs of the sample'
WITH r AS (
  SELECT kind, old_job_id FROM reposts UNION ALL SELECT 'any kind', old_job_id FROM reposts
  -- "nearly the same" can also be a template that an agency fills in for another client
  UNION ALL SELECT CASE WHEN (evidence->>'same_hash')::boolean THEN 'new_id: exactly the same text'
                        ELSE 'new_id: nearly the same text' END, old_job_id
  FROM reposts WHERE kind='new_id_same_text')
SELECT kind, count(*) AS events, count(DISTINCT old_job_id) AS jobs,
  round(100.0*count(DISTINCT old_job_id)/(SELECT nullif(count(*),0) FROM covered),2) AS pct_of_jobs,
  round(100.0*count(DISTINCT old_job_id)/(SELECT nullif(count(*),0) FROM covered WHERE left_list),2) AS pct_of_jobs_that_left
FROM r GROUP BY 1 ORDER BY 1;

\echo '3. By platform'
SELECT c.kind, count(DISTINCT c.source_id) AS boards, count(*) AS jobs, count(*) FILTER (WHERE left_list) AS jobs_that_left,
  count(*) FILTER (WHERE EXISTS (SELECT 1 FROM reposts r WHERE r.old_job_id=c.job_id AND r.kind='reopened')) AS reopened,
  count(*) FILTER (WHERE EXISTS (SELECT 1 FROM reposts r WHERE r.old_job_id=c.job_id AND r.kind='new_id_same_text')) AS new_id_same_text
FROM covered c GROUP BY 1 ORDER BY 1;

\echo '4. Can the text rule be checked? Jobs that left, by whether we know their text'
SELECT c.kind, count(*) FILTER (WHERE j.desc_hash IS NOT NULL) AS text_known, count(*) FILTER (WHERE j.desc_hash IS NULL) AS text_unknown
FROM covered c JOIN jobs j ON j.id=c.job_id WHERE left_list GROUP BY 1 ORDER BY 1;

\echo '5. Same title and place under a new id: weak sign, only the row "same text" is counted as reposts'
SELECT CASE WHEN text_match THEN 'same text' WHEN NOT text_match THEN 'other text' ELSE 'text unknown' END AS text,
  count(*) AS pairs, count(DISTINCT source_id) AS boards FROM repost_candidates GROUP BY 1 ORDER BY 1;

\echo '6. Concentration: boards with a repost, and share of the five boards with the most'
WITH b AS (SELECT source_id, count(DISTINCT old_job_id) AS n FROM reposts GROUP BY 1)
SELECT count(*) AS boards_with_repost, round(100.0*count(*)/(SELECT nullif(count(*),0) FROM repost_sources),1) AS pct_of_boards,
  round(100.0*(SELECT sum(n) FROM (SELECT n FROM b ORDER BY n DESC LIMIT 5) t)/nullif(sum(n),0),1) AS pct_in_top_5 FROM b;

\echo '7. Months of the full list days of the sample'
SELECT to_char(day,'YYYY-MM') AS month, count(*) AS full_list_days, count(DISTINCT source_id) AS boards
FROM complete_days JOIN repost_sources USING (source_id) GROUP BY 1 ORDER BY 1;

\echo '8. Days between two full lists of a board (reposts inside such a gap are invisible)'
SELECT percentile_disc(ARRAY[0.25,0.5,0.75]) WITHIN GROUP (ORDER BY gap) AS quartiles, max(gap) AS longest
FROM (SELECT day - lag(day) OVER (PARTITION BY source_id ORDER BY day) AS gap
      FROM complete_days JOIN repost_sources USING (source_id)) g WHERE gap IS NOT NULL;
