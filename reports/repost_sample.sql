-- 30 random pairs of "same text under a new id" to read by hand. Run: deploy/psql.sh -x -f reports/repost_sample.sql
SELECT s.kind, s.token, o.title AS old_title, n.title AS new_title, o.location_raw AS old_place, n.location_raw AS new_place,
  o.external_id AS old_id, n.external_id AS new_id, r.evidence->>'last_seen_before' AS last_seen, r.gone_seen_on, r.back_seen_on,
  r.evidence->>'same_hash' AS exactly_same_text, r.evidence->>'simhash_distance' AS simhash_distance,
  left(o.description,300) AS old_text, left(n.description,300) AS new_text
FROM reposts r JOIN jobs o ON o.id=r.old_job_id JOIN jobs n ON n.id=r.new_job_id JOIN sources s ON s.id=r.source_id
WHERE r.kind='new_id_same_text' ORDER BY md5('check'||r.old_job_id::text||r.new_job_id::text) LIMIT 30;
