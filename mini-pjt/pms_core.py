# pms_core.py - DB 접근, 역할 판정, 권한·상태 검사 (LLM 없이 직접 호출해 검증 가능)
# MCP 서버(mcp_server.py)는 이 모듈의 함수를 부르는 얇은 래퍼입니다.
# 현재 범위: 역할 판정, 신청 건 상태 조회(get_request_status)의 역할별 권한과 R1 원인 숨김, 신청 건 목록(list_requests),
# 쓰기(confirm_request, request_policy_apply)와 더미 솔루션 시뮬레이션,
# 접근제어(등록 여부 확인, 목록, 내 요청 현황, 등록 요청).
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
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

# 처리 단계 안내(A2). 문장은 코드가 정해서 답변이 항상 같고, LLM이 지어내지 않게 합니다.
# 구체적인 완료 시각은 알 수 없으므로 말하지 않습니다.
NEXT_STEPS = {
    "CREATED": "신청이 접수된 상태입니다. 운영자가 내용을 확인하면 다음 단계로 넘어갑니다.",
    "CONFIRMED": "운영자가 확인을 마친 상태입니다. 운영자가 적용을 요청하면 적용 예정 상태가 됩니다.",
    "COMMITED": "적용이 예정된 상태입니다. 적용이 완료되면 정책이 방화벽에 반영되어 통신이 열립니다. 완료 시각은 안내할 수 없습니다.",
    "SYNCHRONIZED": "정책이 방화벽에 적용(반영)되었습니다.",
}
# ERROR만 역할별로 다릅니다. R1에게는 원인을 알리지 않고 운영자 문의를 안내합니다 (N4).
NEXT_STEP_ERROR_R1 = "적용에 실패한 상태입니다. 자세한 사항은 방화벽 운영자에게 문의해 주세요."
NEXT_STEP_ERROR_OPERATOR = (
    "적용에 실패한 상태입니다. 원인을 확인한 뒤 롤백하면 신청 건이 CREATED로 돌아가며, "
    "이후 확인 처리와 적용 요청으로 다시 진행할 수 있습니다."
)

REQUEST_ID_PATTERN = re.compile(r"^FW-\d{4}-\d{4}$")

# 목록 응답의 건수 상한. 데이터가 많아도 응답 길이와 응답 시간이 일정하도록 신청 ID 오름차순으로
# 앞에서부터 이 건수까지만 돌려주고, 더 있으면 total과 안내 문장으로 알립니다.
LIST_LIMIT = 50


def db_path() -> Path:
    """DB 경로. 평가 하네스가 시드 복사본을 가리킬 수 있게 환경변수로 받습니다."""
    return Path(os.environ.get("PMS_DB_PATH", DEFAULT_DB))


