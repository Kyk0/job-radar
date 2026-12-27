-- Workable answers 429 after about 50 requests in 10 minutes, measured on 25 December 2026.
INSERT INTO host_state(host_key, interval_s, min_interval_s) VALUES ('workable.com', 12, 12)
ON CONFLICT (host_key) DO UPDATE SET min_interval_s = greatest(host_state.min_interval_s, 12),
                                     interval_s = greatest(host_state.interval_s, 12);
