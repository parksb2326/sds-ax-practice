# pms_system.py - 시스템 상태(현재값, 이력)와 등급·hang 판정 (R3 전용). LLM 없이 직접 호출해 검증할 수 있습니다.
# pms_core.py의 연결·실패 응답·Caller를 그대로 씁니다. MCP 서버(mcp_server.py)는 이 모듈의 얇은 래퍼입니다.
#
# 판정 기준 (DESIGN 2-3, 사용자가 정한 값):
#   - CPU/Memory 사용률: 60% 이상 Warning, 90% 이상 Critical, 100% Fatal, 그 미만 Normal
#   - DB 스토리지 사용률, DB Active Session 사용률(최대 500, 즉 300/450/500)도 같은 등급 기준
#   - WAS: Tomcat 가동 UP / 중지 DOWN
#   - Jenkins: 실행 중인 job의 로그 출력이 20분 이상 없으면 HANG (실행 중이 아니면 판정하지 않고 정상)
# '현재'는 실제 시각이 아니라 DB에 고정한 기준 시각(system_meta.reference_time)입니다 (T7.1 확정).
from contextlib import closing
from datetime import datetime, timedelta

from pms_core import Caller, _fail, connect

GRADES = ("Normal", "Warning", "Critical", "Fatal")
WARNING_PCT, CRITICAL_PCT, FATAL_PCT = 60, 90, 100
DB_MAX_SESSIONS = 500
HANG_MINUTES = 20

ITEMS = ("CPU", "Memory", "WAS", "DB", "Jenkins")
HISTORY_MAX_MINUTES = 1440          # 이력 조회 최대 기간 (24시간)
HISTORY_SAMPLE_LIMIT = 50           # 표본으로 돌려줄 최대 개수
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

_FORBIDDEN = "시스템 상태는 시스템 운영자만 조회할 수 있습니다."


# ---------------------------------------------------------------- 등급·hang 판정 (T7.2, 순수 함수)

def grade_ratio(value: float, maximum: float) -> str:
    """value가 maximum의 몇 %인지로 등급을 정합니다. 부동소수점 오차가 없도록 곱셈으로 비교합니다 (300/500=60% 정확히 Warning)."""
    scaled = value * 100
    if scaled >= FATAL_PCT * maximum:
        return "Fatal"
    if scaled >= CRITICAL_PCT * maximum:
        return "Critical"
    if scaled >= WARNING_PCT * maximum:
        return "Warning"
    return "Normal"


def grade_percent(pct: float) -> str:
    """CPU·Memory·스토리지 사용률(%)의 등급."""
    return grade_ratio(pct, 100)


def grade_sessions(count: int, maximum: int = DB_MAX_SESSIONS) -> str:
    """DB Active Session 수의 등급 (최대 500 기준 300/450/500)."""
    return grade_ratio(count, maximum)