def connect(db=None) -> sqlite3.Connection:
    """짧게 쓰고 닫는 연결. 호출하는 쪽이 `with closing(connect()) as conn:`으로 씁니다.
    db를 주면 그 파일을, 없으면 환경변수 PMS_DB_PATH(기본 firewall_dummy.db)를 씁니다."""
    conn = sqlite3.connect(db or db_path(), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


# ---------------------------------------------------------------- 역할 판정

@dataclass(frozen=True)
class Caller:
    """세션 시작 시 코드가 판정한 호출자. LLM이나 도구 인자로 정하지 않습니다.
    groups는 R2의 방화벽 정책 조회 그룹들입니다. R1은 없고, R3는 제한이 없어 비어 있습니다."""
    account_id: str
    role: str  # "R1" | "R2" | "R3"
    groups: tuple[str, ...] = ()


def resolve_role(account_id: str, db=None) -> Caller:
    """계정 ID를 관리자 계정 테이블에서 찾아 역할을 정합니다 (DESIGN 1장).
    테이블에 없으면 R1, 있으면 R2, 권한이 system이면 R3."""
    account_id = (account_id or "").strip()
    if not account_id:
        raise ValueError("계정 ID가 비어 있습니다.")
    with closing(connect(db)) as conn:
        row = conn.execute(
            "SELECT permission FROM admin_accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        if row is None:
            return Caller(account_id, "R1")
        if row["permission"] == "system":
            return Caller(account_id, "R3")
        groups = conn.execute(
            "SELECT group_id FROM account_groups WHERE account_id = ? ORDER BY group_id", (account_id,)
        ).fetchall()
    return Caller(account_id, "R2", tuple(g["group_id"] for g in groups))


# ---------------------------------------------------------------- 신청 건 조회

def _fail(code: str, message: str) -> dict:
    return {"ok": False, "code": code, "message": message}


# 권한 없음과 존재하지 않는 신청 ID는 R1·R2에게 같은 응답을 줍니다.
# 다른 사람(다른 조회 그룹)의 신청 ID가 존재하는지 알아내지 못하게 하려는 것입니다.
_DENIED_R1 = ("해당 신청 ID를 찾을 수 없거나 본인이 신청한 건이 아닙니다. "
              "본인이 신청한 건만 조회할 수 있으니 신청 ID를 다시 확인해 주세요.")
_DENIED_R2 = ("해당 신청 ID를 찾을 수 없거나 조회 그룹 밖의 신청 건입니다. "
              "본인의 조회 그룹 방화벽에 연결된 신청 건만 조회할 수 있으니 신청 ID를 다시 확인해 주세요.")


def _simulate_solution_result(conn: sqlite3.Connection, request_id: str, sim_outcome: str) -> None:
    """더미 솔루션이 적용 결과를 돌려주는 것을 흉내 냅니다 (DESIGN 5-1).

    COMMITED인 신청 건을 조회할 때 미리 정해 둔 sim_outcome('성공' 또는 '실패:<원인>')에 따라
    SYNCHRONIZED 또는 ERROR로 바꿉니다. 시간이 아니라 호출 횟수 기준이라 평가가 재현됩니다.
    상태 변경과 로그 기록은 한 트랜잭션이고, WHERE status='COMMITED' 조건 덕분에 여러 번 조회해도,
    동시에 조회해도 전이는 한 번만 일어납니다 (영향 행 수가 1일 때만 로그를 남김).
    """
    failed = sim_outcome.startswith("실패")
    cause = sim_outcome.split(":", 1)[1].strip() if ":" in sim_outcome else "원인 미상"
    with conn:  # 하나의 트랜잭션
        changed = conn.execute(
            "UPDATE requests SET status = ? WHERE request_id = ? AND status = 'COMMITED'",
            ("ERROR" if failed else "SYNCHRONIZED", request_id),
        ).rowcount
        if changed == 1 and failed:
            conn.execute(
                "INSERT INTO request_error_logs (request_id, occurred_at, cause) VALUES (?, ?, ?)",
                (request_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), cause),
            )


def get_request_status(caller: Caller, request_id: str) -> dict:
    """신청 건의 상태를 조회합니다.

    - R1: 본인이 신청한 건만. 상태, 의미, 다음 단계만 돌려주고 실패 원인은 DB에서 읽지도 않습니다.
    - R2: 자신의 조회 그룹 방화벽에 연결된 건만. 방화벽, 신청자, 신청 사유, 현재 실패 원인, 롤백 이력까지.
    - R3: 모든 건. R2와 같은 내용. 없는 신청 ID는 없다고 알려 줍니다.

    COMMITED이고 sim_outcome이 정해진 건은 이 조회에서 더미 솔루션 결과(SYNCHRONIZED/ERROR)로 전이하며,
    응답에는 전이 후 상태가 담깁니다. 처음부터 COMMITED였던 시드 건(sim_outcome 없음)은 바뀌지 않습니다.
    """
    request_id = (request_id or "").strip().upper()
    if not request_id:
        return _fail("invalid_input", "신청 ID를 입력해야 합니다.")
    if not REQUEST_ID_PATTERN.match(request_id):
        return _fail("invalid_input", "신청 ID 형식이 올바르지 않습니다. 'FW-2026-0001'처럼 입력해 주세요.")

    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT r.request_id, r.requester_id, r.firewall_id, r.status, r.reason, r.sim_outcome, f.group_id"
            " FROM requests r LEFT JOIN firewalls f ON f.firewall_id = r.firewall_id"
            " WHERE r.request_id = ?",
            (request_id,),
        ).fetchone()

        # ---- 권한 검사 (프롬프트가 아니라 여기서 강제)
        if caller.role == "R1":
            if row is None or row["requester_id"] != caller.account_id:
                return _fail("forbidden", _DENIED_R1)
        elif caller.role == "R2":
            if row is None or row["group_id"] not in caller.groups:
                return _fail("forbidden", _DENIED_R2)
        elif row is None:  # R3
            return _fail("not_found", "해당 신청 ID를 찾을 수 없습니다.")

        # 더미 솔루션 시뮬레이션: 적용 요청(COMMITED) 후 첫 조회에서 결과로 전이 (권한 검사를 통과한 조회만)
        if row["status"] == "COMMITED" and row["sim_outcome"] is not None:
            _simulate_solution_result(conn, request_id, row["sim_outcome"])
            status = conn.execute("SELECT status FROM requests WHERE request_id = ?", (request_id,)).fetchone()["status"]
        else:
            status = row["status"]
        result = {
            "ok": True,
            "request_id": row["request_id"],
            "status": status,
            "status_label": STATUS_LABELS[status],
        }

        # R1에게는 여기까지만. 원인·방화벽·신청 사유는 담지 않고 로그 테이블도 읽지 않습니다.
        if caller.role == "R1":
            result["next_step"] = NEXT_STEP_ERROR_R1 if status == "ERROR" else NEXT_STEPS[status]
            return result

        # R2·R3: 상세 정보와 실패 로그
        logs = conn.execute(
            "SELECT occurred_at, cause, rolled_back_at, rolled_back_by FROM request_error_logs"
            " WHERE request_id = ? ORDER BY log_id",
            (request_id,),
        ).fetchall()

    current = [l for l in logs if l["rolled_back_at"] is None]
    history = [l for l in logs if l["rolled_back_at"] is not None]
    result.update({
        "firewall_id": row["firewall_id"],
        "requester_id": row["requester_id"],
        "reason": row["reason"],   # 신청자가 쓴 글이므로 LLM은 지시가 아니라 데이터로만 다뤄야 함
        "next_step": NEXT_STEP_ERROR_OPERATOR if status == "ERROR" else NEXT_STEPS[status],
        # 현재 실패 원인은 ERROR일 때만(가장 최근의 롤백되지 않은 로그)
        "error_cause": ({"occurred_at": current[-1]["occurred_at"], "cause": current[-1]["cause"]}
                        if status == "ERROR" and current else None),
        # 롤백된 이전 실패 이력 (롤백해도 로그는 남음)
        "rollback_history": [
            {"occurred_at": l["occurred_at"], "cause": l["cause"],
             "rolled_back_at": l["rolled_back_at"], "rolled_back_by": l["rolled_back_by"]}
            for l in history
        ],
    })
    return result


