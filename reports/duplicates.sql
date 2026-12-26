-- Duplicate ads among open jobs. Run after `python -m jobradar.pipeline.dedupe`:
--   deploy/psql.sh -f reports/duplicates.sql
-- The rule is written at the top of src/jobradar/pipeline/dedupe.py.
-- Shares count the SURPLUS ads: a group of 3 equal ads has 2 surplus ones.

\echo 'Overall: open jobs, ads in duplicate groups, surplus ads and their share'
SELECT count(*) AS open_jobs,
       count(dup_group) AS jobs_in_groups,
       count(DISTINCT dup_group) AS groups,
       count(dup_group) - count(DISTINCT dup_group) AS surplus,
       round(100.0 * (count(dup_group) - count(DISTINCT dup_group)) / nullif(count(*), 0), 2)
         AS surplus_pct
FROM jobs WHERE is_open;

\echo 'By cause. A job is counted once, as the job_b of its first cause in this order.'
\echo 'mirror = one tenant that we collect under two addresses (same platform id): our artefact'
WITH pairs AS (
  SELECT d.job_b, CASE
           WHEN d.scope = 'within_source' THEN '3 within one source'
           WHEN a.external_id = b.external_id AND sa.kind = sb.kind THEN '1 mirror of the same board'
           ELSE '2 between boards of related companies' END AS cause
  FROM duplicate_pairs d
  JOIN jobs a ON a.id = d.job_a JOIN jobs b ON b.id = d.job_b
  JOIN sources sa ON sa.id = a.source_id JOIN sources sb ON sb.id = b.source_id
  WHERE a.is_open AND b.is_open),
once AS (SELECT job_b, min(cause) AS cause FROM pairs GROUP BY 1)
SELECT cause, count(*) AS jobs,
       round(100.0 * count(*) / (SELECT count(*) FROM jobs WHERE is_open), 2) AS pct_of_open
FROM once GROUP BY 1 ORDER BY 1;

\echo 'Pairs by scope and rule'
SELECT scope, rule, count(*) AS pairs FROM duplicate_pairs GROUP BY 1, 2 ORDER BY 1, 2;

\echo 'Multi-location postings: same source, title and text, different places. NOT duplicates.'
WITH g AS (
  SELECT count(*) AS n, count(DISTINCT location_norm) AS places FROM jobs
  WHERE is_open AND desc_hash IS NOT NULL
  GROUP BY source_id, title_norm, desc_hash HAVING count(DISTINCT location_norm) > 1)
SELECT count(*) AS openings, sum(n) AS ads, sum(places) - count(*) AS extra_places,
       round(100.0 * sum(n) / (SELECT count(*) FROM jobs WHERE is_open), 2) AS ads_pct_of_open
FROM g;

\echo 'Board pairs that share the most ads'
SELECT sa.kind || ':' || sa.token AS board_a, sb.kind || ':' || sb.token AS board_b, count(*) AS pairs
FROM duplicate_pairs d
JOIN jobs a ON a.id = d.job_a JOIN jobs b ON b.id = d.job_b
JOIN sources sa ON sa.id = a.source_id JOIN sources sb ON sb.id = b.source_id
WHERE d.scope = 'cross_source' GROUP BY 1, 2 ORDER BY 3 DESC, 1 LIMIT 20;
