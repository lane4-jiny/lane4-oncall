-- name: trips_recent
-- description: 최근 N분 동안 생성된 trip 목록
-- params: minutes (int, default 30)
-- pii_columns: passenger_phone, passenger_name, driver_phone

SELECT
  id,
  status,
  passenger_id,
  passenger_phone,
  passenger_name,
  driver_id,
  driver_phone,
  pickup_address,
  dropoff_address,
  fare,
  created_at
FROM trips
WHERE created_at >= NOW() - INTERVAL :minutes MINUTE
ORDER BY created_at DESC
LIMIT 50;