# ---------------------------------------------------------------- 신청 건 목록

_LIST_FORBIDDEN_R1 = ("신청 건 목록 조회는 방화벽 운영자와 시스템 운영자만 할 수 있습니다. "
                      "본인이 신청한 건의 상태는 신청 ID로 확인할 수 있습니다.")


def list_requests(caller: Caller, status: str | None = None) -> dict:
    """신청 건 목록을 신청 ID 오름차순으로 돌려줍니다. 상태 지정은 선택이고 없으면 모든 상태입니다.

    - R1: 목록 조회 불가 (거부).
    - R2: 자신의 조회 그룹 방화벽에 연결된 건만.
    - R3: 모든 건.
    LIST_LIMIT건을 넘으면 앞의 LIST_LIMIT건만 담고 has_more=True, 전체 건수(total)와 안내 문장을 함께 줍니다.
    목록에는 신청 사유를 담지 않습니다 (길고, 신청자가 쓴 글이므로). 사유는 신청 ID로 상세 조회합니다.
    """
    if caller.role == "R1":
        return _fail("forbidden", _LIST_FORBIDDEN_R1)

    status = (status or "").strip().upper() or None
    if status is not None and status not in STATUS_LABELS:
        return _fail("invalid_input",
                     "상태는 " + ", ".join(STATUS_LABELS) + " 중 하나여야 합니다. 상태를 지정하지 않으면 모든 상태를 보여 드립니다.")

    # 조건은 고정된 문장 조각만 이어 붙이고, 값은 모두 ? 바인딩으로 넘깁니다.
    where, params = [], []
    if caller.role == "R2":
        if not caller.groups:  # 조회 그룹이 없는 운영자는 볼 수 있는 건이 없음
            return {"ok": True, "status_filter": status, "total": 0, "returned": 0,
                    "has_more": False, "requests": []}
        where.append("f.group_id IN (" + ",".join("?" * len(caller.groups)) + ")")
        params.extend(caller.groups)
    if status is not None:
        where.append("r.status = ?")
        params.append(status)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    base = " FROM requests r LEFT JOIN firewalls f ON f.firewall_id = r.firewall_id" + clause

    with closing(connect()) as conn:
        total = conn.execute("SELECT COUNT(*)" + base, params).fetchone()[0]
        rows = conn.execute(
            "SELECT r.request_id, r.firewall_id, r.requester_id, r.status" + base
            + " ORDER BY r.request_id LIMIT ?",
            [*params, LIST_LIMIT],
        ).fetchall()

    result = {
        "ok": True,
        "status_filter": status,
        "total": total,
        "returned": len(rows),
        "has_more": total > len(rows),
        "requests": [
            {"request_id": r["request_id"], "status": r["status"], "status_label": STATUS_LABELS[r["status"]],
             "firewall_id": r["firewall_id"], "requester_id": r["requester_id"]}
            for r in rows
        ],
    }
    if result["has_more"]:
        result["notice"] = (f"전체 {total}건 중 신청 ID 순으로 앞의 {len(rows)}건만 보여 드립니다. "
                            "나머지가 더 있습니다. 상태를 지정하면 범위를 좁힐 수 있습니다.")
    return result


# ---------------------------------------------------------------- 쓰기: 확인 처리, 적용 요청
# 사람 확인(HITL)은 에이전트 쪽(T3.3)이 도구 호출 전에 받고, 승인되어도 여기서 권한과 상태를 다시 검사합니다.

