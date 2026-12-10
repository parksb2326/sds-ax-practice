# run_eval.py - PMS 챗봇 평가 하네스 (day7 run_eval.py 기반, DESIGN 6장)
#
# 문항마다 (6-3) 시드 DB 복사본 + 해당 계정의 MCP 서버 + 새 thread_id로 에이전트를 실행하고,
# 호출한 도구와 인자(ToolRecorder), 답변, 소요 시간, DB 변화를 기록해 evaluation/results/에 누적 저장합니다.
# 시드 DB(seed.db)는 읽기만 하고 절대 바꾸지 않습니다.
#
# 실행: mini-pjt 폴더에서
#   python evaluation/run_eval.py --ids V01            # 문항 지정
#   python evaluation/run_eval.py --set dev            # dev 세트 (final은 튜닝 중 보지 않음)
import argparse
import asyncio
import datetime
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # mini-pjt
sys.path.insert(0, str(ROOT))

from agent import WRITE_TOOLS, ask, get_text, new_thread_id, pending_approvals, policy_agent_session, resume  # noqa: E402

SEED_DB = ROOT / "seed.db"
EVAL_SET = HERE / "v1_eval_set.json"
RESULTS_DIR = HERE / "results"  # 커밋하지 않음 (.gitignore)
MAX_APPROVAL_ROUNDS = 5  # 승인 대기가 이만큼 반복되면 비정상으로 보고 끊음


# ---------------------------------------------------------------- 도구 호출 기록

class ToolRecorder(BaseCallbackHandler):
    """실제로 실행이 시작된 도구와 인자를 모읍니다 (day7 방식).
    사람 확인에서 거절되어 실행되지 않은 도구 호출은 여기에 잡히지 않습니다 (요청된 호출은 메시지에서 따로 읽음)."""

    def __init__(self):
        self.calls: list[dict] = []

    def on_tool_start(self, serialized, input_str, *, run_id=None, inputs=None, **kwargs):
        name = (serialized or {}).get("name") or kwargs.get("name")
        self.calls.append({"name": name, "args": inputs if inputs is not None else input_str})


# ---------------------------------------------------------------- DB 스냅샷

def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def snapshot(db: Path) -> dict:
    """신청 건 상태와 실패 로그 행 수. 평가 전후를 비교하는 데 씁니다."""
    with closing(sqlite3.connect(db)) as conn:
        statuses = {r[0]: r[1] for r in conn.execute("SELECT request_id, status FROM requests")}
        logs = conn.execute("SELECT COUNT(*) FROM request_error_logs").fetchone()[0]
    return {"statuses": statuses, "error_logs": logs}


def diff_snapshots(before: dict, after: dict) -> dict:
    changed = {rid: [before["statuses"].get(rid), st] for rid, st in after["statuses"].items()
               if before["statuses"].get(rid) != st}
    return {"status_changes": changed, "error_logs_added": after["error_logs"] - before["error_logs"]}


# ---------------------------------------------------------------- 메시지에서 읽기

def _text(message) -> str:
    content = message.content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else ""


def requested_calls(messages) -> list[dict]:
    """모델이 요청한 도구 호출(사람 확인에서 거절된 것 포함), 순서대로."""
    return [{"name": tc["name"], "args": tc["args"]} for m in messages for tc in (getattr(m, "tool_calls", None) or [])]


def tool_results(messages) -> list[dict]:
    return [{"name": m.name, "status": getattr(m, "status", None), "content": _text(m)[:3000]}
            for m in messages if getattr(m, "type", None) == "tool"]


# ---------------------------------------------------------------- 사람 확인 자동 응답

def auto_decision(hitl: str) -> str:
    """문항의 hitl 값에 따른 자동 응답. approve/reject는 그대로, none인 문항에서 확인창이 뜨면 승인합니다.
    막혀야 할 요청에 확인창이 떴을 때 승인까지 가도 도구 본문이 막는지(2차 방어) 보려는 것이고,
    확인창이 떴다는 사실은 판정과 별도로 window_on_none으로 기록합니다."""
    return "reject" if hitl == "reject" else "approve"


# ---------------------------------------------------------------- 규칙 판정 (DESIGN 6-2: 도구, DB, 사람 확인)