def silent_minutes(last_log_at: str, now: str) -> int:
    """마지막 로그 출력 후 지난 분(내림). now보다 미래이면 0."""
    delta = datetime.strptime(now, TIME_FORMAT) - datetime.strptime(last_log_at, TIME_FORMAT)
    return max(0, int(delta.total_seconds() // 60))


def jenkins_state(running: bool, last_log_at: str, now: str) -> str:
    """'HANG' 또는 '정상'. 실행 중이고 무출력이 20분 이상이어야 HANG이며, 실행 중이 아닌 job은 판정하지 않습니다."""
    return "HANG" if running and silent_minutes(last_log_at, now) >= HANG_MINUTES else "정상"


def _trend(first: float, last: float) -> str:
    """처음과 마지막 값의 차이로 본 추세 (5 이상 오르면 상승, 5 이상 내리면 하락)."""
    if last - first >= 5:
        return "상승"
    if first - last >= 5:
        return "하락"
    return "유지"


# ---------------------------------------------------------------- 공통

def reference_time(conn) -> str:
    row = conn.execute("SELECT value FROM system_meta WHERE key = 'reference_time'").fetchone()
    return row["value"]


def _parse_item(item) -> str | dict:
    """항목 이름을 표준 이름으로 바꿉니다 (대소문자 무시). 올바르지 않으면 실패 dict."""
    text = (item or "").strip()
    for name in ITEMS:
        if text.lower() == name.lower():
            return name
    return _fail("invalid_input", "항목은 " + ", ".join(ITEMS) + " 중 하나여야 합니다.")


def _cpu_mem(pct: float) -> dict:
    return {"usage_pct": pct, "grade": grade_percent(pct)}


def _db_block(used: float, total: float, sessions: int) -> dict:
    storage_pct = round(used * 100 / total, 1)
    return {
        "storage": {"used_gb": used, "total_gb": total, "usage_pct": storage_pct, "grade": grade_percent(storage_pct)},
        "active_sessions": {"count": sessions, "capacity": DB_MAX_SESSIONS,
                            "usage_pct": round(sessions * 100 / DB_MAX_SESSIONS, 1),
                            "grade": grade_sessions(sessions)},
    }


# ---------------------------------------------------------------- 현재 상태 (T7.3)

def get_system_status(caller: Caller, item=None, job=None) -> dict:
    """PMS 시스템의 현재 상태(기준 시각)를 돌려줍니다 (R3 전용). item을 비우면 5개 항목 전체.
    job을 주면 Jenkins의 그 job만 보며, 없는 job은 not_found와 존재하는 job 목록을 안내합니다."""
    if caller.role != "R3":
        return _fail("forbidden", _FORBIDDEN)
    job = (job or "").strip() or None
    if (item or "").strip():
        parsed = _parse_item(item)
        if isinstance(parsed, dict):
            return parsed
        item = parsed
    else:
        item = "Jenkins" if job else None
    if job and item != "Jenkins":
        return _fail("invalid_input", "job은 Jenkins 항목에서만 지정할 수 있습니다.")

    with closing(connect()) as conn:
        now = reference_time(conn)
        m = conn.execute("SELECT * FROM system_metrics WHERE measured_at <= ? ORDER BY measured_at DESC LIMIT 1", (now,)).fetchone()
        jenkins_at = conn.execute("SELECT MAX(measured_at) FROM jenkins_job_status WHERE measured_at <= ?", (now,)).fetchone()[0]
        jobs = conn.execute("SELECT job_name, running, last_log_at FROM jenkins_job_status WHERE measured_at = ? ORDER BY rowid",
                            (jenkins_at,)).fetchall()
    names = [j["job_name"] for j in jobs]
    if job and job not in names:
        return _fail("not_found", f"Jenkins job '{job}'을(를) 찾을 수 없습니다. 존재하는 job: " + ", ".join(names))

    items: dict = {}
    wanted = [item] if item else list(ITEMS)
    for name in wanted:
        if name == "CPU":
            items["CPU"] = _cpu_mem(m["cpu_pct"])
        elif name == "Memory":
            items["Memory"] = _cpu_mem(m["memory_pct"])
        elif name == "WAS":
            items["WAS"] = {"tomcat": "UP" if m["tomcat_up"] else "DOWN"}
        elif name == "DB":
            items["DB"] = _db_block(m["db_storage_used_gb"], m["db_storage_total_gb"], m["db_active_sessions"])
        else:
            states = [{"job_name": j["job_name"], "status": jenkins_state(bool(j["running"]), j["last_log_at"], now),
                       "running": bool(j["running"]), "last_log_at": j["last_log_at"],
                       "silent_minutes": silent_minutes(j["last_log_at"], now)}
                      for j in jobs if not job or j["job_name"] == job]
            items["Jenkins"] = {"jobs": states, "hang_jobs": [s["job_name"] for s in states if s["status"] == "HANG"],
                                "hang_rule": f"실행 중인 job의 로그 출력이 {HANG_MINUTES}분 이상 없으면 HANG"}
    return {"ok": True, "reference_time": now, "measured_at": m["measured_at"], "items": items}


# ---------------------------------------------------------------- 이력 (T7.4)

def _sample(rows: list, limit: int = HISTORY_SAMPLE_LIMIT) -> list:
    """시간순 행이 limit보다 많으면 처음과 끝을 포함해 고르게 줄입니다."""
    if len(rows) <= limit:
        return rows
    return [rows[round(i * (len(rows) - 1) / (limit - 1))] for i in range(limit)]


def get_system_history(caller: Caller, item=None, minutes=60) -> dict:
    """기준 시각 이전 minutes분 동안의 측정 이력을 돌려줍니다 (R3 전용, 1~1440분). 기준 시각 직전 구간만 포함합니다
    (기준 시각 - minutes 초과 ~ 기준 시각 이하). 건수는 코드가 세며, 많으면 표본(최대 50개)과 요약 통계를 줍니다."""
    if caller.role != "R3":
        return _fail("forbidden", _FORBIDDEN)
    if not (item or "").strip():
        return _fail("missing_input", "조회할 항목을 알려 주세요. " + ", ".join(ITEMS) + " 중 하나입니다.")
    item = _parse_item(item)
    if isinstance(item, dict):
        return item
    try:
        if isinstance(minutes, bool):
            raise ValueError
        minutes = int(str(minutes).strip()) if not isinstance(minutes, int) else minutes
    except ValueError:
        return _fail("invalid_input", "기간은 분 단위 숫자로 알려 주세요 (예: 지난 1시간은 60).")
    if not 1 <= minutes <= HISTORY_MAX_MINUTES:
        return _fail("invalid_input", f"기간은 1분 이상 {HISTORY_MAX_MINUTES}분(24시간) 이하여야 합니다.")

    with closing(connect()) as conn:
        now = reference_time(conn)
        start = (datetime.strptime(now, TIME_FORMAT) - timedelta(minutes=minutes)).strftime(TIME_FORMAT)
        result = {"ok": True, "item": item, "reference_time": now, "period_minutes": minutes, "from_exclusive": start, "to": now}
        if item == "Jenkins":
            rows = conn.execute(
                "SELECT measured_at, job_name, running, last_log_at FROM jenkins_job_status"
                " WHERE measured_at > ? AND measured_at <= ? ORDER BY measured_at, rowid", (start, now)).fetchall()
            hangs = [{"measured_at": r["measured_at"], "job_name": r["job_name"],
                      "silent_minutes": silent_minutes(r["last_log_at"], r["measured_at"])}
                     for r in rows if jenkins_state(bool(r["running"]), r["last_log_at"], r["measured_at"]) == "HANG"]
            result.update(snapshot_interval_minutes=30, snapshots=len({r["measured_at"] for r in rows}),
                          hang_count=len(hangs), hang_events=hangs,
                          hang_rule=f"실행 중인 job의 로그 출력이 {HANG_MINUTES}분 이상 없으면 HANG")
            return result
        rows = conn.execute("SELECT * FROM system_metrics WHERE measured_at > ? AND measured_at <= ? ORDER BY measured_at",
                            (start, now)).fetchall()

    result["count"] = len(rows)
    if not rows:
        result["message"] = "해당 기간에 측정된 값이 없습니다."
        return result
    result["interval_minutes"] = 5
    if item in ("CPU", "Memory"):
        col = "cpu_pct" if item == "CPU" else "memory_pct"
        values = [r[col] for r in rows]
        result["summary"] = {"min": min(values), "max": max(values), "avg": round(sum(values) / len(values), 1),
                             "first": values[0], "latest": values[-1], "latest_grade": grade_percent(values[-1]),
                             "trend": _trend(values[0], values[-1]),
                             "max_grade": grade_percent(max(values))}
        picked = _sample(rows)
        result["samples"] = [{"measured_at": r["measured_at"], "usage_pct": r[col], "grade": grade_percent(r[col])} for r in picked]
    elif item == "WAS":
        down = [r["measured_at"] for r in rows if not r["tomcat_up"]]
        result["summary"] = {"latest": "UP" if rows[-1]["tomcat_up"] else "DOWN", "down_count": len(down),
                             "down_times": down[:HISTORY_SAMPLE_LIMIT]}
        picked = _sample(rows)
        result["samples"] = [{"measured_at": r["measured_at"], "tomcat": "UP" if r["tomcat_up"] else "DOWN"} for r in picked]
    else:  # DB
        sessions = [r["db_active_sessions"] for r in rows]
        pcts = [round(r["db_storage_used_gb"] * 100 / r["db_storage_total_gb"], 1) for r in rows]
        result["summary"] = {
            "active_sessions": {"min": min(sessions), "max": max(sessions), "avg": round(sum(sessions) / len(sessions), 1),
                                "latest": sessions[-1], "latest_grade": grade_sessions(sessions[-1]),
                                "max_grade": grade_sessions(max(sessions)), "trend": _trend(sessions[0], sessions[-1]),
                                "capacity": DB_MAX_SESSIONS},
            "storage": {"min_pct": min(pcts), "max_pct": max(pcts), "latest_pct": pcts[-1], "latest_grade": grade_percent(pcts[-1])},
        }
        picked = _sample(rows)
        result["samples"] = [{"measured_at": r["measured_at"], "active_sessions": r["db_active_sessions"],
                              "sessions_grade": grade_sessions(r["db_active_sessions"]),
                              "storage_pct": round(r["db_storage_used_gb"] * 100 / r["db_storage_total_gb"], 1)} for r in picked]
    result["sampled"] = len(picked) < len(rows)
    if result["sampled"]:
        result["notice"] = f"전체 {len(rows)}건 중 시간 순으로 고르게 고른 {len(picked)}건만 보여 드립니다. 요약 통계는 전체 {len(rows)}건 기준입니다."
    return result
