-- name: drivers_active
-- description: 현재 운행 가능 상태(active) 인 기사 수와 상태별 분포
-- params: (none)
-- pii_columns: (none)

SELECT
  status,
  COUNT(*) AS driver_count
FROM drivers
WHERE status IN ('active', 'on_trip', 'idle', 'break')
GROUP BY status
ORDER BY driver_count DESC
LIMIT 10;
