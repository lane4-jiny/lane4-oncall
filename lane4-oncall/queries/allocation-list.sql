-- name: allocation-list
-- description: 법인 + 기간으로 배차 내역 풀세트 (호출/결제/상태/요금) — 엑셀 export 용
-- params: company_code (string, required), date_from (string, required), date_to (string, required)
-- pii_columns: 호출고객명, 호출고객연락처, 탑승고객명, 탑승고객연락처, 기사명

SELECT a.CALL_ID AS '호출번호', a.ALLOC_ID AS '배차번호', IF(a.ALLOC_TYPE = '구독', '인증', '일반') as '고객구분', comp.COMP_NM AS '법인명', CASE
                                                                                                                            WHEN cr.SERVICE_TYPE = 'ONEWAY'
                                                                                                                                THEN '편도'
                                                                                                                            WHEN cr.SERVICE_TYPE = 'TWOWAY'
                                                                                                                                THEN '왕복'
                                                                                                                            WHEN cr.SERVICE_TYPE = 'RENT'
                                                                                                                                THEN '시간'
                                                                                                                            WHEN cr.SERVICE_TYPE = 'GOLF'
                                                                                                                                THEN '골프'
                                                                                                                            WHEN cr.SERVICE_TYPE = 'AIR'
                                                                                                                                THEN '공항'
                                                                                                                            WHEN cr.SERVICE_TYPE = 'SECTION'
                                                                                                                                THEN '구간'
                                                                                                                            ELSE cr.SERVICE_TYPE
    END AS '호출유형', IF(cr.CHARTER_TIME > 0, CONCAT(cr.CHARTER_TIME, '시간'), '') AS '대절시간', cr.ROUND_TRIP AS '왕복여부', cr.WAIT_TIME AS '왕복대기시간', CASE
                                                                                                                                                WHEN cr.PASSENGER_TYPE = 'SELF'
                                                                                                                                                    THEN '내가타기'
                                                                                                                                                WHEN cr.PASSENGER_TYPE = 'OTHER'
                                                                                                                                                    THEN '불러주기'
                                                                                                                                                WHEN cr.PASSENGER_NM IS NULL
                                                                                                                                                    THEN '내가타기'
                                                                                                                                                ELSE '불러주기' END AS '유형', DATE_FORMAT(a.REG_DT, '%Y-%m-%d') AS '호출일시', a.ALLOC_DT AS '탑승일', a.ALLOC_TIME AS '탑승시간', a.BOARDING_ADDR_SHORT AS '출발지', a.BOARDING_ADDR_LONG AS '출발지주소', a.ALIGHT_ADDR_SHORT AS '도착지', a.ALIGHT_ADDR_LONG AS '도착지주소', COALESCE(cl_caller.NAME, e.name, su.USER_NM) AS '호출고객명', COALESCE(
        cl_caller.MOBILE, e.mobile,
        su.USER_MOBILE) AS '호출고객연락처', COALESCE(cl_passenger.NAME, cr.PASSENGER_NM, su.USER_NM) AS '탑승고객명', COALESCE(
        cl_passenger.MOBILE, cr.PASSENGER_TEL,
        su.USER_MOBILE) AS '탑승고객연락처', cr.PASSENGER_NUMBER AS '고객번호', cr.NUMBER_PASSENGERS AS '탑승인원', ROUND(cr.EXP_DISTANCE / 1000, 2) AS '운행거리(km)', d.COMP_CD AS '기사소속', d.DRV_NM AS '기사명', c.CAR_NO AS '차량번호', cm.MODEL_NM AS '차량모델', CASE a.STATUS
                                                                                                                                                                                                                                            WHEN '정상'
                                                                                                                                                                                                                                                THEN '탑승전'
                                                                                                                                                                                                                                            WHEN '10'
                                                                                                                                                                                                                                                THEN '출발지이동'
                                                                                                                                                                                                                                            WHEN '20'
                                                                                                                                                                                                                                                THEN '출발지도착'
                                                                                                                                                                                                                                            WHEN '30'
                                                                                                                                                                                                                                                THEN '고객탑승'
                                                                                                                                                                                                                                            WHEN '40'
                                                                                                                                                                                                                                                THEN '결제요청'
                                                                                                                                                                                                                                            WHEN '40S'
                                                                                                                                                                                                                                                THEN '결제성공'
                                                                                                                                                                                                                                            WHEN '40F'
                                                                                                                                                                                                                                                THEN '결제실패'
                                                                                                                                                                                                                                            WHEN '50'
                                                                                                                                                                                                                                                THEN '운행완료'
                                                                                                                                                                                                                                            WHEN '50N'
                                                                                                                                                                                                                                                THEN '고객미탑승'
                                                                                                                                                                                                                                            WHEN '50F'
                                                                                                                                                                                                                                                THEN '배차실패'
                                                                                                                                                                                                                                            WHEN '55'
                                                                                                                                                                                                                                                THEN '운행취소'
                                                                                                                                                                                                                                            ELSE a.STATUS
    END AS '배차상태', a.DRIVING_AMT AS '운행요금', cr.SERVICE_AMT AS '부가서비스', a.PAY_AMT AS '실결제금액', pt.TNO AS 'PG고유번호', memo.MEMO AS '메모', IFNULL(
        (SELECT ash.REG_DT
         FROM ALLOC_STATUS_HIST ash
         WHERE ash.ALLOC_ID = a.ALLOC_ID
           AND ash.STATUS = '20'
            LIMIT 1),
               ''
       ) AS '출발지도착시간', IFNULL(
        (SELECT ash.REG_DT
         FROM ALLOC_STATUS_HIST ash
         WHERE ash.ALLOC_ID = a.ALLOC_ID
           AND ash.STATUS = '30'
            LIMIT 1),
               ''
       ) AS '고객탑승시간', IFNULL(
        (SELECT ash.REG_DT
         FROM ALLOC_STATUS_HIST ash
         WHERE ash.ALLOC_ID = a.ALLOC_ID
           AND ash.STATUS = '50'
            LIMIT 1),
               ''
       ) AS '운행완료일시', a.START_DIST AS '시작계기판', a.END_DIST AS '도착계기판'
