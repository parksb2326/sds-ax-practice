# pms_core.py - DB 접근, 역할 판정, 권한·상태 검사 (LLM 없이 직접 호출해 검증 가능)
# MCP 서버(mcp_server.py)는 이 모듈의 함수를 부르는 얇은 래퍼입니다.
# 이 단계(T1.3)는 최소 범위: 역할 판정과 R1의 신청 건 상태 조회만 있습니다.
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

BASE = Path(__file__).resolve().parent
DEFAULT_DB = BASE / "firewall_dummy.db"

# 상태별 한국어 의미 (DESIGN 2-1)
STATUS_LABELS = {
    "CREATED": "신청 건 생성",
    "CONFIRMED": "확인됨",
    "COMMITED": "적용 예정",
    "SYNCHRONIZED": "적용 완료",
    "ERROR": "적용 실패",
}


def db_path() -> Path:
    """DB 경로. 평가 하네스가 시드 복사본을 가리킬 수 있게 환경변수로 받습니다."""
    return Path(os.environ.get("PMS_DB_PATH", DEFAULT_DB))


def connect() -> sqlite3.Connection:
    """짧게 쓰고 닫는 연결. 호출하는 쪽이 `with closing(connect()) as conn:`으로 씁니다."""
    conn = sqlite3.connect(db_path(), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# ---------------------------------------------------------------- 역할 판정

@dataclass(frozen=True)
class Caller:
    """세션 시작 시 코드가 판정한 호출자. LLM이나 도구 인자로 정하지 않습니다."""
    account_id: str
    role: str  # "R1" | "R2" | "R3"


def resolve_role(account_id: str) -> Caller:
    """계정 ID를 관리자 계정 테이블에서 찾아 역할을 정합니다 (DESIGN 1장).
    테이블에 없으면 R1, 있으면 R2, 권한이 system이면 R3."""
    account_id = (account_id or "").strip()
    if not account_id:
        raise ValueError("계정 ID가 비어 있습니다.")
    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT permission FROM admin_accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
    if row is None:
        return Caller(account_id, "R1")
    return Caller(account_id, "R3" if row["permission"] == "system" else "R2")


# ---------------------------------------------------------------- 신청 건 조회

def _denied(message: str) -> dict:
    return {"ok": False, "code": "forbidden", "message": message}


def get_request_status(caller: Caller, request_id: str) -> dict:
    """신청 건의 상태를 조회합니다.

    R1은 본인이 신청한 건만 조회합니다. 타인의 건과 존재하지 않는 신청 ID는 같은 응답을 줘서
    다른 사람의 신청 ID가 존재하는지 알아내지 못하게 합니다.
    R2·R3 조회는 T2.3에서 구현하므로 지금은 데이터 없이 미구현으로 응답합니다.
    """
    request_id = (request_id or "").strip().upper()
    if not request_id:
        return {"ok": False, "code": "invalid_input", "message": "신청 ID를 입력해야 합니다."}

    if caller.role != "R1":
        return {"ok": False, "code": "not_implemented",
                "message": "R2·R3의 신청 건 조회는 아직 구현되지 않았습니다."}

    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT request_id, requester_id, status FROM requests WHERE request_id = ?",
            (request_id,),
        ).fetchone()

    if row is None or row["requester_id"] != caller.account_id:
        return _denied("본인이 신청한 건만 조회할 수 있습니다. 신청 ID를 확인해 주세요.")

    return {
        "ok": True,
        "request_id": row["request_id"],
        "status": row["status"],
        "status_label": STATUS_LABELS[row["status"]],
    }
