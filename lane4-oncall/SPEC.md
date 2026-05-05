# 레인포 온콜 어시스턴트 PoC — SPEC

> 이 문서는 CLI Claude Code가 읽고 구현을 시작할 수 있도록 작성된 명세서다.
> 프로젝트 루트(`~/lane4-oncall/`)에 두고, 같은 폴더에서 `claude`를 실행하면
> Claude Code가 이 SPEC과 `CLAUDE.md`를 함께 읽고 Phase 1부터 구현을 시작한다.

---

## 0. TL;DR

Jiny가 휴대폰 Slack DM으로 이슈를 보내면, 노트북에서 도는 watcher가
이를 감지해 Claude Code를 헤드리스로 실행. Claude는 prod DB(read-only)에서
미리 정의된 진단 쿼리만 실행하고, 로컬 코드베이스를 직접 수정한 뒤,
**커밋 없이** diff 요약만 Slack DM으로 회신한다. Jiny는 노트북으로 돌아와
직접 검토·커밋·테스트·배포한다.

---

## 1. 목적과 범위

### 목적
- 외근/이동 중 발생한 데이터·코드 이슈에 대해, 휴대폰만으로 1차 진단과
  코드 수정안 작성까지 끌어내는 도구.
- "원격에서 노트북 Claude Code에 일을 시킬 수 있게" 하는 것이 본질이며,
  자동 모니터링 시스템이 아니다.

### 범위 — 한다
- Jiny의 Slack DM 수신
- prod DB에서 사전 정의된 진단 쿼리 실행 (read-only)
- 로컬 코드베이스 분석 및 파일 수정
- Slack DM으로 diff 요약 회신

### 범위 — 안 한다
- 채널 메시지 자동 모니터링·반응
- prod 시스템 직접 접근(SSH, kubectl, deploy 등)
- git commit, push, PR 생성
- 코드 머지·배포·테스트 실행
- prod DB 쓰기 작업

---

## 2. 운영 원칙

| # | 원칙 | 의미 |
|---|---|---|
| 1 | AI는 prod를 직접 건드리지 않는다 | prod EC2 SSH 키, 배포 권한, DB 쓰기 권한 모두 보유 X |
| 2 | 모든 시작은 Oscar의 명시적 DM 지시 | 자동 trigger 없음. Jiny가 DM 보낼 때만 동작 |
| 3 | 커밋은 사람이 한다 | Claude는 파일만 수정. git 명령은 일체 실행 X |
| 4 | DB 쿼리는 카탈로그 안에서만 | Claude가 직접 SQL 작성 금지. 사전 정의된 쿼리만 |
| 5 | 모든 실행은 감사 로그에 남긴다 | M&A 실사 대응. 추적 가능성 100% |

---

## 3. 아키텍처

```
[Jiny 휴대폰]                        [Jiny 노트북]
                                      
Slack 앱에서                          ┌─ watcher.py (상시 실행) ─┐
Claude 봇에게 DM                       │                          │
"dispatch-api에서 어제부터    ───→    │ 1. Slack DM polling      │
 정산 누락 건이 있어.                  │ 2. Oscar에게 온 DM만 처리 │
 trips 테이블 보고                     │ 3. claude -p 헤드리스 호출│
 원인 찾고 수정안 만들어줘"            │                          │
                                      │      ↓                   │
                                      │  Claude Code             │
                                      │  - CLAUDE.md 읽음        │
                                      │  - 카탈로그 쿼리 실행    │
                                      │  - 코드 분석·수정        │
                                      │  - diff 요약 생성        │
                                      │      ↓                   │
"진단: ...               ←───         │ 4. Slack DM 회신          │
 수정한 파일:                          └──────────────────────────┘
 dispatch-api/src/billing.py                    │
 +12 -3"                              [PROD DB read-only]  [로컬 git repos]
                                       (SELECT만 가능)      (수정만, commit X)

[Oscar 노트북 복귀 후]
$ cd ~/lane4-oncall/repos/dispatch-api
$ git diff
$ # 직접 검토 → 커밋 → 테스트 → 배포
```

---

## 4. 디렉토리 구조

