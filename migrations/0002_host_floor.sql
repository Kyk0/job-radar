-- The interval a host never goes below: 1 s, its Crawl-delay, or a limit we measured.
-- After a 429 interval_s grows; with every good answer it returns slowly towards this floor.
ALTER TABLE host_state ADD COLUMN min_interval_s real NOT NULL DEFAULT 1.0;
UPDATE host_state SET min_interval_s = interval_s;
-- Workable: no published limit. At 1 request/s the first 429 came after about 530 requests in 10 minutes.
INSERT INTO host_state(host_key, interval_s, min_interval_s) VALUES ('workable.com', 2.5, 2.5)
ON CONFLICT (host_key) DO UPDATE SET interval_s = 2.5, min_interval_s = 2.5;
