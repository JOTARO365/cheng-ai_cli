-- What the live server needs from the store.  Idempotent.

-- 1. Monthly partitions of fm_status_history end at 2026-12-31.  Without a
--    partition for a row the whole status write fails; later rows go here.
CREATE TABLE IF NOT EXISTS fm_status_history_default
    PARTITION OF fm_status_history DEFAULT;

-- 2. fm_control may INSERT history rows (202411260002) but could not take the
--    next id, so every insert failed with "permission denied for sequence".
GRANT USAGE ON SEQUENCE fm_status_history_id_seq TO fm_control;
