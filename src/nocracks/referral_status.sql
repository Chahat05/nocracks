-- Referral status mart. Plain SQL (QUALIFY, window functions, DATEDIFF) that runs on DuckDB here
-- and is written to the dialect Snowflake also accepts. Not yet run on a Snowflake account.

-- one row per appointment: its newest status, deduped across resent files
CREATE OR REPLACE TABLE int_appointment AS
SELECT system, appt_id, mrn, status, start_utc, updated_utc, file
FROM stg_events
WHERE status IS NOT NULL AND mrn IS NOT NULL
QUALIFY ROW_NUMBER() OVER (PARTITION BY system, appt_id ORDER BY updated_utc DESC, status = 'arrived' DESC) = 1;

-- appointments that belong to a linked referral: same system, same patient, first booked after intake
CREATE OR REPLACE TABLE int_referral_appt AS
WITH first_seen AS (
    SELECT system, appt_id, MIN(updated_utc) AS first_utc
    FROM stg_events WHERE status IS NOT NULL GROUP BY 1, 2
)
SELECT r.referral_id, a.*
FROM referrals r
JOIN links l USING (referral_id)
JOIN int_appointment a ON a.system = r.receiving_system AND a.mrn = l.mrn
JOIN first_seen f ON f.system = a.system AND f.appt_id = a.appt_id
WHERE l.status = 'linked' AND f.first_utc >= r.received_at - INTERVAL 1 DAY;

CREATE OR REPLACE TABLE referral_status AS
WITH agg AS (
    SELECT referral_id,
           COUNT(*) AS n_appts,
           MAX(CASE WHEN status = 'arrived' THEN 1 ELSE 0 END) AS any_arrived,
           MAX(CASE WHEN status = 'booked' AND start_utc > (SELECT as_of FROM run_meta) THEN 1 ELSE 0 END) AS any_future,
           MAX(CASE WHEN status = 'booked' AND start_utc <= (SELECT as_of FROM run_meta) THEN 1 ELSE 0 END) AS any_past_open,
           MAX(CASE WHEN status = 'noshow' THEN 1 ELSE 0 END) AS any_noshow,
           MAX(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS any_cancel
    FROM int_referral_appt GROUP BY 1
),
base AS (
    SELECT r.referral_id, r.receiving_system, r.received_at, r.app_status, l.status AS link_status, l.mrn,
           DATEDIFF('day', r.received_at, (SELECT as_of FROM run_meta)) AS age_days,
           CAST(DATEDIFF('day', (SELECT start_ts FROM run_meta), r.received_at) AS INTEGER) AS recv_day,
           COALESCE(a.n_appts, 0) AS n_appts, a.any_arrived, a.any_future, a.any_past_open, a.any_noshow, a.any_cancel
    FROM referrals r JOIN links l USING (referral_id) LEFT JOIN agg a USING (referral_id)
),
called AS (
    SELECT *,
        CASE
            WHEN link_status = 'review' THEN 'needs_review'
            WHEN any_arrived = 1 THEN 'seen'
            WHEN any_future = 1 THEN 'booked'
            WHEN any_past_open = 1 THEN 'needs_review'
            WHEN any_noshow = 1 THEN 'no_show'
            WHEN any_cancel = 1 THEN 'cancelled_not_rebooked'
            WHEN age_days >= (SELECT lost_after_days FROM run_meta) THEN 'never_scheduled'
            ELSE 'pending'
        END AS raw_outcome
    FROM base
)
SELECT c.*,
       -- a referral is only called lost, cancelled or no-show if the feed that would show
       -- otherwise was healthy from intake until now
       CASE WHEN c.raw_outcome IN ('never_scheduled', 'pending', 'cancelled_not_rebooked', 'no_show')
             AND EXISTS (SELECT 1 FROM feed_unhealthy u WHERE u.system = c.receiving_system AND u.day >= c.recv_day)
            THEN 'unknown_feed_issue' ELSE c.raw_outcome END AS outcome,
       (c.app_status = 'scheduled' AND c.raw_outcome IN ('never_scheduled', 'cancelled_not_rebooked', 'no_show')) AS stale_app_status
FROM called c;