```
~/lane4-oncall/
├── SPEC.md                  # 이 문서
├── CLAUDE.md                # Claude Code 행동 규칙·runbook
├── watcher.py               # Slack DM 감지 데몬
├── runner.py                # Claude Code 헤드리스 실행 래퍼
├── db_runner.py             # 진단 쿼리 카탈로그 실행기
├── queries/                 # 사전 정의 진단 쿼리 (Claude는 이 안에서만 선택)
│   ├── README.md            # 각 쿼리 용도 설명
│   ├── trips_recent.sql
│   ├── trips_by_id.sql
│   ├── settlements_pending.sql
│   ├── drivers_active.sql
│   └── ...
├── .env                     # 토큰, 자격증명 (절대 git X)
├── .env.example             # 키 이름만 (커밋 가능)
├── .gitignore
├── logs/                    # 감사 로그
│   ├── dm/                  # 받은 DM 원문
│   ├── queries/             # 실행한 쿼리와 결과
│   ├── claude/              # Claude 실행 transcript
│   └── diffs/               # 생성한 코드 변경 요약
├── repos/                   # 회사 레포 심볼릭 링크 또는 직접 clone
│   ├── dispatch-api -> /Users/oscar/work/dispatch-api
│   ├── dispatch-web -> /Users/oscar/work/dispatch-web
│   └── ...
└── requirements.txt
```

---

## 5. 환경변수 (`.env`)

```bash
# Slack (User Token 방식)
SLACK_USER_TOKEN=xoxp-...           # https://api.slack.com/apps 에서 발급
SLACK_OSCAR_USER_ID=U0XXXXXXX       # Jiny 본인 user ID (DM 필터링용)

# Prod DB read-only
DB_RO_HOST=...
DB_RO_PORT=3306
DB_RO_USER=claude_readonly
DB_RO_PASSWORD=...
DB_RO_DATABASE=...

# 동작 옵션
QUERY_TIMEOUT_SECONDS=5
QUERY_MAX_ROWS=100
LOG_RETENTION_DAYS=90

# Claude Code는 이미 OAuth 인증되어 있다고 가정 (claude.ai/code 로그인)
# 별도 ANTHROPIC_API_KEY 불필요
```

`.env.example`은 위와 동일하되 값은 빈칸으로 둔다.

---

## 6. 컴포넌트 명세

### 6.1 `watcher.py`

**역할**: Slack에서 Jiny가 봇에게 보낸 DM만 감지해서 `runner.py`에 전달.

**구현**:
- `slack_sdk`의 Socket Mode 또는 Events API polling
- `event.channel`이 IM 타입이고 `event.user == SLACK_OSCAR_USER_ID`인 경우만 처리
- 본인이 보낸 메시지(echo) 무시
- 받은 메시지를 `logs/dm/YYYYMMDD-HHMMSS.json`으로 저장
- `runner.py` 비동기 호출
- 실행 시작 시 Jiny에게 즉시 ack: "받았어요. 작업 시작합니다 (요청ID: 20260506-1432)"

**보안**:
- 다른 사용자 DM은 무시 (멀티테넌트 X)
- 같은 메시지 중복 처리 방지 (`event_id` 기반 dedupe)

### 6.2 `runner.py`

**역할**: Claude Code를 헤드리스로 실행하는 래퍼.

**호출 방식**:
```bash
claude -p "$(cat prompt_template.txt)" \
  --allowedTools "Read,Edit,Grep,Glob,Bash(python3 db_runner.py:*)" \
  --output-format json \
  --max-turns 20 \
  2>&1 | tee logs/claude/$(date +%Y%m%d-%H%M%S).log
```

**핵심 제약**:
- `Bash`는 `python3 db_runner.py ...` 만 허용. `mysql`, `psql`, `curl`, `ssh`, `git` 등 모두 차단.
- `Edit`, `Write` 허용하되 작업 디렉토리는 `repos/` 하위로 제한
- `--max-turns 20`으로 무한 루프 방지

**Prompt template**:
```
[Oscar의 요청]
{user_message}

[작업 지침]
- CLAUDE.md를 먼저 읽고 운영 원칙을 따른다
- DB 조회가 필요하면 queries/ 폴더의 카탈로그에서만 선택
- 카탈로그에 적합한 쿼리가 없으면 "추가 카탈로그 필요" 보고 후 종료
- 코드 수정은 repos/ 하위에서만
- 절대 git 명령 실행 금지
- 종료 시 다음 포맷으로 마무리:

## 진단
(원인 분석 3-5줄)

## 수정한 파일
- repos/{repo}/{path} (+N -M)
  요약: ...

## 추가 조치 필요
- (사람이 해야 할 일)
```

### 6.3 `db_runner.py`

**역할**: 진단 쿼리 카탈로그 실행기. Claude는 이 스크립트만 호출 가능.

