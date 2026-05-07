"""레인포 온콜 어시스턴트 — 진단 쿼리 카탈로그 실행기.

queries/*.sql 의 사전 정의 쿼리만 실행 가능. Claude 는 임의 SQL 작성·실행 불가.

CLI:
    python3 db_runner.py list
    python3 db_runner.py describe <name>
    python3 db_runner.py run <name> [--param key=value ...]
    python3 db_runner.py run <name> [--param ...] --export xlsx --out logs/exports/<rid>/<file>.xlsx

런타임 강제:
- LIMIT min(쿼리내명시, QUERY_MAX_ROWS) 자동 부착
- SET SESSION MAX_EXECUTION_TIME = QUERY_TIMEOUT_SECONDS * 1000
- read-only DB 계정 사용
- pii_columns 자동 마스킹 (xlsx export 도 마스킹된 행을 기록)
- 감사 로그 logs/queries/{ts}-{name}.json (행 데이터 미포함, export 경로는 기록)
- --out 은 logs/exports/ 하위만 허용 (path traversal 차단)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
QUERIES_DIR = ROOT / "queries"
QUERY_LOG_DIR = ROOT / "logs" / "queries"

DEFAULT_MAX_ROWS = 100
DEFAULT_TIMEOUT_SECONDS = 5

EXPORTS_DIR = ROOT / "logs" / "exports"
SUPPORTED_EXPORT_FORMATS = ("xlsx",)

META_KEYS = ("name", "description", "params", "pii_columns")


# ---------------------------------------------------------------------------
# 메타데이터 파싱
# ---------------------------------------------------------------------------


@dataclass
class ParamSpec:
    name: str
    type: str       # "string" | "int"
    required: bool
    default: Any = None


@dataclass
class QuerySpec:
    name: str
    description: str
    params: list[ParamSpec]
    pii_columns: list[str]
    sql_body: str
    sql_path: Path

    def to_meta_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "params": [asdict(p) for p in self.params],
            "pii_columns": list(self.pii_columns),
        }


_META_LINE_RE = re.compile(r"^\s*--\s*([a-z_]+)\s*:\s*(.*?)\s*$")
_PARAM_RE = re.compile(
    r"""^\s*
        (?P<name>[a-zA-Z_][a-zA-Z0-9_]*)\s*
        \(\s*
            (?P<type>string|int)\s*
            (?:,\s*(?P<rest>.+?)\s*)?
        \)\s*$""",
    re.VERBOSE,
)


def _parse_param_spec(text: str) -> ParamSpec:
    m = _PARAM_RE.match(text)
    if not m:
        raise ValueError(f"params 항목 파싱 실패: {text!r}")
    name = m.group("name")
    ptype = m.group("type")
    rest = m.group("rest") or ""
    rest = rest.strip()

    required = False
    default: Any = None

    if rest == "required":
        required = True
    elif rest.startswith("default"):
        default_text = rest[len("default"):].strip()
        if default_text.startswith("'") and default_text.endswith("'"):
            default_text = default_text[1:-1]
        default = _cast_value(ptype, default_text)
    elif rest:
        raise ValueError(f"params 항목의 modifier 파싱 실패: {text!r}")

    return ParamSpec(name=name, type=ptype, required=required, default=default)


def _split_top_level_commas(text: str) -> list[str]:
    """괄호 깊이를 고려하여 콤마로 분할."""
    out: list[str] = []
    depth = 0
    buf = []
    for ch in text:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def _cast_value(ptype: str, value: str) -> Any:
    if value is None:
        return None
    if ptype == "int":
        return int(value)
    if ptype == "string":
        return str(value)
    raise ValueError(f"미지원 타입: {ptype}")


def _parse_query_file(path: Path) -> QuerySpec:
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body_lines: list[str] = []
    in_body = False

    for line in text.splitlines():
        if not in_body:
            if line.strip() == "":
                continue
            m = _META_LINE_RE.match(line)
            if m:
                meta[m.group(1)] = m.group(2)
                continue
            in_body = True
        body_lines.append(line)

    missing = [k for k in META_KEYS if k not in meta]
    if missing:
        raise ValueError(f"{path.name} 메타 키 누락: {missing}")

    name = meta["name"].strip()
    if name != path.stem:
        raise ValueError(f"{path.name} 의 name({name}) 이 파일명({path.stem}) 과 다름")

    params_text = meta["params"].strip()
    params: list[ParamSpec] = []
    if params_text and params_text.lower() != "(none)":
        for raw in _split_top_level_commas(params_text):
            params.append(_parse_param_spec(raw))

    pii_text = meta["pii_columns"].strip()
    if pii_text.lower() == "(none)":
        pii_columns: list[str] = []
    else:
        pii_columns = [c.strip() for c in pii_text.split(",") if c.strip()]

    sql_body = "\n".join(body_lines).strip()
    if not sql_body:
        raise ValueError(f"{path.name} SQL 본문이 비어 있음")

    return QuerySpec(
        name=name,
        description=meta["description"].strip(),
        params=params,
        pii_columns=pii_columns,
        sql_body=sql_body,
        sql_path=path,
    )


def load_catalog() -> dict[str, QuerySpec]:
    catalog: dict[str, QuerySpec] = {}
    for sql_path in sorted(QUERIES_DIR.glob("*.sql")):
        spec = _parse_query_file(sql_path)
        if spec.name in catalog:
            raise ValueError(f"카탈로그에 동일한 name 중복: {spec.name}")
        catalog[spec.name] = spec
    return catalog


# ---------------------------------------------------------------------------
# SQL 가공: placeholder 변환, LIMIT 강제
# ---------------------------------------------------------------------------


_NAMED_PARAM_RE = re.compile(r":([a-zA-Z_][a-zA-Z0-9_]*)")
_TRAILING_LIMIT_RE = re.compile(
    r"""LIMIT\s+
        (?P<a>\d+)
        (?:\s*,\s*(?P<b>\d+))?
        \s*;?\s*$""",
    re.IGNORECASE | re.VERBOSE,
)


def _to_pyformat_sql(sql: str) -> str:
    """`:name` → `%(name)s` (mysql-connector named-style) 로 변환."""
    return _NAMED_PARAM_RE.sub(r"%(\1)s", sql)


def _enforce_limit(sql: str, max_rows: int) -> str:
    sql_stripped = sql.rstrip().rstrip(";").rstrip()
    m = _TRAILING_LIMIT_RE.search(sql_stripped + ";")
    if m:
        # OFFSET 형태(LIMIT a, b) 면 b 가 row count
        existing = int(m.group("b") or m.group("a"))
        capped = min(existing, max_rows)
        if existing == capped:
            return sql_stripped
        # 기존 LIMIT 절을 새 값으로 교체
        return _TRAILING_LIMIT_RE.sub(f"LIMIT {capped}", sql_stripped + ";").rstrip(";").rstrip()
    return f"{sql_stripped}\nLIMIT {max_rows}"


# ---------------------------------------------------------------------------
# PII 마스킹
# ---------------------------------------------------------------------------


def _mask_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if len(digits) < 7:
        return "****"
    front = digits[:3]
    back = digits[-4:]
    middle = "*" * 4
    return f"{front}-{middle}-{back}"


def _mask_email(value: str) -> str:
    if "@" not in value:
        return value[:1] + "***"
    local, _, domain = value.partition("@")
    if not local:
        return value
    return f"{local[0]}***@{domain}"


def _mask_name(value: str) -> str:
    if not value:
        return value
    first = value[0]
    rest_len = max(2, len(value) - 1)
    return first + "*" * rest_len


def _mask_default(value: str) -> str:
    if not value:
        return value
    return value[0] + "***"


def _mask_value(column: str, value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        # 숫자형 PII (드물 것이지만) 는 문자열로 변환 후 마스킹
        value = str(value)
    if not isinstance(value, str):
        return value
    if value == "":
        return value
    col = column.lower()
    if col.endswith("_phone") or col == "phone":
        return _mask_phone(value)
    if col.endswith("_email") or col == "email":
        return _mask_email(value)
    if col.endswith("_name") or col == "name":
        return _mask_name(value)
    return _mask_default(value)


def mask_rows(rows: list[dict], pii_columns: list[str]) -> list[dict]:
    if not pii_columns:
        return rows
    pii_set = set(pii_columns)
    out: list[dict] = []
    for row in rows:
        masked = {}
        for k, v in row.items():
            masked[k] = _mask_value(k, v) if k in pii_set else v
        out.append(masked)
    return out


# ---------------------------------------------------------------------------
# 파라미터 처리
# ---------------------------------------------------------------------------


def _build_params(spec: QuerySpec, raw: dict[str, str]) -> dict[str, Any]:
    declared = {p.name for p in spec.params}
    extra = set(raw) - declared
    if extra:
        raise ValueError(f"카탈로그 정의에 없는 파라미터: {sorted(extra)}")

    out: dict[str, Any] = {}
    for p in spec.params:
        if p.name in raw:
            out[p.name] = _cast_value(p.type, raw[p.name])
        elif p.required:
            raise ValueError(f"필수 파라미터 누락: {p.name}")
        else:
            out[p.name] = p.default
    return out


# ---------------------------------------------------------------------------
# JSON 직렬화
# ---------------------------------------------------------------------------


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    raise TypeError(f"JSON 직렬화 불가 타입: {type(obj).__name__}")


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default)


# ---------------------------------------------------------------------------
# 감사 로그
# ---------------------------------------------------------------------------


def _write_audit_log(
    *,
    name: str,
    params: dict,
    row_count: int | None,
    duration_ms: int | None,
    ok: bool,
    error: str | None,
    exported: str | None = None,
) -> Path:
    QUERY_LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = QUERY_LOG_DIR / f"{ts}-{name}.json"
    payload = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "query": name,
        "params": params,
        "row_count": row_count,
        "duration_ms": duration_ms,
        "ok": ok,
        "error": error,
        "exported": exported,
    }
    path.write_text(_dump_json(payload), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# DB 실행
# ---------------------------------------------------------------------------


@dataclass
class DbConfig:
    host: str
    port: int
    user: str
    password: str
    database: str
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    max_rows: int = DEFAULT_MAX_ROWS


def _load_db_config() -> DbConfig:
    try:
        from dotenv import load_dotenv  # type: ignore
        load_dotenv(ROOT / ".env")
    except ImportError:
        # python-dotenv 미설치 환경에서도 환경변수가 직접 주입돼 있으면 동작
        pass
    required = ("DB_RO_HOST", "DB_RO_USER", "DB_RO_PASSWORD", "DB_RO_DATABASE")
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"DB 환경변수 누락: {', '.join(missing)} — .env 확인")
    return DbConfig(
        host=os.environ["DB_RO_HOST"],
        port=int(os.environ.get("DB_RO_PORT", "3306")),
        user=os.environ["DB_RO_USER"],
        password=os.environ["DB_RO_PASSWORD"],
        database=os.environ["DB_RO_DATABASE"],
        timeout_seconds=int(os.environ.get("QUERY_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)),
        max_rows=int(os.environ.get("QUERY_MAX_ROWS", DEFAULT_MAX_ROWS)),
    )


def _execute(spec: QuerySpec, params: dict[str, Any], cfg: DbConfig) -> tuple[list[str], list[dict], int]:
    import mysql.connector  # type: ignore

    sql = _enforce_limit(spec.sql_body, cfg.max_rows)
    sql = _to_pyformat_sql(sql)

    cnx = mysql.connector.connect(
        host=cfg.host,
        port=cfg.port,
        user=cfg.user,
        password=cfg.password,
        database=cfg.database,
        connection_timeout=10,
        autocommit=True,
    )
    try:
        cursor = cnx.cursor(dictionary=True)
        try:
            cursor.execute(f"SET SESSION MAX_EXECUTION_TIME = {cfg.timeout_seconds * 1000}")
            started = time.monotonic()
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            duration_ms = int((time.monotonic() - started) * 1000)
            columns = [d[0] for d in (cursor.description or [])]
            return columns, list(rows), duration_ms
        finally:
            cursor.close()
    finally:
        cnx.close()


# ---------------------------------------------------------------------------
# Export — xlsx
# ---------------------------------------------------------------------------


def _resolve_export_path(out: str) -> Path:
    """`--out` 경로를 검증·해석. logs/exports/ 하위만 허용."""
    candidate = Path(out)
    if not candidate.is_absolute():
        candidate = (ROOT / candidate).resolve()
    else:
        candidate = candidate.resolve()
    exports_root = EXPORTS_DIR.resolve()
    try:
        candidate.relative_to(exports_root)
    except ValueError:
        raise ValueError(
            f"--out 경로는 {EXPORTS_DIR.relative_to(ROOT)}/ 하위만 허용: {out}"
        )
    if candidate.is_dir():
        raise ValueError(f"--out 이 디렉토리를 가리킴: {out}")
    return candidate


def _safe_sheet_name(name: str) -> str:
    invalid = set("[]:*?/\\")
    cleaned = "".join("_" if c in invalid else c for c in name).strip()
    if not cleaned:
        cleaned = "result"
    return cleaned[:31]


def _to_excel_cell(value: Any) -> Any:
    """openpyxl 셀 값으로 안전 변환."""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        try:
            return float(value)
        except (ValueError, OverflowError):
            return str(value)
    if isinstance(value, (datetime, date)):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (int, float, str, bool)):
        return value
    return str(value)


def _write_xlsx(path: Path, sheet_name: str, columns: list[str], rows: list[dict]) -> None:
    try:
        from openpyxl import Workbook  # type: ignore
        from openpyxl.styles import Font  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "openpyxl 미설치. `pip install openpyxl` 또는 requirements.txt 재설치 필요."
        ) from exc

    path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws = wb.active
    ws.title = _safe_sheet_name(sheet_name)

    bold = Font(bold=True)
    if columns:
        ws.append(columns)
        for cell in ws[1]:
            cell.font = bold

    for row in rows:
        ws.append([_to_excel_cell(row.get(col)) for col in columns])

    wb.save(path)


# ---------------------------------------------------------------------------
# 명령 핸들러
# ---------------------------------------------------------------------------


def cmd_list(_: argparse.Namespace) -> int:
    catalog = load_catalog()
    payload = [spec.to_meta_dict() for spec in catalog.values()]
    print(_dump_json(payload))
    return 0


def cmd_describe(args: argparse.Namespace) -> int:
    catalog = load_catalog()
    spec = catalog.get(args.name)
    if not spec:
        print(_dump_json({"ok": False, "error": f"카탈로그에 없음: {args.name}"}))
        return 2
    payload = spec.to_meta_dict()
    payload["sql"] = spec.sql_body
    print(_dump_json(payload))
    return 0


def _parse_cli_params(items: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"--param 은 key=value 형태로: {item!r}")
        k, _, v = item.partition("=")
        k = k.strip()
        if not k:
            raise ValueError(f"--param 의 key 가 비어있음: {item!r}")
        out[k] = v
    return out


def cmd_run(args: argparse.Namespace) -> int:
    catalog = load_catalog()
    spec = catalog.get(args.name)
    if not spec:
        msg = f"카탈로그에 없음: {args.name}"
        _write_audit_log(name=args.name, params={}, row_count=None, duration_ms=None, ok=False, error=msg)
        print(_dump_json({"ok": False, "query": args.name, "error": msg}))
        return 2

    export_format: str | None = args.export
    export_out: Path | None = None
    if export_format:
        if export_format not in SUPPORTED_EXPORT_FORMATS:
            msg = f"미지원 export 형식: {export_format} (지원: {', '.join(SUPPORTED_EXPORT_FORMATS)})"
            _write_audit_log(
                name=spec.name, params={}, row_count=None, duration_ms=None, ok=False, error=msg
            )
            print(_dump_json({"ok": False, "query": spec.name, "error": msg}))
            return 2
        if not args.out:
            msg = "--export 사용 시 --out 필수"
            _write_audit_log(
                name=spec.name, params={}, row_count=None, duration_ms=None, ok=False, error=msg
            )
            print(_dump_json({"ok": False, "query": spec.name, "error": msg}))
            return 2
        try:
            export_out = _resolve_export_path(args.out)
        except ValueError as exc:
            _write_audit_log(
                name=spec.name, params={}, row_count=None, duration_ms=None, ok=False, error=str(exc)
            )
            print(_dump_json({"ok": False, "query": spec.name, "error": str(exc)}))
            return 2

    try:
        raw = _parse_cli_params(args.param or [])
        params = _build_params(spec, raw)
    except ValueError as exc:
        _write_audit_log(
            name=spec.name, params={}, row_count=None, duration_ms=None, ok=False, error=str(exc)
        )
        print(_dump_json({"ok": False, "query": spec.name, "error": str(exc)}))
        return 2

    try:
        cfg = _load_db_config()
    except RuntimeError as exc:
        _write_audit_log(
            name=spec.name, params=params, row_count=None, duration_ms=None, ok=False, error=str(exc)
        )
        print(_dump_json({"ok": False, "query": spec.name, "error": str(exc)}))
        return 3

    try:
        columns, rows, duration_ms = _execute(spec, params, cfg)
    except Exception as exc:  # mysql.connector errors 포함
        err = f"{type(exc).__name__}: {exc}"
        _write_audit_log(
            name=spec.name, params=params, row_count=None, duration_ms=None, ok=False, error=err
        )
        print(_dump_json({"ok": False, "query": spec.name, "params": params, "error": err}))
        return 4

    masked_rows = mask_rows(rows, spec.pii_columns)

    exported_path: str | None = None
    if export_format == "xlsx" and export_out is not None:
        try:
            _write_xlsx(export_out, spec.name, columns, masked_rows)
            exported_path = str(export_out)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            _write_audit_log(
                name=spec.name,
                params=params,
                row_count=len(masked_rows),
                duration_ms=duration_ms,
                ok=False,
                error=err,
            )
            print(_dump_json({"ok": False, "query": spec.name, "params": params, "error": err}))
            return 5

    _write_audit_log(
        name=spec.name,
        params=params,
        row_count=len(masked_rows),
        duration_ms=duration_ms,
        ok=True,
        error=None,
        exported=exported_path,
    )

    payload: dict[str, Any] = {
        "ok": True,
        "query": spec.name,
        "params": params,
        "row_count": len(masked_rows),
        "duration_ms": duration_ms,
        "columns": columns,
    }
    if exported_path:
        payload["exported"] = exported_path
    else:
        payload["rows"] = masked_rows
    print(_dump_json(payload))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="db_runner", description="진단 쿼리 카탈로그 실행기")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="카탈로그 메타 JSON")

    pd = sub.add_parser("describe", help="단일 쿼리 메타 + SQL")
    pd.add_argument("name")

    pr = sub.add_parser("run", help="쿼리 실행")
    pr.add_argument("name")
    pr.add_argument("--param", action="append", default=[], help="key=value (반복 가능)")
    pr.add_argument(
        "--export",
        choices=SUPPORTED_EXPORT_FORMATS,
        default=None,
        help="결과를 파일로 저장 (현재 xlsx 지원). 미지정 시 JSON 만 stdout 으로 출력.",
    )
    pr.add_argument(
        "--out",
        default=None,
        help="export 출력 경로. logs/exports/ 하위만 허용. --export 와 함께 필수.",
    )

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "describe":
        return cmd_describe(args)
    if args.cmd == "run":
        return cmd_run(args)
    parser.error(f"알 수 없는 명령: {args.cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
