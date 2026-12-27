-- Reopened jobs with archive lists only: deploy/psql.sh -f reports/reposts_archive_only.sql
-- A job was on a list, was missing from a later complete list, and was on a list again after that.
WITH full_days AS (SELECT source_id, snapshot_date AS day FROM source_snapshots WHERE origin='archive' AND complete AND job_count>0),
boards AS (SELECT source_id FROM full_days GROUP BY 1 HAVING count(*)>=3),
seen AS (SELECT DISTINCT j.source_id, js.job_id, (js.captured_at AT TIME ZONE 'UTC')::date AS day
         FROM job_snapshots js JOIN jobs j ON j.id=js.job_id JOIN boards USING (source_id) WHERE js.origin='archive'),
gaps AS (SELECT source_id, job_id, day, lead(day) OVER (PARTITION BY job_id ORDER BY day) AS next_day FROM seen)
SELECT (SELECT count(*) FROM boards) AS boards, count(DISTINCT job_id) AS jobs,
       count(DISTINCT job_id) FILTER (WHERE EXISTS (SELECT 1 FROM full_days f
         WHERE f.source_id=gaps.source_id AND f.day>gaps.day AND f.day<gaps.next_day)) AS reopened
FROM gaps;
