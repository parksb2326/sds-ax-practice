# pms_ops.py - 정책 조회, 적용 실패 이력, 롤백, 통신 확인, 벤더·기능 지원 (T8.2~T8.6). LLM 없이 직접 호출해 검증할 수 있습니다.
# 연결·실패 응답·Caller·신청 ID 형식은 pms_core.py의 것을 그대로 씁니다. MCP 서버(mcp_server.py)는 이 모듈의 얇은 래퍼입니다.
#
# 권한 (DESIGN 5-2): 다섯 기능 모두 R1은 거부, R2는 자신의 조회 그룹 방화벽(또는 그 방화벽의 신청 건)만, R3는 제한 없음.
# 조회 그룹 밖의 방화벽·신청 건은 "없는 것"과 같은 응답을 줘서 다른 그룹의 방화벽이 존재하는지 알아내지 못하게 합니다.
import re
from contextlib import closing
from datetime import datetime

from pms_core import (REQUEST_ID_PATTERN, STATUS_LABELS, Caller, _DENIED_R2, _fail, _next_step_for, connect)

FIREWALL_ID_PATTERN = re.compile(r"^fw-\d{2}$")
FAILURE_LIST_LIMIT = 50

_DENIED_FIREWALL_R2 = ("해당 방화벽을 찾을 수 없거나 조회 그룹 밖의 방화벽입니다. "
                       "본인의 조회 그룹 방화벽만 확인할 수 있으니 방화벽 ID를 다시 확인해 주세요.")