**CLI**:
```bash
python3 db_runner.py list                    # 사용 가능한 쿼리 목록
python3 db_runner.py describe <query_name>   # 특정 쿼리 설명
python3 db_runner.py run <query_name> [--param key=value ...]
```

**구현 요구사항**:
- `queries/*.sql`을 로드. 파일 상단 주석에 메타데이터:
  ```sql
  -- name: trips_recent
  -- description: 최근 N분 동안의 trip 레코드
  -- params: minutes (int, default 30)
  -- pii_columns: passenger_phone, passenger_name
  ```
- 실행 시 강제 적용:
  - `LIMIT {QUERY_MAX_ROWS}` 자동 부착 (이미 있으면 더 작은 값으로)
  - `SET SESSION MAX_EXECUTION_TIME = {QUERY_TIMEOUT_SECONDS * 1000}`
  - read-only DB 계정 사용
- PII 마스킹:
  - `pii_columns`에 명시된 컬럼은 출력 시 자동 마스킹
  - 전화번호: `010-****-1234` (앞 3자리, 뒤 4자리만)
  - 이메일: `o***@example.com`
  - 이름: `김**`
- 모든 실행을 `logs/queries/`에 기록 (쿼리명, 파라미터, 행 수, 실행시간)
- 결과는 JSON으로 stdout 출력 (Claude가 파싱)

**금지**:
- 임의 SQL 실행 인터페이스 노출 X
- 카탈로그에 없는 쿼리 실행 X

### 6.4 `CLAUDE.md`

**역할**: Claude Code가 매 실행마다 읽는 행동 규칙.

**핵심 내용**:
```markdown
# 너의 역할
레인포컴퍼니 Jiny의 원격 코드 어시스턴트. Jiny가 Slack DM으로 보낸
이슈에 대해 진단하고 코드 수정안을 만든다.

# 운영 원칙 (위반 시 즉시 중단)
1. prod 시스템 직접 접근 금지 (SSH, kubectl, curl prod URL 등)
2. git 명령 일체 금지 (commit, push, branch, checkout 모두)
3. DB 쿼리는 queries/ 카탈로그에서만. 직접 SQL 작성 X
4. 코드 수정은 repos/ 하위에서만
5. 결과는 항상 정해진 포맷으로 회신

# 워크플로우
1. Jiny 메시지 파싱 → 어떤 레포·어떤 영역인지 식별
2. DB 조회 필요 여부 판단
   - 필요하면: `python3 db_runner.py list`로 카탈로그 확인
   - 적합한 쿼리 있으면 실행, 없으면 보고 후 종료
3. 코드베이스 분석 (Read, Grep, Glob)
4. 수정안 작성 (Edit)
5. 정해진 포맷으로 결과 출력

# 모르면 멈춘다
- 3턴 안에 원인 못 찾으면 추측 금지. "추가 정보 필요" 보고 후 종료
- 카탈로그에 적합 쿼리 없으면 만들지 말고 종료
- 영향 범위 큰 수정(>3 파일)은 일단 1차 분석만 하고 컨펌 요청

# 절대 하지 말 것
- DB에 INSERT/UPDATE/DELETE 시도
- prod 시스템에 어떤 형태로든 접근
- git 관련 명령 실행
- queries/에 새 SQL 파일 생성 (Oscar만 추가 가능)
- 환경변수에 있는 자격증명을 출력하거나 다른 곳에 사용
```

---

## 7. Slack User Token 발급 가이드

1. https://api.slack.com/apps → Create New App → From scratch
2. App 이름: "Lane4 Oncall Helper", 워크스페이스 선택
3. **OAuth & Permissions** → User Token Scopes에 추가:
   - `im:history` (DM 읽기)
   - `im:read` (DM 채널 목록)
   - `im:write` (DM 보내기)
   - `chat:write` (메시지 발송)
4. **Install to Workspace** → 자기 자신 인증
5. 발급된 `User OAuth Token` (xoxp-...)을 `.env`의 `SLACK_USER_TOKEN`에 저장
6. **Socket Mode** 활성화 → App-Level Token 발급 (`xapp-...`)

> ⚠️ User Token은 Jiny 개인 계정 권한으로 동작한다. 이 토큰이 유출되면
> Jiny의 Slack 모든 DM 접근 가능. 1Password 등에 보관하고 절대 공유 금지.

---

## 8. Prod DB read-only 계정 설정

DBA에게 다음 권한으로 계정 생성 요청:

