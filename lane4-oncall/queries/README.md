# 진단 쿼리 카탈로그

`db_runner.py` 가 이 디렉토리의 `*.sql` 파일만 실행 가능하다. Claude 는
임의 SQL 작성이 금지되며, 여기 등록된 쿼리만 호출할 수 있다.

## 메타데이터 포맷

각 `.sql` 파일은 상단에 다음 형식의 주석 블록으로 시작한다:

```sql
-- name: trips_by_id
-- description: 특정 trip 의 상세 정보 1건
-- params: trip_id (string, required)
-- pii_columns: passenger_phone, passenger_name, driver_phone

SELECT ...
WHERE id = :trip_id
LIMIT 1;
```

| 키 | 필수 | 설명 |
|---|---|---|
| `name` | ✓ | 카탈로그 식별자. 파일명(.sql 제외) 과 동일해야 함. ascii_lowercase + `_`. |
| `description` | ✓ | 한 줄 요약. `db_runner.py list` 출력에 노출. |
| `params` | ✓ | 파라미터 목록. `name (type, default V|required)`, 콤마로 구분. 없으면 `(none)`. |
| `pii_columns` | ✓ | PII 가 포함된 컬럼명. 콤마로 구분. 없으면 `(none)`. |

### params 문법
- `trip_id (string, required)` — 필수 문자열
- `minutes (int, default 30)` — 기본값 30 의 정수
- `since (string, default '2026-01-01 00:00:00')` — 날짜 문자열
- 지원 타입: `string`, `int`. 그 외 타입이 필요하면 카탈로그 추가 시 db_runner 도 확장.

### pii_columns 문법
- 컬럼명 접미사로 마스킹 타입 자동 dispatch:
  - `*_phone` → `010-****-1234` (앞 3, 뒤 4 노출)
  - `*_email` → `j***@example.com` (첫 1자 + `***@도메인`)
  - `*_name` → `김**`, `J***` (첫 1자 + 나머지 마스킹)
  - 그 외 → 첫 1자 + `***`
- 없으면 `(none)` 명시.

## 작성 규칙

1. **WHERE 조건 필수.** 풀스캔 금지. (db_runner 는 검사하지 않으나 코드리뷰에서 차단)
2. **LIMIT 명시.** db_runner 가 자동 부착하지만 의도 명확화를 위해 SQL 에도 적기.
3. **prepared statement 만 사용.** 본문에서 `:param_name` placeholder 로 작성. 문자열 치환·동적 SQL 생성 금지.
4. **PII 컬럼 빠짐없이 표기.** 메타에서 빠지면 마스킹 안 되므로 평문 노출됨.
5. **Jiny 만 추가/수정 가능.** Claude 는 이 디렉토리에 새 파일을 만들거나 기존 파일을 수정해서는 안 된다.

## 강제 적용

`db_runner.py run` 시 자동 적용:
- `LIMIT min(쿼리내명시, QUERY_MAX_ROWS)` 부착
- `SET SESSION MAX_EXECUTION_TIME = QUERY_TIMEOUT_SECONDS * 1000` 선실행
- read-only DB 계정으로 접속
- `pii_columns` 마스킹 후 결과 반환
- 감사 로그 (행 데이터 미포함) 를 `logs/queries/` 에 기록
