-- name: fare-3-way-validate
-- description: 단일 ALLOC_ID 의 ALLOCATION / FARE_HISTORY / PAY_TRX 3-way 금액 정합성 비교
-- params: alloc_id (string, required)
-- pii_columns: (none)

SELECT
    a.ALLOC_ID, a.STATUS, a.ALLOC_DT,
    -- 배차 자체 금액
    a.DRIVING_AMT  AS alloc_driving,
    a.PAY_AMT      AS alloc_pay,
    -- 요금 내역
    fh.TOTAL_AMOUNT          AS fh_total,
    fh.PAYMENT_AMOUNT        AS fh_payment,
    fh.DISCOUNT_TOTAL_AMOUNT AS fh_discount,
    -- 결제 트랜잭션
    pt.PAY_TRX_ID,
    pt.TOT_AMT      AS pt_total,
    pt.REAL_PAY_AMT AS pt_paid,
    pt.PAY_DT
FROM ALLOCATION a
         LEFT JOIN FARE_HISTORY fh ON a.ALLOC_ID = fh.ALLOCATION_ID
         LEFT JOIN PAY_TRX pt ON a.ALLOC_ID = pt.ALLOC_ID AND pt.STATUS = '정상'
WHERE a.ALLOC_ID = :alloc_id
LIMIT 1;