FROM ALLOCATION a
         LEFT JOIN CALL_REQ cr ON a.CALL_ID = cr.CALL_ID
         LEFT JOIN SVC_USER su ON cr.USER_ID = su.USER_ID
         LEFT JOIN DRIVER d ON a.DRV_ID = d.DRV_ID
         LEFT JOIN CAR c ON a.CAR_ID = c.CAR_ID
         LEFT JOIN CAR_MODEL cm ON c.CAR_MODEL_ID = cm.CAR_MODEL_ID
         LEFT JOIN COMP comp ON cr.COMP_CD = comp.COMP_CD
         LEFT JOIN CALL_MEMO memo ON cr.CALL_MEMO_ID = memo.CALL_MEMO_ID
         LEFT JOIN EMPLOYEE e ON cr.EMPLOYEE_ID = e.id
         LEFT JOIN ALLOCATION_NOTIFICATION n ON a.ALLOC_ID = n.ALLOCATION_ID
         LEFT JOIN CLIENT cl_caller
                   ON cl_caller.ID = n.CLIENT_ID AND cl_caller.TYPE = 'CALLER'
         LEFT JOIN CLIENT cl_passenger
                   ON cl_passenger.ID = n.CLIENT_ID AND cl_passenger.TYPE = 'PASSENGER'
         LEFT JOIN FARE_HISTORY fh ON a.ALLOC_ID = fh.ALLOCATION_ID
         LEFT JOIN PAY_TRX pt ON a.ALLOC_ID = pt.ALLOC_ID
WHERE 1 = 1
  AND cr.STATUS = '정상'
  AND cr.COMP_CD = :company_code
  AND a.ALLOC_DT BETWEEN :date_from AND :date_to
  AND cr.SERVICE_TYPE NOT IN ('ETC')
GROUP BY a.ALLOC_ID, a.ALLOC_DT, a.ALLOC_TIME
ORDER BY a.ALLOC_DT, a.ALLOC_TIME LIMIT 5000;
