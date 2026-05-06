-- name: trips_failed_recent
-- description: 최근 N분 동안 실패(canceled / failed) 처리된 trip
-- params: minutes (int, default 60)
-- pii_columns: passenger_phone, passenger_name

SELECT
  id,
  status,
  cancel_reason,
  passenger_id,
  passenger_phone,
  passenger_name,
  fare,
  created_at,
  canceled_at
FROM trips
WHERE status IN ('canceled', 'failed')
  AND COALESCE(canceled_at, created_at) >= NOW() - INTERVAL :minutes MINUTE
ORDER BY COALESCE(canceled_at, created_at) DESC
LIMIT 50;
