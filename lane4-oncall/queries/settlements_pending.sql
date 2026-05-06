-- name: settlements_pending
-- description: 운행 종료 후 N분 이상 정산이 미완료된 trip 목록
-- params: stale_minutes (int, default 60)
-- pii_columns: driver_phone

SELECT
  s.trip_id,
  s.status        AS settlement_status,
  s.amount,
  s.created_at    AS settlement_created_at,
  s.updated_at    AS settlement_updated_at,
  t.driver_id,
  t.driver_phone,
  t.completed_at  AS trip_completed_at
FROM settlements s
JOIN trips t ON t.id = s.trip_id
WHERE s.status IN ('pending', 'retrying')
  AND t.completed_at IS NOT NULL
  AND t.completed_at <= NOW() - INTERVAL :stale_minutes MINUTE
ORDER BY t.completed_at ASC
LIMIT 50;