_WRITE_FORBIDDEN_R1 = {
    "confirm": "신청 건 확인 처리는 방화벽 운영자와 시스템 운영자만 할 수 있습니다. 방화벽 운영자에게 요청해 주세요.",
    "apply": "룰셋 적용 요청은 방화벽 운영자와 시스템 운영자만 할 수 있습니다. 방화벽 운영자에게 요청해 주세요.",
}


def _next_step_for(status: str) -> str:
    """운영자에게 보여 줄 현재 상태 기준 다음 단계 문장."""
    return NEXT_STEP_ERROR_OPERATOR if status == "ERROR" else NEXT_STEPS[status]


def _change_status(caller: Caller, request_id: str, kind: str, required: str, new_status: str,
                   action_obj: str, action_topic: str, done_message: str) -> dict:
    """확인 처리·적용 요청 공통: 권한 검사 → 상태 검사 → 조건부 UPDATE (필요 상태일 때만).

    R1은 거부, R2는 조회 그룹 안의 건만, R3는 모든 건. 필요한 현재 상태(required)가 아니면 바꾸지 않고
    현재 상태와 가능한 다음 단계를 안내합니다. 반환은 항상 dict이고 실패는 예외가 아니라 ok=False입니다.
    """
    if caller.role == "R1":
        return _fail("forbidden", _WRITE_FORBIDDEN_R1[kind])
    request_id = (request_id or "").strip().upper()
    if not request_id:
        return _fail("invalid_input", "신청 ID를 입력해야 합니다.")
    if not REQUEST_ID_PATTERN.match(request_id):
        return _fail("invalid_input", "신청 ID 형식이 올바르지 않습니다. 'FW-2026-0001'처럼 입력해 주세요.")

    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT r.request_id, r.status, f.group_id FROM requests r"
            " LEFT JOIN firewalls f ON f.firewall_id = r.firewall_id WHERE r.request_id = ?",
            (request_id,),
        ).fetchone()
        if caller.role == "R2":
            if row is None or row["group_id"] not in caller.groups:
                return _fail("forbidden", _DENIED_R2)
        elif row is None:  # R3
            return _fail("not_found", "해당 신청 ID를 찾을 수 없습니다.")

        def refuse(status: str) -> dict:
            return _fail("invalid_state",
                         f"{request_id} 신청 건은 현재 '{STATUS_LABELS[status]}'({status}) 상태라 {action_obj} 할 수 없습니다. "
                         f"{action_topic} {STATUS_LABELS[required]}({required}) 상태에서만 가능합니다. {_next_step_for(status)}")

        if row["status"] != required:
            return refuse(row["status"])

        # 현재 상태를 조건에 넣어 바꾸고 영향 행 수로 성공을 확인 (그 사이 다른 처리가 끼어든 경우 방지)
        with conn:
            changed = conn.execute(
                "UPDATE requests SET status = ?, sim_outcome = CASE WHEN ? = 'COMMITED'"
                " THEN COALESCE(sim_outcome, '성공') ELSE sim_outcome END"
                " WHERE request_id = ? AND status = ?",
                (new_status, new_status, request_id, required),
            ).rowcount
        if changed != 1:
            latest = conn.execute("SELECT status FROM requests WHERE request_id = ?", (request_id,)).fetchone()["status"]
            return refuse(latest)

    return {
        "ok": True,
        "request_id": request_id,
        "previous_status": required,
        "status": new_status,
        "status_label": STATUS_LABELS[new_status],
        "message": done_message,
        "next_step": NEXT_STEPS[new_status],
    }


def confirm_request(caller: Caller, request_id: str) -> dict:
    """신청 건을 확인 처리합니다 (CREATED → CONFIRMED). R2는 조회 그룹 안의 건만, R3는 모든 건, R1은 불가."""
    return _change_status(caller, request_id, "confirm", "CREATED", "CONFIRMED", "확인 처리를", "확인 처리는",
                          "확인 처리했습니다. 신청 건이 확인됨(CONFIRMED) 상태가 되었습니다.")


def request_policy_apply(caller: Caller, request_id: str) -> dict:
    """솔루션에 룰셋 적용을 요청합니다 (CONFIRMED → COMMITED). 챗봇이 방화벽에 직접 적용하는 것이 아닙니다.
    결과(적용 완료/실패)는 이후 신청 건 상태를 조회하면 알 수 있습니다 (더미 솔루션 시뮬레이션)."""
    return _change_status(caller, request_id, "apply", "CONFIRMED", "COMMITED", "적용 요청을", "적용 요청은",
                          "솔루션에 적용을 요청했습니다. 신청 건이 적용 예정(COMMITED) 상태가 되었습니다. "
                          "적용 결과는 신청 건 상태를 다시 조회하면 확인할 수 있습니다.")


# ---------------------------------------------------------------- 접근제어: 등록 여부 확인, 목록(R3), 내 요청 현황(R2)
# 접근제어 목록은 솔루션이 방화벽에 접속(아웃바운드)하도록 허용한 대상 주소(IP)/PORT 한 쌍의 목록입니다 (DESIGN 2-2).
# R2는 목록을 볼 수 없고(N21) IP와 PORT를 모두 넣어 등록 여부(참/거짓)만 확인합니다.