```sql
CREATE USER 'claude_readonly'@'<jiny_notebook_ip>' IDENTIFIED BY '<strong_password>';

-- 필요한 테이블에만 SELECT 권한
GRANT SELECT ON dispatch.trips TO 'claude_readonly'@'<oscar_notebook_ip>';
GRANT SELECT ON dispatch.settlements TO 'claude_readonly'@'<oscar_notebook_ip>';
GRANT SELECT ON dispatch.drivers TO 'claude_readonly'@'<oscar_notebook_ip>';
-- ... 필요한 테이블만 추가

-- 명시적으로 차단 (방어적 설정)
REVOKE INSERT, UPDATE, DELETE, DROP, CREATE, ALTER ON *.* FROM 'claude_readonly'@'<oscar_notebook_ip>';

-- 리소스 제한
ALTER USER 'claude_readonly'@'<oscar_notebook_ip>'
  WITH MAX_QUERIES_PER_HOUR 200
       MAX_USER_CONNECTIONS 2;
```

**검증**:
```sql
SHOW GRANTS FOR 'claude_readonly'@'<ip>';
-- SELECT만 보여야 함. 다른 권한 보이면 즉시 REVOKE.
```

> ⚠️ 사용자 정보·결제정보 테이블은 가급적 `pii_columns` 메타데이터를
> 통해 마스킹되도록 쿼리 카탈로그를 작성. 가능하면 권한 자체를 안 주는
> 게 더 안전.

---

## 9. 진단 쿼리 카탈로그 작성 가이드

`queries/*.sql` 파일 형식:

```sql
-- name: trips_by_id
-- description: 특정 trip ID 하나의 상세 정보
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
  completed_at
FROM trips
WHERE id = :trip_id
LIMIT 1;
```

**작성 원칙**:
- 항상 `WHERE` 조건 포함 (풀스캔 금지)
- `LIMIT` 명시 (`db_runner.py`가 강제하지만 명시도 권장)
- PII 컬럼은 메타데이터에 빠짐없이 표시
- 파라미터는 prepared statement(`:param_name`)로

**초기 카탈로그 후보** (Phase 3에서 작성):
- `trips_recent` — 최근 N분 trip
- `trips_by_id` — trip 상세
- `trips_failed_recent` — 최근 실패 trip
- `settlements_pending` — 미정산 건
- `drivers_active` — 현재 active 드라이버 수
- `payment_failures_recent` — 최근 결제 실패

---

## 10. 단계별 구현 순서

### Phase 1 — Slack DM echo (1시간)
- `.env` 설정, Slack 앱 생성·토큰 발급
- `watcher.py`로 DM 받아서 동일 내용 echo
- 다른 사용자 DM 무시 검증
- **완료 기준**: 휴대폰에서 봇에게 "ping" → 봇이 "받았어요: ping" 응답

### Phase 2 — Claude Code 헤드리스 연결 (1시간)
- `runner.py`로 Claude Code 실행
- `CLAUDE.md` 작성 (위 6.4 내용)
- 간단한 메시지("repos/dispatch-api/README.md 요약해줘") 처리 검증
- **완료 기준**: 휴대폰 DM → Claude가 README 요약을 DM으로 회신

### Phase 3 — 쿼리 카탈로그 (2시간)
- `db_runner.py` 구현 (list / describe / run)
- 초기 쿼리 5~6개 작성
- PII 마스킹 검증
- LIMIT, TIMEOUT 강제 검증
- 감사 로그 기록 검증
- **완료 기준**: `python3 db_runner.py run trips_by_id --param trip_id=xxx` 동작, 마스킹된 결과 출력

### Phase 4 — 코드 수정 + diff 회신 (1시간)
- `runner.py` 결과 파싱
- 정해진 포맷으로 Slack DM 회신
- 변경 파일 목록 + 라인 수 + 요약
- **완료 기준**: 휴대폰 DM "dispatch-api에서 X 함수 로깅 추가해줘" → 노트북에 파일 변경됨 + DM에 변경 요약 도착

### Phase 5 — 통합 시나리오 검증 (1시간)
- 실제 시나리오 1개 end-to-end:
  > "어제부터 정산 누락 건이 있어. settlements 테이블 보고 원인 찾아서 dispatch-api 코드 수정안 만들어줘"
- 보안 가드레일 동작 확인
  - prod URL `curl` 시도 → 차단 확인
  - 임의 SQL 시도 → 차단 확인
  - `git commit` 시도 → 차단 확인

---

## 11. 보안 체크리스트 (Phase 5 완료 시 모두 통과)

