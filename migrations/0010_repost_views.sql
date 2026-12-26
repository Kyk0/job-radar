-- What the repost logic and its report both need. The rules are explained in pipeline/reposts.py.

-- Days on which we saw the whole job list of a source. An empty list proves too little: it is as often
-- a broken page as a company without openings.
CREATE VIEW complete_days AS
SELECT DISTINCT source_id, snapshot_date AS day
FROM source_snapshots WHERE complete AND job_count > 0;

-- Only sources with at least three such days can show "there, gone, back".
CREATE VIEW repost_sources AS
SELECT source_id, count(*) AS days, min(day) AS first_day, max(day) AS last_day
FROM complete_days GROUP BY 1 HAVING count(*) >= 3;

-- Days on which a job of those sources was seen, live or in an archive.
CREATE VIEW repost_job_days AS
SELECT DISTINCT j.source_id, js.job_id, js.snapshot_date AS day
FROM job_snapshots js JOIN jobs j ON j.id = js.job_id JOIN repost_sources USING (source_id);

-- A job that left a complete list, followed by another id with the same title and place.
-- text_match: true = same text, false = other text, NULL = the text of one side is unknown.
CREATE VIEW repost_candidates AS
WITH spans AS (
  SELECT d.source_id, d.job_id, j.title_norm, j.location_norm, min(d.day) AS first_day, max(d.day) AS last_day
  FROM repost_job_days d JOIN jobs j ON j.id = d.job_id GROUP BY 1, 2, 3, 4),
parallel AS (  -- two or more open at once: several openings, not a repost
  SELECT DISTINCT d.source_id, j.title_norm, j.location_norm
  FROM repost_job_days d JOIN jobs j ON j.id = d.job_id
  GROUP BY d.source_id, j.title_norm, j.location_norm, d.day HAVING count(*) > 1),
pairs AS (
  SELECT s.source_id, s.job_id AS new_job_id, s.first_day AS back_day,
         lag(s.job_id) OVER w AS old_job_id, lag(s.last_day) OVER w AS old_last_day
  FROM spans s LEFT JOIN parallel p USING (source_id, title_norm, location_norm)
  WHERE p.source_id IS NULL
  WINDOW w AS (PARTITION BY s.source_id, s.title_norm, s.location_norm ORDER BY s.first_day, s.job_id))
SELECT p.source_id, p.old_job_id, p.new_job_id, p.old_last_day, g.day AS gone_day, p.back_day,
       o.desc_hash IS NOT DISTINCT FROM n.desc_hash AS same_hash,
       bit_count((o.simhash # n.simhash)::bit(64)) AS simhash_distance,
       CASE WHEN o.desc_hash IS NULL OR n.desc_hash IS NULL THEN NULL
            ELSE o.desc_hash = n.desc_hash
                 OR coalesce(bit_count((o.simhash # n.simhash)::bit(64)) <= 3, false) END AS text_match
FROM pairs p
JOIN jobs o ON o.id = p.old_job_id
JOIN jobs n ON n.id = p.new_job_id
CROSS JOIN LATERAL (SELECT min(c.day) AS day FROM complete_days c
                    WHERE c.source_id = p.source_id AND c.day > p.old_last_day) g
WHERE g.day <= p.back_day
  -- The new one must have started after the last sight of the old one. The publish date says so, or, if
  -- there is none, a complete list on that last day in which the new one was missing.
  AND CASE WHEN n.published_at IS NOT NULL
           THEN (n.published_at AT TIME ZONE 'UTC')::date > p.old_last_day
           ELSE EXISTS (SELECT 1 FROM complete_days c
                        WHERE c.source_id = p.source_id AND c.day = p.old_last_day) END;