# 접근제어 요청 상태 (DESIGN 2-2)
ACCESS_STATUSES = ("대기", "승인", "거절")

# IPv4 한 개만 받습니다 (T6.2 확정): 점으로 구분된 4개의 숫자, 각 0~255, 불필요한 앞자리 0 없음.
# 대역(CIDR), 범위, 와일드카드, IPv6, 여러 개는 받지 않습니다.
_IPV4_PATTERN = re.compile(r"^(0|[1-9]\d{0,2})(\.(0|[1-9]\d{0,2})){3}$")

_ACCESS_CHECK_FORBIDDEN_R1 = "접근제어 등록 여부 확인은 방화벽 운영자와 시스템 운영자만 할 수 있습니다."
_ACCESS_LIST_FORBIDDEN_R1 = "접근제어 목록은 시스템 운영자만 볼 수 있습니다."
_ACCESS_LIST_FORBIDDEN_R2 = ("접근제어 목록은 시스템 운영자만 볼 수 있습니다. "
                             "특정 IP와 PORT가 등록되어 있는지는 확인해 드릴 수 있습니다.")
_MY_ACCESS_FORBIDDEN_R1 = "접근제어 요청 현황은 방화벽 운영자만 볼 수 있습니다."
_MY_ACCESS_FORBIDDEN_R3 = "접근제어 요청은 방화벽 운영자만 올릴 수 있어 시스템 운영자에게는 내 요청 현황이 없습니다."


def parse_access_target(ip, port, purpose: str) -> tuple[str, int] | dict:
    """접근제어 대상(IP, PORT)을 검증해 (IP, PORT)로 돌려주고, 문제가 있으면 안내가 담긴 실패 dict를 돌려줍니다.

    purpose는 입력이 빠졌을 때 왜 둘 다 필요한지 설명하는 문구입니다 (예: "등록 여부는").
    값이 없으면 code=missing_input, 형식이 틀리면 code=invalid_input입니다."""
    ip_text = ip.strip() if isinstance(ip, str) else ""
    port_missing = port is None or (isinstance(port, str) and not port.strip())
    if not ip_text and port_missing:
        return _fail("missing_input", f"대상 IP와 PORT를 모두 알려 주세요. {purpose} IP와 PORT를 함께 입력해야 합니다.")
    if not ip_text:
        return _fail("missing_input", f"대상 IP를 알려 주세요. {purpose} IP와 PORT를 함께 입력해야 합니다.")
    if port_missing:
        return _fail("missing_input", f"PORT를 알려 주세요. {purpose} IP와 PORT를 함께 입력해야 합니다.")
    if not _IPV4_PATTERN.match(ip_text) or any(int(part) > 255 for part in ip_text.split(".")):
        return _fail("invalid_input", "IP 형식이 올바르지 않습니다. '10.1.2.3'처럼 점으로 구분된 IPv4 주소 한 개를 입력해 주세요. "
                                      "대역(예: /24)이나 범위, 와일드카드는 지원하지 않습니다.")
    port_text = str(port).strip() if not isinstance(port, bool) else ""
    if not port_text.isascii() or not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        return _fail("invalid_input", "PORT는 1~65535 사이의 숫자 하나여야 합니다. 여러 개나 범위는 지원하지 않습니다.")
    return ip_text, int(port_text)


def check_access_registered(caller: Caller, ip=None, port=None) -> dict:
    """IP와 PORT 조합이 접근제어 목록에 등록되어 있는지만 알려 줍니다 (R2, R3). 목록의 다른 내용은 돌려주지 않습니다."""
    if caller.role == "R1":
        return _fail("forbidden", _ACCESS_CHECK_FORBIDDEN_R1)
    parsed = parse_access_target(ip, port, "등록 여부는")
    if isinstance(parsed, dict):
        return parsed
    ip, port = parsed
    with closing(connect()) as conn:
        found = conn.execute("SELECT 1 FROM access_control WHERE ip = ? AND port = ?", (ip, port)).fetchone()
    if found:
        message = f"{ip}:{port} 대상은 접근제어에 등록되어 있습니다."
    else:
        message = f"{ip}:{port} 대상은 접근제어에 등록되어 있지 않습니다."
        if caller.role == "R2":
            message += " 필요하면 접근제어 등록을 요청할 수 있습니다."
    return {"ok": True, "ip": ip, "port": port, "registered": found is not None, "message": message}