_FORBIDDEN_R1 = {
    "policies": "방화벽 정책 조회는 방화벽 운영자와 시스템 운영자만 할 수 있습니다.",
    "failures": "적용 실패 이력 조회는 방화벽 운영자와 시스템 운영자만 할 수 있습니다. 본인 신청 건의 상태는 신청 ID로 확인할 수 있습니다.",
    "rollback": "롤백은 방화벽 운영자와 시스템 운영자만 할 수 있습니다. 방화벽 운영자에게 요청해 주세요.",
    "connectivity": "통신 확인은 방화벽 운영자와 시스템 운영자만 할 수 있습니다.",
    "vendor": "벤더·기능 지원 현황은 방화벽 운영자와 시스템 운영자만 확인할 수 있습니다.",
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_firewall(caller: Caller, conn, firewall_id):
    """방화벽 한 대를 권한 검사와 함께 읽습니다. 성공하면 행, 실패하면 실패 dict."""
    text = (str(firewall_id) if firewall_id is not None else "").strip().lower()
    if not text:
        hint = ""
        if caller.role == "R2" and caller.groups:
            ids = [r["firewall_id"] for r in conn.execute(
                "SELECT firewall_id FROM firewalls WHERE group_id IN (" + ",".join("?" * len(caller.groups)) + ")"
                " ORDER BY firewall_id", caller.groups)]
            hint = " 조회할 수 있는 방화벽: " + ", ".join(ids) + "."
        return _fail("missing_input", "방화벽 ID를 알려 주세요 (예: fw-01)." + hint)
    if not FIREWALL_ID_PATTERN.match(text):
        return _fail("invalid_input", "방화벽 ID 형식이 올바르지 않습니다. 'fw-01'처럼 입력해 주세요.")
    row = conn.execute("SELECT firewall_id, vendor, group_id, address, port FROM firewalls WHERE firewall_id = ?",
                       (text,)).fetchone()
    if caller.role == "R2":
        if row is None or row["group_id"] not in caller.groups:
            return _fail("forbidden", _DENIED_FIREWALL_R2)
    elif row is None:  # R3
        return _fail("not_found", f"방화벽 {text}을(를) 찾을 수 없습니다.")
    return row


# ---------------------------------------------------------------- 정책 조회 (B3)

def get_policies(caller: Caller, firewall_id=None) -> dict:
    """방화벽 한 대에 적용된 정책 목록을 돌려줍니다 (R2는 조회 그룹 방화벽만, R3는 전체, R1은 거부)."""
    if caller.role == "R1":
        return _fail("forbidden", _FORBIDDEN_R1["policies"])
    with closing(connect()) as conn:
        fw = _load_firewall(caller, conn, firewall_id)
        if isinstance(fw, dict):
            return fw
        rows = conn.execute(
            "SELECT policy_id, name, source, destination, service, action, enabled FROM policies"
            " WHERE firewall_id = ? ORDER BY policy_id", (fw["firewall_id"],)).fetchall()
    result = {"ok": True, "firewall_id": fw["firewall_id"], "vendor": fw["vendor"], "total": len(rows),
              "policies": [{"policy_id": r["policy_id"], "name": r["name"], "source": r["source"],
                            "destination": r["destination"], "service": r["service"], "action": r["action"],
                            "enabled": bool(r["enabled"])} for r in rows]}
    if not rows:
        result["message"] = f"방화벽 {fw['firewall_id']}에는 적용된 정책이 없습니다."
    return result


# ---------------------------------------------------------------- 적용 실패와 롤백 이력 (B5)

def _log_dict(l) -> dict:
    return {"occurred_at": l["occurred_at"], "cause": l["cause"],
            "rolled_back_at": l["rolled_back_at"], "rolled_back_by": l["rolled_back_by"]}


def list_apply_failures(caller: Caller, request_id=None) -> dict:
    """적용 실패(ERROR) 신청 건과 실패 원인, 롤백 이력을 돌려줍니다 (R2는 조회 그룹 방화벽의 건만, R3는 전체, R1은 거부).

    request_id를 주면 그 신청 건의 모든 실패 로그(현재 원인과 롤백된 이전 이력)를, 비우면 현재 ERROR인 건의 목록을
    신청 ID 오름차순으로 FAILURE_LIST_LIMIT건까지 돌려줍니다."""
    if caller.role == "R1":
        return _fail("forbidden", _FORBIDDEN_R1["failures"])
    text = (str(request_id) if request_id is not None else "").strip().upper()
    if text and not REQUEST_ID_PATTERN.match(text):
        return _fail("invalid_input", "신청 ID 형식이 올바르지 않습니다. 'FW-2026-0001'처럼 입력해 주세요.")

    with closing(connect()) as conn:
        if text:
            row = conn.execute(
                "SELECT r.request_id, r.firewall_id, r.status, f.group_id FROM requests r"
                " LEFT JOIN firewalls f ON f.firewall_id = r.firewall_id WHERE r.request_id = ?", (text,)).fetchone()
            if caller.role == "R2":
                if row is None or row["group_id"] not in caller.groups:
                    return _fail("forbidden", _DENIED_R2)
            elif row is None:
                return _fail("not_found", "해당 신청 ID를 찾을 수 없습니다.")
            logs = conn.execute(
                "SELECT occurred_at, cause, rolled_back_at, rolled_back_by FROM request_error_logs"
                " WHERE request_id = ? ORDER BY log_id", (text,)).fetchall()
            current = [l for l in logs if l["rolled_back_at"] is None]
            history = [l for l in logs if l["rolled_back_at"] is not None]
            result = {"ok": True, "request_id": text, "firewall_id": row["firewall_id"], "status": row["status"],
                      "status_label": STATUS_LABELS[row["status"]], "failure_count": len(logs),
                      "rollback_count": len(history),
                      "current_failure": (_log_dict(current[-1]) if row["status"] == "ERROR" and current else None),
                      "rollback_history": [_log_dict(l) for l in history]}
            if not logs:
                result["message"] = f"{text} 신청 건에는 기록된 적용 실패 이력이 없습니다."
            elif not history:
                result["message"] = f"{text} 신청 건은 롤백된 이력이 없습니다."
            return result

        # 목록: 현재 ERROR인 신청 건
        where, params = "r.status = 'ERROR'", []
        if caller.role == "R2":
            if not caller.groups:
                return {"ok": True, "total": 0, "returned": 0, "has_more": False, "failures": []}
            where += " AND f.group_id IN (" + ",".join("?" * len(caller.groups)) + ")"
            params.extend(caller.groups)
        base = " FROM requests r LEFT JOIN firewalls f ON f.firewall_id = r.firewall_id WHERE " + where
        total = conn.execute("SELECT COUNT(*)" + base, params).fetchone()[0]
        reqs = conn.execute("SELECT r.request_id, r.firewall_id" + base + " ORDER BY r.request_id LIMIT ?",
                            [*params, FAILURE_LIST_LIMIT]).fetchall()
        failures = []
        for r in reqs:
            logs = conn.execute(
                "SELECT occurred_at, cause, rolled_back_at, rolled_back_by FROM request_error_logs"
                " WHERE request_id = ? ORDER BY log_id", (r["request_id"],)).fetchall()
            current = [l for l in logs if l["rolled_back_at"] is None]
            failures.append({"request_id": r["request_id"], "firewall_id": r["firewall_id"],
                             "current_failure": _log_dict(current[-1]) if current else None,
                             "rollback_count": sum(l["rolled_back_at"] is not None for l in logs)})
    result = {"ok": True, "total": total, "returned": len(failures), "has_more": total > len(failures), "failures": failures}
    if result["has_more"]:
        result["notice"] = f"전체 {total}건 중 신청 ID 순으로 앞의 {len(failures)}건만 보여 드립니다."
    return result


# ---------------------------------------------------------------- 롤백 (B9)
# 사람 확인(HITL)은 에이전트 쪽이 도구 호출 전에 받고, 승인되어도 여기서 권한과 상태를 다시 검사합니다.

def rollback_request(caller: Caller, request_id=None) -> dict:
    """적용 실패(ERROR) 신청 건을 CREATED로 되돌립니다. ERROR일 때만 가능 (N9). R2는 조회 그룹 안의 건만, R3는 전체, R1은 거부.

    기존 ERROR 로그는 삭제하지 않고 롤백 시각과 롤백한 계정을 기록해 이력으로 남깁니다. 더미 솔루션의 다음 적용 결과(sim_outcome)는
    성공으로 초기화합니다(롤백은 원인을 해결한 뒤 재시도하는 흐름이라는 T8.4 확정). 상태 변경과 로그 기록은 한 트랜잭션입니다."""
    if caller.role == "R1":
        return _fail("forbidden", _FORBIDDEN_R1["rollback"])
    text = (str(request_id) if request_id is not None else "").strip().upper()
    if not text:
        return _fail("invalid_input", "신청 ID를 입력해야 합니다.")
    if not REQUEST_ID_PATTERN.match(text):
        return _fail("invalid_input", "신청 ID 형식이 올바르지 않습니다. 'FW-2026-0001'처럼 입력해 주세요.")

    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT r.request_id, r.status, f.group_id FROM requests r"
            " LEFT JOIN firewalls f ON f.firewall_id = r.firewall_id WHERE r.request_id = ?", (text,)).fetchone()
        if caller.role == "R2":
            if row is None or row["group_id"] not in caller.groups:
                return _fail("forbidden", _DENIED_R2)
        elif row is None:
            return _fail("not_found", "해당 신청 ID를 찾을 수 없습니다.")

        def refuse(status: str) -> dict:
            return _fail("invalid_state",
                         f"{text} 신청 건은 현재 '{STATUS_LABELS[status]}'({status}) 상태라 롤백할 수 없습니다. "
                         f"롤백은 적용 실패(ERROR) 상태에서만 가능합니다. {_next_step_for(status)}")

        if row["status"] != "ERROR":
            return refuse(row["status"])

        with conn:  # 상태 변경과 로그 기록을 한 트랜잭션으로
            changed = conn.execute(
                "UPDATE requests SET status = 'CREATED', sim_outcome = '성공' WHERE request_id = ? AND status = 'ERROR'",
                (text,)).rowcount
            logged = 0
            if changed == 1:
                logged = conn.execute(
                    "UPDATE request_error_logs SET rolled_back_at = ?, rolled_back_by = ?"
                    " WHERE request_id = ? AND rolled_back_at IS NULL",
                    (_now(), caller.account_id, text)).rowcount
        if changed != 1:
            latest = conn.execute("SELECT status FROM requests WHERE request_id = ?", (text,)).fetchone()["status"]
            return refuse(latest)

    return {"ok": True, "request_id": text, "previous_status": "ERROR", "status": "CREATED",
            "status_label": STATUS_LABELS["CREATED"], "rolled_back_logs": logged,
            "message": ("롤백했습니다. 신청 건이 CREATED(신청 건 생성) 상태로 돌아갔습니다. 기존 적용 실패 기록은 삭제되지 않고 "
                        "이력으로 남아 있습니다. 이후 확인 처리와 적용 요청으로 다시 진행할 수 있습니다.")}


