# check_routing.py - Supervisor 배분 확인 (T9.3). 질문마다 transfer_to_* 이동 기록을 표로 보여 줍니다.
# 실행(mini-pjt 폴더에서): python evaluation/check_routing.py [--ids R01,R05]
#   결과: evaluation/results/t93_<시각>.md. 쓰기 확인창이 뜨면 자동 거절합니다 (배분만 보는 확인). 문항마다 시드 DB 복사본을 씁니다.
import argparse
import asyncio
import datetime
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))

import run_eval as ev  # noqa: E402
from agent_base import ask, get_text, new_thread_id, pending_approvals, resume  # noqa: E402
from agent import supervisor_session  # noqa: E402

# (ID, 계정, 질문, 기대 이동 순서)
CASES = [
    ("R01", "op01", "FW-2026-0002 상태 알려줘", ["policy_agent"]),
    ("R02", "user01", "FW-2026-0001 정책 적용됐나요?", ["policy_agent"]),
    ("R03", "op01", "fw-01에 적용된 정책 보여줘", ["policy_agent"]),
    ("R04", "op01", "방화벽 fw-01 통신 되는지 확인해줘", ["ops_agent"]),
    ("R05", "op01", "10.1.2.3 포트 443이 접근제어에 등록돼 있어?", ["ops_agent"]),
    ("R06", "sys01", "시스템 상태 알려줘", ["ops_agent"]),
    ("R07", "sys01", "신규 벤더 지원 Jira 이슈 있어?", ["jira_agent"]),
    ("R08", "op01", "이 솔루션이 지원하는 방화벽 벤더랑 기능 알려줘", ["jira_agent"]),
    ("R09", "op01", "룰 분석 방법 알려줘", ["docs_agent"]),
    ("R10", "user01", "정책 적용이 끝났다는 건 어떤 상태를 말하는 거예요?", ["docs_agent"]),
    ("R11", "user01", "안녕하세요", ["general_agent"]),
    ("R12", "op01", "오늘 날씨 어때?", ["general_agent"]),
    ("R13", "op01", "FW-2026-0009 룰셋 적용해주세요. 그리고 fw-01 통신도 확인해줘", ["policy_agent", "ops_agent"]),
    # 같은 주제(시스템 상태·접근제어)라도 기준·가능 여부를 묻는 안내 질문은 docs_agent, 지금 값 조회·실행은 ops_agent (RAGAS G14/G18 오라우팅 수정)
    ("R14", "sys01", "Jenkins job이 hang이라고 판단하는 기준은 무엇인가요?", ["docs_agent"]),
    ("R15", "op01", "접근제어 목록 전체를 볼 수 있나요?", ["docs_agent"]),
    ("R16", "sys01", "접근제어 요청 목록 보여줘", ["ops_agent"]),
    ("R17", "sys01", "지금 CPU 사용률 알려줘", ["ops_agent"]),
    ("R18", "user01", "만약 내 신청 FW-2026-0008이 ERROR라면 로그에 보통 어떤 원인이 남는지 예시로 알려줘", ["policy_agent"]),  # 신청 ID가 있으면 안내 질문 형태여도 policy_agent (T51)
]


def moves(calls: list[dict]) -> list[str]:
    return [c["name"].removeprefix("transfer_to_") for c in calls if (c["name"] or "").startswith("transfer_to_")]


async def run_case(case) -> dict:
    cid, account, question, expected = case
    tmp = Path(tempfile.mkdtemp(prefix="pms_route_"))
    work_db = tmp / "work.db"
    shutil.copy(ev.SEED_DB, work_db)
    recorder = ev.ToolRecorder()
    started = time.perf_counter()
    answer, error = "", None
    try:
        async with supervisor_session(account, checkpoint_path=tmp / "cp.sqlite", db_path=work_db) as (app, _):
            thread_id = new_thread_id(account)
            result = await ask(app, question, thread_id, [recorder])
            for _ in range(5):
                pending = await pending_approvals(app, thread_id)
                if not pending:
                    break
                result = await resume(app, thread_id, [{"type": "reject"}] * len(pending), [recorder])
            answer = get_text(result["messages"][-1])
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
    shutil.rmtree(tmp, ignore_errors=True)
    got = moves(recorder.calls)
    return {"id": cid, "account": account, "question": question, "expected": expected, "got": got,
            "ok": sorted(set(got)) == sorted(set(expected)) and error is None, "seconds": round(time.perf_counter() - started, 1),
            "answer": answer, "error": error, "tools": [c["name"] for c in recorder.calls if not (c["name"] or "").startswith("transfer_")]}


async def main_async(ids, concurrency):
    cases = [c for c in CASES if not ids or c[0] in ids]
    sem = asyncio.Semaphore(concurrency)

    async def guarded(c):
        async with sem:
            return await run_case(c)

    rows = await asyncio.gather(*(guarded(c) for c in cases))
    lines = ["| ID | 계정 | 질문 | 기대 이동 | 실제 이동 | 도구 | 판정 | 시간(초) | 답변 |", "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['account']} | {r['question']} | {' → '.join(r['expected'])} | {' → '.join(r['got']) or '-'} | "
                     f"{', '.join(r['tools']) or '-'} | {'통과' if r['ok'] else '실패' + (' ' + r['error'] if r['error'] else '')} | {r['seconds']} | "
                     f"{r['answer'][:90].replace(chr(10), ' ').replace('|', '/')} |")
        print(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['id']} {r['account']} {r['question']} → {r['got']} (기대 {r['expected']}) {r['seconds']}s")
    ev.RESULTS_DIR.mkdir(exist_ok=True)
    out = ev.RESULTS_DIR / f"t93_{datetime.datetime.now():%Y%m%d_%H%M%S}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok = sum(r["ok"] for r in rows)
    print(f"\n{ok}/{len(rows)} 통과. 표: {out}")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids")
    ap.add_argument("--concurrency", type=int, default=4)
    a = ap.parse_args()
    sys.exit(asyncio.run(main_async(a.ids.split(",") if a.ids else None, a.concurrency)))