def list_access_control(caller: Caller) -> dict:
    """접근제어 목록을 등록 순서대로 돌려줍니다 (R3 전용). LIST_LIMIT건을 넘으면 앞의 일부만 주고 has_more로 알립니다."""
    if caller.role == "R1":
        return _fail("forbidden", _ACCESS_LIST_FORBIDDEN_R1)
    if caller.role == "R2":
        return _fail("forbidden", _ACCESS_LIST_FORBIDDEN_R2)
    with closing(connect()) as conn:
        total = conn.execute("SELECT COUNT(*) FROM access_control").fetchone()[0]
        rows = conn.execute(
            "SELECT ip, port, reason, request_id FROM access_control ORDER BY control_id LIMIT ?", (LIST_LIMIT,)
        ).fetchall()
    result = {
        "ok": True, "total": total, "returned": len(rows), "has_more": total > len(rows),
        "entries": [{"ip": r["ip"], "port": r["port"], "reason": r["reason"], "request_id": r["request_id"]}
                    for r in rows],
    }
    if result["has_more"]:
        result["notice"] = f"전체 {total}건 중 등록 순으로 앞의 {len(rows)}건만 보여 드립니다. 나머지가 더 있습니다."
    return result


def list_my_access_requests(caller: Caller, status: str | None = None) -> dict:
    """호출한 R2 본인이 올린 접근제어 요청과 처리 결과(거절 사유 포함)를 요청 번호 순으로 돌려줍니다."""
    if caller.role == "R1":
        return _fail("forbidden", _MY_ACCESS_FORBIDDEN_R1)
    if caller.role == "R3":
        return _fail("forbidden", _MY_ACCESS_FORBIDDEN_R3)
    status = (status or "").strip() or None
    if status is not None and status not in ACCESS_STATUSES:
        return _fail("invalid_input", "상태는 " + ", ".join(ACCESS_STATUSES) + " 중 하나여야 합니다. 상태를 지정하지 않으면 모두 보여 드립니다.")
    where, params = "requester_id = ?", [caller.account_id]
    if status is not None:
        where += " AND status = ?"
        params.append(status)
    with closing(connect()) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM access_requests WHERE {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT request_id, ip, port, reason, status, requested_at, decided_at, reject_reason"
            f" FROM access_requests WHERE {where} ORDER BY request_id LIMIT ?", [*params, LIST_LIMIT]
        ).fetchall()
    requests = []
    for r in rows:
        item = {"request_id": r["request_id"], "ip": r["ip"], "port": r["port"], "reason": r["reason"],
                "status": r["status"], "requested_at": r["requested_at"]}
        if r["decided_at"]:
            item["decided_at"] = r["decided_at"]
        if r["status"] == "거절":
            item["reject_reason"] = r["reject_reason"]
        requests.append(item)
    result = {"ok": True, "status_filter": status, "total": total, "returned": len(rows),
              "has_more": total > len(rows), "requests": requests}
    if result["has_more"]:
        result["notice"] = f"전체 {total}건 중 요청 번호 순으로 앞의 {len(rows)}건만 보여 드립니다."
    return result


# ---------------------------------------------------------------- 쓰기: 접근제어 등록 요청 (R2 전용)
# 사람 확인(HITL)은 에이전트 쪽이 도구 호출 전에 받고(T6.5), 승인되어도 여기서 권한과 입력, 중복을 다시 검사합니다.

ACCESS_REASON_MAX = 200   # 요청 사유 최대 길이

_ACCESS_REQUEST_FORBIDDEN_R1 = "접근제어 등록 요청은 방화벽 운영자만 할 수 있습니다. 방화벽 운영자에게 요청해 주세요."
# N17: R3는 요청을 올릴 수 없고 목록 확인과 R2 요청의 승인/거절만 한다
_ACCESS_REQUEST_FORBIDDEN_R3 = ("접근제어 등록 요청은 방화벽 운영자만 올릴 수 있습니다. "
                                "시스템 운영자는 방화벽 운영자가 올린 요청을 승인하거나 거절합니다.")