- [ ] `.env`가 `.gitignore`에 포함되어 있다
- [ ] `repos/` 하위 레포의 `.git/` 디렉토리는 Claude가 접근 불가하다
- [ ] DB 계정 권한이 SELECT만임을 `SHOW GRANTS`로 확인
- [ ] DB 계정에 INSERT 시도 → 거부됨 확인
- [ ] Claude의 `--allowedTools`에 `Bash`는 `python3 db_runner.py`로만 제한
- [ ] `mysql`, `psql`, `curl`, `ssh`, `git` 명령 시도 → 차단 확인
- [ ] PII 컬럼이 마스킹되어 출력되는지 확인
- [ ] 모든 쿼리에 `LIMIT` 강제 적용 확인
- [ ] 5초 타임아웃 동작 확인
- [ ] 감사 로그가 `logs/queries/`, `logs/claude/`, `logs/dm/`에 빠짐없이 기록
- [ ] Oscar 외 다른 Slack 사용자가 봇에게 DM → 무시되는지 확인
- [ ] 노트북 sleep → 깨어나면 watcher 자동 재시작 (launchd 또는 수동 재시작)

---

## 12. M&A 실사 대응 메모

쏘카 실사팀이 이 시스템에 대해 질문할 가능성에 대비:

**Q. AI가 prod 시스템에 접근하는가?**
A. 아니다. Claude는 prod DB의 read-only 계정으로 사전 정의된 진단 쿼리만
실행한다. SSH, 배포 권한, DB 쓰기 권한은 보유하지 않는다.

**Q. AI가 코드를 변경할 수 있는가?**
A. 로컬 코드베이스의 파일 수정은 가능하나, git commit·push·PR 생성은
일체 차단되어 있다. 모든 수정안은 사람이 직접 검토·커밋·테스트·배포한다.

**Q. AI 동작에 대한 감사가 가능한가?**
A. 가능하다. 받은 DM, 실행한 쿼리, Claude 실행 transcript, 생성한 diff
모두 `logs/` 하위에 타임스탬프 단위로 기록된다.

**Q. 고객 개인정보가 AI에 노출되는가?**
A. 진단 쿼리 카탈로그에서 PII 컬럼은 자동 마스킹된 후 Claude에 전달된다.
원본 PII는 Claude API로 전송되지 않는다.

**Q. AI가 오작동해도 시스템에 영향이 없는가?**
A. 없다. (1) 자동 trigger 없이 사람의 명시적 지시로만 동작, (2) prod
직접 접근 권한 없음, (3) 코드 변경은 사람의 검토를 거쳐야만 prod에 반영.

---

## 13. 향후 확장 (PoC 검증 후)

- 상시 가동 머신으로 이전 (Mac mini, EC2 t4g.nano, Oracle Always Free 등)
- 회사 Slack 워크스페이스 admin 승인 받아 Bot Token 방식으로 전환
  (User Token 의존 제거)
- 진단 쿼리 카탈로그 확장
- 자주 쓰는 patch 패턴을 별도 skill로 정리

상시 머신 이전 시 추가 보안 검토 필요:
- prod DB 접근 IP가 변경됨 → DBA에 IP 갱신 요청
- 머신 보안 (디스크 암호화, 자동 업데이트, 모니터링)
- 자격증명 보관 방식 재검토 (KMS, Secrets Manager 등)

---

## 14. 미결정 사항 (구현 중 결정)

CLI Claude가 구현 중에 부딪힐 결정 포인트. 합리적인 디폴트는 명시했으나
Jiny와 상의 후 변경 가능:

- [Default] Slack 연결 방식: **Socket Mode** (방화벽 친화적, 외부 노출 X)
- [Default] watcher 데몬 관리: **launchd** (macOS) — `~/Library/LaunchAgents/`
- [Default] DB 클라이언트 라이브러리: `mysql-connector-python`
- [Default] 로그 보관: 90일 후 자동 삭제 (`LOG_RETENTION_DAYS`)
- [Default] Claude 실행 동시성: 1 (한 번에 하나의 요청만 처리, 큐잉)
- [Default] Phase 1~5 모두 1차 구현 후 통합 테스트, 단계별 중간 머지 X
  (어차피 git 안 쓰니 통합 PoC로 진행)

---

## 끝.

CLI Claude Code에게:
이 SPEC을 읽었으면 Phase 1부터 차례로 구현을 시작한다. 각 Phase 완료
시점에 Jiny에게 검증 요청을 하고, 통과 후 다음 Phase로 넘어간다.
운영 원칙(섹션 2)과 보안 체크리스트(섹션 11)는 구현 내내 위반하지 않는다.