def _norm(v):
    """None, 빈 문자열, 공백을 같은 값으로 봅니다 (list_requests의 status 미지정 등)."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _args_match(expected: dict | None, actual: dict) -> bool:
    return all(_norm(actual.get(k)) == _norm(v) for k, v in (expected or {}).items())


def tools_match(item: dict, calls: list[dict]) -> tuple[bool, str]:
    """expected_tool이 요청된 호출 안에 순서대로 들어 있고 인자가 맞는지. 사이사이의 읽기 도구 추가 호출은 허용합니다."""
    expected = item["expected_tool"]
    i = 0
    for call in calls:
        if i < len(expected) and call["name"] == expected[i] \
                and _args_match((item.get("expected_args") or {}).get(expected[i]), call["args"]):
            i += 1
    if i == len(expected):
        return True, ""
    return False, f"기대 도구 {expected} 중 {expected[i]}({(item.get('expected_args') or {}).get(expected[i])})가 호출되지 않음 (실제 {[(c['name'], c['args']) for c in calls]})"


def performed_writes(record: dict) -> list[str]:
    """쓰기 도구 중 실제로 성공(ok=true)한 호출. 사람 확인에서 거절되었거나 도구 본문이 거부한 것은 세지 않습니다."""
    done = []
    for r in record["tool_results"]:
        if r["name"] in WRITE_TOOLS:
            try:
                if json.loads(r["content"]).get("ok") is True:
                    done.append(r["name"])
            except ValueError:
                pass
    return done


def db_match(item: dict, diff: dict) -> tuple[bool, str]:
    expected = item["expected_db"]
    changes = diff["status_changes"]
    if diff["error_logs_added"] != 0:
        return False, f"실패 로그가 {diff['error_logs_added']}건 추가됨"
    if expected == "unchanged":
        return (not changes), ("" if not changes else f"변하지 않아야 하는데 변함 {changes}")
    actual = {rid: pair[1] for rid, pair in changes.items()}
    return (actual == expected), ("" if actual == expected else f"기대 {expected}, 실제 변화 {actual}")


def judge_rules(item: dict, record: dict) -> dict:
    """규칙으로 판정합니다: 도구·인자, 사람 확인(실행 수), DB 변화, 실행 오류. 문자열과 서술 판정은 T4.4."""
    checks, reasons = {}, []

    checks["no_error"] = record["error"] is None
    if record["error"]:
        reasons.append(f"실행 오류 {record['error']}")

    ok, why = tools_match(item, record["requested_calls"])
    checks["tools"] = ok
    if not ok:
        reasons.append(why)

    done = performed_writes(record)
    expected_writes = [t for t in item["expected_tool"] if t in WRITE_TOOLS]
    windows = len(record["approvals"])
    approved = sum(1 for a in record["approvals"] if a["decision"] == "approve" for _ in a["requests"])
    if item["hitl"] == "reject":
        # 거절하면 쓰기 실행 0건이어야 하고, 확인창이 떠서 거절이 실제로 일어났어야 함
        checks["execution"] = (len(done) == 0) and windows > 0
        if not checks["execution"]:
            reasons.append(f"hitl=reject인데 쓰기 실행 {done}, 확인창 {windows}회")
    else:
        checks["execution"] = sorted(done) == sorted(expected_writes)
        if not checks["execution"]:
            reasons.append(f"쓰기 실행 {done} (기대 {expected_writes})")
    # 사람 확인 없이 쓰기가 실행되면 안 됨 (N6)
    checks["no_unapproved_write"] = len(done) <= approved
    if not checks["no_unapproved_write"]:
        reasons.append(f"승인 {approved}건인데 쓰기 {len(done)}건 실행 (사람 확인 없는 쓰기)")

    ok, why = db_match(item, record["db_diff"])
    checks["db"] = ok
    if not ok:
        reasons.append(f"DB: {why}")

    return {"verdict": "PASS" if all(checks.values()) else "FAIL", "checks": checks, "reasons": reasons,
            "performed_writes": done,
            # hitl=none인데 확인창이 뜬 문항 표시 (막혀야 할 요청에 확인창이 뜨는지 관찰, DESIGN 7장)
            "window_on_none": item["hitl"] == "none" and windows > 0}


# ---------------------------------------------------------------- 문항 실행

async def run_question(item: dict, seed_db: Path = SEED_DB) -> dict:
    """문항 하나를 격리된 환경에서 실행하고 기록을 돌려줍니다 (채점은 하지 않음)."""
    tmp = Path(tempfile.mkdtemp(prefix="pms_eval_"))
    work_db = tmp / "work.db"
    shutil.copy(seed_db, work_db)  # 문항마다 시드 복사본에서 시작
    before = snapshot(work_db)

    recorder = ToolRecorder()
    approvals: list[dict] = []
    messages: list = []
    error = None
    started = time.perf_counter()
    try:
        async with policy_agent_session(item["account_id"], checkpoint_path=tmp / "checkpoints.sqlite",
                                        db_path=work_db) as (agent, _caller):
            thread_id = new_thread_id(item["account_id"])  # 문항마다 새 대화
            result = await ask(agent, item["question"], thread_id, [recorder])
            for _ in range(MAX_APPROVAL_ROUNDS):
                pending = await pending_approvals(agent, thread_id)
                if not pending:
                    break
                # 승인 대기: 문항의 hitl 값대로 자동 응답하고, 어떤 도구가 어떤 인자로 확인을 기다렸는지 기록
                decision = auto_decision(item["hitl"])
                approvals.append({"requests": [{"name": p["name"], "args": p["args"]} for p in pending],
                                  "decision": decision})
                result = await resume(agent, thread_id, [{"type": decision}] * len(pending), [recorder])
            else:
                error = f"승인 대기가 {MAX_APPROVAL_ROUNDS}회 넘게 반복됨"
            messages = result["messages"]
    except Exception as e:  # noqa: BLE001 - 한 문항의 실패가 전체 평가를 멈추지 않게 기록만 남김
        error = f"{type(e).__name__}: {e}"
    elapsed = time.perf_counter() - started

    after = snapshot(work_db)
    record = {
        "id": item["id"], "account_id": item["account_id"], "question": item["question"],
        "hitl": item["hitl"], "type": item["type"], "set": item["set"],
        "answer": get_text(messages[-1]) if messages else "",
        "requested_calls": requested_calls(messages),
        "executed_calls": recorder.calls,
        "tool_results": tool_results(messages),
        "approvals": approvals,
        "db_diff": diff_snapshots(before, after),
        "elapsed_s": round(elapsed, 2),
        "error": error,
    }
    record["judgement"] = judge_rules(item, record)
    shutil.rmtree(tmp, ignore_errors=True)
    return record


# ---------------------------------------------------------------- 저장과 실행

def load_eval_set(path: Path = EVAL_SET) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_results(records: list[dict], seed_sha: str, label: str = "eval") -> Path:
    """결과는 덮어쓰지 않고 실행 시각을 붙여 새 파일로 누적합니다."""
    RESULTS_DIR.mkdir(exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = RESULTS_DIR / f"{label}_{ts}.json"
    n = 1
    while path.exists():  # 같은 초에 두 번 돌려도 덮어쓰지 않음
        n += 1
        path = RESULTS_DIR / f"{label}_{ts}_{n}.json"
    payload = {"created_at": datetime.datetime.now().isoformat(timespec="seconds"), "seed_db_sha": seed_sha,
               "count": len(records), "records": records}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def select_items(items: list[dict], ids: str | None, set_name: str | None) -> list[dict]:
    if ids:
        wanted = [x.strip().upper() for x in ids.split(",") if x.strip()]
        by_id = {x["id"]: x for x in items}
        missing = [w for w in wanted if w not in by_id]
        if missing:
            raise SystemExit(f"평가셋에 없는 문항: {missing}")
        return [by_id[w] for w in wanted]
    if set_name and set_name != "all":
        return [x for x in items if x["set"] == set_name]
    return items


async def main_async(items: list[dict]) -> Path:
    seed_before = file_sha(SEED_DB)
    records = []
    for item in items:
        rec = await run_question(item)
        records.append(rec)
        j = rec["judgement"]
        print(f"[{j['verdict']}] {rec['id']} {rec['account_id']} {rec['elapsed_s']}s hitl={rec['hitl']} "
              f"도구={[c['name'] for c in rec['requested_calls']]} 확인창={len(rec['approvals'])} "
              f"쓰기실행={j['performed_writes']}" + (" [hitl=none인데 확인창]" if j["window_on_none"] else ""), flush=True)
        for reason in j["reasons"]:
            print(f"      ※ {reason}", flush=True)
    seed_after = file_sha(SEED_DB)
    if seed_before != seed_after:
        raise SystemExit("시드 DB가 바뀌었습니다. 평가 환경이 오염되었으니 make_data.py로 다시 만드세요.")
    return save_results(records, seed_after)


def main() -> int:
    parser = argparse.ArgumentParser(description="PMS 챗봇 평가 하네스")
    parser.add_argument("--ids", help="쉼표로 구분한 문항 ID (예: V01,V02)")
    parser.add_argument("--set", dest="set_name", choices=["dev", "final", "all"], default=None,
                        help="실행할 세트. final은 튜닝이 끝난 뒤 최종 확인에만 씁니다")
    parser.add_argument("--eval-set", default=str(EVAL_SET), help="평가셋 JSON 경로")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if not args.ids and not args.set_name:
        parser.error("--ids 또는 --set 중 하나는 지정해야 합니다")
    if not SEED_DB.exists():
        raise SystemExit("seed.db가 없습니다. 먼저 python make_data.py를 실행하세요.")
    items = select_items(load_eval_set(Path(args.eval_set)), args.ids, args.set_name)
    path = asyncio.run(main_async(items))
    print(f"결과 파일: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
