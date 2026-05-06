"""레인포 온콜 어시스턴트 — Claude Code 헤드리스 실행 래퍼.

watcher.py 가 DM 텍스트와 request_id 를 넘기면 `claude -p` 로 한 번 실행하고
JSON 출력에서 최종 응답(`result`) 을 추출하여 반환한다.

도구 정책 (Jiny 결정):
- 화이트리스트 미지정 → 노트북에 설치된 모든 도구·MCP·스킬 사용 가능
  (lane4-mysql / lane4-redis / lane4-es / lane4-firebase / context7 / serena 등).
- `--dangerously-skip-permissions` 로 헤드리스 자동 승인 (대화형 프롬프트 없음).
- 안전 가드는 prompt 레벨(CLAUDE.md Runtime Rules) 에 위임:
  * git 일체 금지 (commit/push/checkout/status 등)
  * DB 는 SELECT 만 (INSERT/UPDATE/DELETE/DROP 금지). 가능하면 db_runner 카탈로그 우선
  * Vercel 배포·Firebase/Redis 쓰기·SSH·prod URL POST 등 외부 시스템 쓰기 금지
  * 코드 수정은 repos/ 하위만, 커밋은 사람이
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROMPT_TEMPLATE = ROOT / "prompts" / "runner_prompt.txt"
CLAUDE_LOG_DIR = ROOT / "logs" / "claude"

MAX_TURNS = "20"
DEFAULT_TIMEOUT_SECONDS = 600


@dataclass
class RunResult:
    ok: bool
    result_text: str           # 성공 시 Claude 최종 응답, 실패 시 에러 메시지
    request_id: str
    duration_seconds: float
    exit_code: int
    log_path: Path


def _build_prompt(user_message: str) -> str:
    template = PROMPT_TEMPLATE.read_text(encoding="utf-8")
    # str.format 은 중괄호 충돌 위험 → 단순 치환만 사용
    return template.replace("{user_message}", user_message)


def _resolve_claude_bin() -> str:
    bin_path = shutil.which("claude")
    if not bin_path:
        raise FileNotFoundError(
            "claude CLI 를 찾을 수 없음. `which claude` 로 설치 확인 필요."
        )
    return bin_path


def _extract_result(stdout: str) -> str | None:
    """`--output-format json` 출력에서 최종 result 추출.

    Claude Code 헤드리스는 마지막에 `{"type": "result", ...}` JSON 한 객체를 출력.
    혹시 stream-json 형태로 줄 단위 JSON 이 섞여도 마지막 result 객체를 잡는다.
    """
    stripped = stdout.strip()
    if not stripped:
        return None

    # 1차: 전체가 단일 JSON 인지
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict) and obj.get("type") == "result":
            return obj.get("result") or obj.get("error") or json.dumps(obj, ensure_ascii=False)
        if isinstance(obj, dict) and "result" in obj:
            return str(obj["result"])
    except json.JSONDecodeError:
        pass

    # 2차: 줄 단위로 파싱하여 마지막 result 객체
    last_result: str | None = None
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "result":
            last_result = obj.get("result") or last_result
    return last_result


def run(
    user_message: str,
    request_id: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> RunResult:
    CLAUDE_LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = CLAUDE_LOG_DIR / f"{request_id}.log"

    prompt = _build_prompt(user_message)
    started = time.monotonic()

    try:
        claude_bin = _resolve_claude_bin()
    except FileNotFoundError as exc:
        log_path.write_text(f"[runner] {exc}\n", encoding="utf-8")
        return RunResult(
            ok=False,
            result_text=str(exc),
            request_id=request_id,
            duration_seconds=0.0,
            exit_code=-1,
            log_path=log_path,
        )

    cmd = [
        claude_bin,
        "-p", prompt,
        "--dangerously-skip-permissions",
        "--output-format", "json",
        "--max-turns", MAX_TURNS,
    ]

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        log_path.write_text(
            f"[runner] TIMEOUT after {elapsed:.1f}s\n"
            f"stdout(partial):\n{exc.stdout or ''}\n"
            f"stderr(partial):\n{exc.stderr or ''}\n",
            encoding="utf-8",
        )
        return RunResult(
            ok=False,
            result_text=f"timeout after {timeout_seconds}s",
            request_id=request_id,
            duration_seconds=elapsed,
            exit_code=-2,
            log_path=log_path,
        )

    elapsed = time.monotonic() - started

    transcript = (
        f"[runner] request_id={request_id}\n"
        f"[runner] elapsed={elapsed:.2f}s exit={proc.returncode}\n"
        f"[runner] cmd={cmd[:1] + ['<prompt>'] + cmd[2:]}\n"
        f"\n--- STDOUT ---\n{proc.stdout}\n"
        f"\n--- STDERR ---\n{proc.stderr}\n"
    )
    log_path.write_text(transcript, encoding="utf-8")

    if proc.returncode != 0:
        return RunResult(
            ok=False,
            result_text=f"claude exit={proc.returncode}: {proc.stderr.strip()[:500]}",
            request_id=request_id,
            duration_seconds=elapsed,
            exit_code=proc.returncode,
            log_path=log_path,
        )

    extracted = _extract_result(proc.stdout)
    if not extracted:
        return RunResult(
            ok=False,
            result_text="claude 응답에서 result 를 찾지 못함. log 확인 필요.",
            request_id=request_id,
            duration_seconds=elapsed,
            exit_code=proc.returncode,
            log_path=log_path,
        )

    return RunResult(
        ok=True,
        result_text=extracted.strip(),
        request_id=request_id,
        duration_seconds=elapsed,
        exit_code=proc.returncode,
        log_path=log_path,
    )


if __name__ == "__main__":
    # 수동 검증용 CLI:  python3 runner.py "메시지"
    import sys
    msg = sys.argv[1] if len(sys.argv) > 1 else "repos/dispatch-api/README.md 요약해줘"
    rid = time.strftime("%Y%m%d-%H%M%S") + "-manual"
    res = run(msg, rid)
    print(f"ok={res.ok} elapsed={res.duration_seconds:.1f}s log={res.log_path}")
    print("--- result ---")
    print(res.result_text)
