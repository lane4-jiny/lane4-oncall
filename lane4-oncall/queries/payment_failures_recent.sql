-- name: payment_failures_recent
-- description: 최근 N분 동안 결제 실패 이력
-- params: minutes (int, default 60)
-- pii_columns: passenger_phone

SELECT
  p.id            AS payment_id,
  p.trip_id,
  p.status        AS payment_status,
  p.amount,
  p.error_code,
  p.error_message,
  p.created_at,
  t.passenger_id,
  t.passenger_phone
FROM payments p
JOIN trips t ON t.id = p.trip_id
WHERE p.status = 'failed'
  AND p.created_at >= NOW() - INTERVAL :minutes MINUTE
ORDER BY p.created_at DESC
LIMIT 50;
