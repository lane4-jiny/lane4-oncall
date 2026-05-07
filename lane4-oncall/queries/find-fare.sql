-- name: find-fare
-- description: 법인 + 서비스타입 FARE 마스터 (차종별 단가)
-- params: company_code (string, required), service_type (string, required)
-- pii_columns: (none)

SELECT
    f.ID, f.COMPANY_CODE, f.SERVICE_TYPE, f.CAR_TYPE,
    f.SERVICE_FARE, f.CAR_FARE, f.ADDITIONAL_DISTANCE_FARE,
    cm.BRAND, cm.MODEL_NM,
    co.COMP_NM
FROM FARE f
         LEFT JOIN CAR_MODEL cm ON f.CAR_MODEL_ID = cm.CAR_MODEL_ID
         LEFT JOIN COMP co ON f.COMPANY_CODE = co.COMP_CD
WHERE f.COMPANY_CODE = :company_code
  AND f.SERVICE_TYPE = :service_type   -- AIR/ONEWAY/TWOWAY/RENT/GOLF 등
ORDER BY cm.BRAND, cm.MODEL_NM
LIMIT 500;