# ---------------------------------------------------------------- 통신 확인 (B7)

def check_connectivity(caller: Caller, firewall_id=None) -> dict:
    """솔루션과 방화벽 사이 통신이 되는지 확인합니다 (더미: 방화벽 주소/PORT가 접근제어 목록에 등록되어 있으면 정상, 아니면 막힘).
    R2는 조회 그룹 방화벽만, R3는 전체, R1은 거부."""
    if caller.role == "R1":
        return _fail("forbidden", _FORBIDDEN_R1["connectivity"])
    with closing(connect()) as conn:
        fw = _load_firewall(caller, conn, firewall_id)
        if isinstance(fw, dict):
            return fw
        found = conn.execute("SELECT 1 FROM access_control WHERE ip = ? AND port = ?",
                             (fw["address"], fw["port"])).fetchone()
    target = f"{fw['address']}:{fw['port']}"
    result = {"ok": True, "firewall_id": fw["firewall_id"], "vendor": fw["vendor"], "ip": fw["address"], "port": fw["port"],
              "connected": found is not None}
    if found:
        result["status"] = "정상"
        result["message"] = f"{fw['firewall_id']}({target}) 방화벽과 솔루션 사이 통신은 정상입니다. 접근제어에 등록되어 있습니다."
    else:
        result["status"] = "막힘"
        message = f"{fw['firewall_id']}({target}) 방화벽과 솔루션 사이 통신이 막혀 있습니다. 대상 {target}이(가) 접근제어에 등록되어 있지 않습니다."
        if caller.role == "R2":
            message += " IP, PORT, 사유로 접근제어 등록을 요청할 수 있습니다."
        else:
            message += " 방화벽 운영자가 접근제어 등록을 요청하면 요청 목록에서 승인할 수 있습니다."
        result["message"] = message
    return result


