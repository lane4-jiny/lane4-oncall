-- name: trips_by_id
-- description: 특정 trip 의 상세 정보 1건
-- params: trip_id (string, required)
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
  created_at,
  completed_at,
  canceled_at,
  cancel_reason
FROM trips
WHERE id = :trip_id
LIMIT 1;