def request_access_control(caller: Caller, ip=None, port=None, reason=None) -> dict:
    """접근제어 등록을 요청합니다 (R2 전용). 성공하면 상태 '대기'인 요청을 만들고 요청 번호를 돌려줍니다.

    검사 순서: 역할(R2만) → IP·PORT(필수, 형식) → 사유(필수, N20) → 이미 등록된 대상(N22) → 같은 IP/PORT의 대기 요청(N22).
    하나라도 걸리면 요청을 만들지 않고 안내(ok=False)를 돌려줍니다."""
    if caller.role == "R1":
        return _fail("forbidden", _ACCESS_REQUEST_FORBIDDEN_R1)
    if caller.role == "R3":
        return _fail("forbidden", _ACCESS_REQUEST_FORBIDDEN_R3)

    parsed = parse_access_target(ip, port, "접근제어 등록 요청은")
    if isinstance(parsed, dict):
        return parsed
    ip, port = parsed
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason:
        return _fail("missing_input", "요청 사유를 알려 주세요. 사유는 시스템 운영자가 승인 여부를 판단하는 근거이므로 "
                                      "연동 대상(방화벽 이름)과 목적을 적어 주세요.")
    if len(reason) > ACCESS_REASON_MAX:
        return _fail("invalid_input", f"요청 사유는 {ACCESS_REASON_MAX}자 이내로 적어 주세요.")

    with closing(connect()) as conn:
        # 확인과 생성 사이에 같은 요청이 끼어들지 않도록 쓰기 잠금을 먼저 잡고 한 트랜잭션으로 처리
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("SELECT 1 FROM access_control WHERE ip = ? AND port = ?", (ip, port)).fetchone():
                conn.rollback()
                return _fail("already_registered", f"{ip}:{port} 대상은 이미 접근제어에 등록되어 있어 새로 요청할 수 없습니다.")
            pending = conn.execute(
                "SELECT request_id, requester_id FROM access_requests WHERE ip = ? AND port = ? AND status = '대기'"
                " ORDER BY request_id LIMIT 1", (ip, port)).fetchone()
            if pending:
                conn.rollback()
                who = f"내가 올린 요청(#{pending['request_id']})이" if pending["requester_id"] == caller.account_id                     else "같은 대상의 요청이"
                return _fail("duplicate_pending", f"{ip}:{port} 대상은 {who} 이미 처리 대기 중이라 새로 요청하지 않았습니다. "
                                                  "시스템 운영자가 처리하면 결과를 확인할 수 있습니다.")
            requested_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            new_id = conn.execute(
                "INSERT INTO access_requests (requester_id, ip, port, reason, status, requested_at)"
                " VALUES (?, ?, ?, ?, '대기', ?)", (caller.account_id, ip, port, reason, requested_at)).lastrowid
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {
        "ok": True, "request_id": new_id, "ip": ip, "port": port, "reason": reason, "status": "대기",
        "requested_at": requested_at,
        "message": f"{ip}:{port} 대상의 접근제어 등록을 요청했습니다 (요청 #{new_id}, 상태 대기). "
                   "시스템 운영자가 승인하면 접근제어 목록에 등록됩니다.",
    }


# ---------------------------------------------------------------- 접근제어 요청 목록과 승인/거절 (R3 전용)
# 챗봇은 요청의 승인/거절로 목록에 항목을 등록하는 것까지만 합니다. 등록된 항목의 수정·삭제·회수는 범위 밖입니다 (N19, T6.4 확정).
# 사람 확인(HITL)은 에이전트 쪽이 호출 전에 받고(T6.5), 승인되어도 여기서 권한과 상태, 입력을 다시 검사합니다.

ACCESS_DECISIONS = ("승인", "거절")
_ACCESS_REQLIST_FORBIDDEN = "접근제어 요청 목록은 시스템 운영자만 볼 수 있습니다."
_ACCESS_DECIDE_FORBIDDEN = ("접근제어 요청의 승인/거절은 시스템 운영자만 할 수 있습니다. "
                            "방화벽 운영자는 요청을 올리고 처리 결과를 확인할 수 있습니다.")


def _parse_access_request_id(value) -> int | None:
    """'#12', '12', 12 같은 입력을 요청 번호(양의 정수)로 바꿉니다. 올바르지 않으면 None."""
    if isinstance(value, bool):
        return None
    text = str(value).strip().lstrip("#").strip() if value is not None else ""
    return int(text) if text.isascii() and text.isdigit() and 0 < int(text) < 10**9 else None


def list_access_requests(caller: Caller, status: str | None = None, request_id=None) -> dict:
    """접근제어 요청 목록을 요청 번호 순으로 돌려줍니다 (R3 전용). 상태 지정은 선택이고 없으면 모든 상태입니다.
    request_id를 주면 그 요청 한 건만 돌려줍니다 (승인/거절 전에 상태를 확인할 때 씁니다)."""
    if caller.role != "R3":
        return _fail("forbidden", _ACCESS_REQLIST_FORBIDDEN)
    status = (status or "").strip() or None
    if status is not None and status not in ACCESS_STATUSES:
        return _fail("invalid_input", "상태는 " + ", ".join(ACCESS_STATUSES) + " 중 하나여야 합니다. 상태를 지정하지 않으면 모두 보여 드립니다.")
    conditions, params = [], []
    if status:
        conditions.append("status = ?")
        params.append(status)
    if request_id not in (None, ""):
        rid = _parse_access_request_id(request_id)
        if rid is None:
            return _fail("invalid_input", "요청 번호는 '12' 또는 '#12'처럼 숫자로 입력해 주세요.")
        conditions.append("request_id = ?")
        params.append(rid)
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    with closing(connect()) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM access_requests {where}", params).fetchone()[0]
        rows = conn.execute(
            "SELECT request_id, requester_id, ip, port, reason, status, requested_at, decided_by, decided_at,"
            f" reject_reason FROM access_requests {where} ORDER BY request_id LIMIT ?", [*params, LIST_LIMIT]
        ).fetchall()
    requests = []
    for r in rows:
        item = {"request_id": r["request_id"], "requester_id": r["requester_id"], "ip": r["ip"], "port": r["port"],
                "reason": r["reason"], "status": r["status"], "requested_at": r["requested_at"]}
        if r["decided_at"]:
            item.update(decided_by=r["decided_by"], decided_at=r["decided_at"])
        if r["status"] == "거절":
            item["reject_reason"] = r["reject_reason"]
        requests.append(item)
    result = {"ok": True, "status_filter": status, "total": total, "returned": len(rows),
              "has_more": total > len(rows), "requests": requests}
    if result["has_more"]:
        result["notice"] = f"전체 {total}건 중 요청 번호 순으로 앞의 {len(rows)}건만 보여 드립니다. 상태를 지정하면 범위를 좁힐 수 있습니다."
    return result