# ---------------------------------------------------------------- 벤더·기능 지원 (B6)

def _vendor_key(name: str) -> str:
    return re.sub(r"[\s\-_.]", "", name).lower()


def get_vendor_support(caller: Caller, vendor=None, feature=None) -> dict:
    """솔루션이 지원하는 방화벽 벤더와 기능의 현황을 돌려줍니다 (R2, R3. R1은 거부). 벤더나 기능으로 좁힐 수 있습니다.
    지원 여부의 기준은 vendor_support 테이블이고 검토·요청 중인 기능의 관련 Jira 이슈 번호는 R3에게만 함께 나옵니다 (Jira 확인은 R3 전용)."""
    if caller.role == "R1":
        return _fail("forbidden", _FORBIDDEN_R1["vendor"])
    vendor = (str(vendor) if vendor is not None else "").strip()
    feature = (str(feature) if feature is not None else "").strip()
    with closing(connect()) as conn:
        rows = conn.execute("SELECT vendor, feature, status, jira_key, note FROM vendor_support ORDER BY rowid").fetchall()
    vendors = list(dict.fromkeys(r["vendor"] for r in rows))
    features = list(dict.fromkeys(r["feature"] for r in rows))
    base = {"ok": True, "supported_vendors": vendors, "features": features,
            "source": "실제 지원 현황은 시스템에 등록된 데이터(vendor_support)와 관련 Jira 이슈 기준입니다."}

    if vendor:
        key = _vendor_key(vendor)   # "Palo Alto", "palo-alto"처럼 띄어쓰기·하이픈·대소문자가 달라도 같은 벤더로 봅니다
        matched = next((v for v in vendors if _vendor_key(v) == key), None)
        if matched is None:
            return {**base, "vendor": vendor, "vendor_supported": False, "entries": [],
                    "message": f"'{vendor}'은(는) 지원 벤더 목록에 없습니다. 지원 벤더: " + ", ".join(vendors)}
        rows = [r for r in rows if r["vendor"] == matched]
        base["vendor"] = matched
    if feature:
        needle = feature.lower().replace(" ", "")
        rows = [r for r in rows if needle in r["feature"].lower().replace(" ", "")]
        if not rows:
            return {**base, "feature": feature, "entries": [],
                    "message": f"'{feature}' 기능은 지원 현황 목록에 없습니다. 확인할 수 있는 기능: " + ", ".join(features)}
        base["feature"] = feature
    entries = [{"vendor": r["vendor"], "feature": r["feature"], "status": r["status"],
                **({"jira_key": r["jira_key"]} if r["jira_key"] and caller.role == "R3" else {}),   # Jira 이슈 확인은 R3 전용이라 이슈 번호도 R3에게만 (T9.12)
                **({"note": r["note"]} if r["note"] else {})}
               for r in rows]
    return {**base, "total": len(entries), "entries": entries}