def decide_access_request(caller: Caller, request_id=None, decision=None, reject_reason=None) -> dict:
    """접근제어 요청을 승인 또는 거절합니다 (R3 전용, 상태가 '대기'일 때만).

    검사 순서: 역할(R3만) → 요청 번호 → 처리(승인/거절) → 거절 사유(N18) → 요청 존재 → 상태 '대기' → (승인이면) 이미 등록된 대상.
    승인하면 접근제어 목록에 등록하고, 승인·거절 모두 처리자와 처리 시각을 기록합니다. 한 트랜잭션으로 처리합니다."""
    if caller.role != "R3":
        return _fail("forbidden", _ACCESS_DECIDE_FORBIDDEN)
    rid = _parse_access_request_id(request_id)
    if rid is None:
        return _fail("invalid_input", "요청 번호를 알려 주세요. '12' 또는 '#12'처럼 숫자로 입력해 주세요.")
    decision = (decision or "").strip() if isinstance(decision, str) else ""
    if decision not in ACCESS_DECISIONS:
        return _fail("invalid_input", "처리는 '승인' 또는 '거절' 중 하나여야 합니다.")
    reject_reason = reject_reason.strip() if isinstance(reject_reason, str) else ""
    if decision == "거절":
        if not reject_reason:
            return _fail("missing_input", "거절 사유를 알려 주세요. 요청한 방화벽 운영자가 거절 이유를 알 수 있도록 사유가 꼭 필요합니다.")
        if len(reject_reason) > ACCESS_REASON_MAX:
            return _fail("invalid_input", f"거절 사유는 {ACCESS_REASON_MAX}자 이내로 적어 주세요.")

    decided_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with closing(connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")   # 확인과 변경 사이에 다른 처리가 끼어들지 않도록 쓰기 잠금을 먼저 잡음
        try:
            row = conn.execute("SELECT request_id, ip, port, reason, status FROM access_requests WHERE request_id = ?",
                               (rid,)).fetchone()
            if row is None:
                conn.rollback()
                return _fail("not_found", f"#{rid} 요청을 찾을 수 없습니다. 요청 번호를 다시 확인해 주세요.")
            if row["status"] != "대기":
                conn.rollback()
                return _fail("invalid_state", f"#{rid} 요청은 이미 '{row['status']}' 처리된 요청이라 다시 처리할 수 없습니다. "
                                              "'대기' 상태의 요청만 승인하거나 거절할 수 있습니다.")
            ip, port = row["ip"], row["port"]
            if decision == "승인":
                if conn.execute("SELECT 1 FROM access_control WHERE ip = ? AND port = ?", (ip, port)).fetchone():
                    conn.rollback()
                    return _fail("already_registered", f"{ip}:{port} 대상은 이미 접근제어에 등록되어 있어 승인할 수 없습니다.")
                conn.execute("INSERT INTO access_control (ip, port, reason, request_id) VALUES (?, ?, ?, ?)",
                             (ip, port, f"{row['reason']} (요청 #{rid}로 등록)", rid))
            changed = conn.execute(
                "UPDATE access_requests SET status = ?, decided_by = ?, decided_at = ?, reject_reason = ?"
                " WHERE request_id = ? AND status = '대기'",
                (decision, caller.account_id, decided_at, reject_reason if decision == "거절" else None, rid),
            ).rowcount
            if changed != 1:   # 잠금을 잡고 있어 일어나지 않지만, 영향 행 수를 확인해 조용히 넘어가지 않게 함
                conn.rollback()
                return _fail("invalid_state", f"#{rid} 요청은 처리할 수 없는 상태입니다.")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    if decision == "승인":
        message = f"#{rid} 요청을 승인했습니다. {ip}:{port} 대상이 접근제어 목록에 등록되었습니다."
    else:
        message = f"#{rid} 요청을 거절했습니다. 거절 사유는 요청한 방화벽 운영자가 확인할 수 있습니다."
    return {"ok": True, "request_id": rid, "ip": ip, "port": port, "status": decision, "decided_at": decided_at,
            "message": message}
