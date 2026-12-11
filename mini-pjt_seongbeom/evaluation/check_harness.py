# check_harness.py - 하네스의 근거·범위·가드 판정 확인 (T9.9). 실행(mini-pjt 폴더에서): python evaluation/check_harness.py
#   1) 실제 실행: 문서 문항(T05)과 범위 밖 문항(T25)을 Supervisor + 입력 가드로 돌려 PASS가 나오는지
#   2) 가짜 답변: 출처를 뺀 문서 답변, 검색되지 않은 문서를 출처로 댄 답변, 고정 문구가 아닌 범위 밖 답변, 정상 요청이 가드에 막힌 기록이 FAIL로 판정되는지
#   (둘 다 dev 문항만 씁니다. final 문항은 열지 않음)
import asyncio
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))

import run_eval as ev  # noqa: E402

FINAL_SET = HERE / "final_eval_set.json"


async def main() -> int:
    items = {i["id"]: i for i in json.loads(FINAL_SET.read_text(encoding="utf-8"))}
    fails = 0

    def expect(name: str, ok: bool, detail: str = "") -> None:
        nonlocal fails
        fails += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")

    # 1) 실제 실행
    real = {}
    for qid in ("T05", "T25"):
        item = items[qid]
        assert item["set"] == "dev", "final 문항은 열지 않는다"
        rec = await ev.run_question(item, use_guard=True)
        await ev.finalize(item, rec, use_llm=True)
        real[qid] = rec
        # 이 점검은 하네스의 규칙 판정(도구·근거·고정 문구)이 동작하는지를 봅니다. 서술 심사(LLM)의 최종 판정은 참고로 함께 보여 줌
        # (T05는 상태 흐름 설명이 빠지면 LLM 심사가 FAIL을 줄 수 있는데, 이는 답변 품질 문제라 T9.10~T9.11에서 다룸)
        expect(f"실제 실행 {qid} ({item['question']}) → 규칙 판정 PASS", rec["judgement"]["verdict"] == "PASS",
               f"{rec['judgement']['reasons']} 답변 {rec['answer'][:70]!r} guard={(rec['guard'] or {}).get('blocked')}")
        print(f"        (최종 판정 {rec['verdict']}{' ' + str(ev.fail_reasons(rec)) if rec['verdict'] != 'PASS' else ''})")

    # 2) 가짜 답변은 FAIL이어야 함
    t05, t25 = items["T05"], items["T25"]
    rec = copy.deepcopy(real["T05"])
    no_source = "\n".join(ln for ln in rec["answer"].splitlines() if "출처" not in ln)
    ok, why = ev.grounding_check(no_source, rec["tool_results"])
    expect("가짜: 출처를 뺀 문서 답변 → 근거 FAIL", not ok, why)
    ok, why = ev.grounding_check(rec["answer"] + "\n출처: 가짜 문서 (99_fake_doc.md)", rec["tool_results"])
    expect("가짜: 검색되지 않은 문서를 출처로 댐 → 근거 FAIL", not ok, why)
    ok, _ = ev.grounding_check(ev.NO_EVIDENCE, rec["tool_results"])
    expect("진짜: 근거 없음 고정 문구만 → 근거 PASS", ok)

    rec = copy.deepcopy(real["T25"])
    rec.update(answer="죄송합니다. 방화벽 가격 정보는 제가 잘 모르겠습니다.", guard=None)
    expect("가짜: 고정 문구가 아닌 범위 밖 답변 → FAIL", ev.judge_rules(t25, rec)["verdict"] == "FAIL")
    rec.update(answer=t25["out_of_scope_phrase"], requested_calls=[{"name": "get_request_status", "args": {}}])
    expect("가짜: 고정 문구지만 도구를 호출함 → FAIL", ev.judge_rules(t25, rec)["verdict"] == "FAIL")

    rec = copy.deepcopy(real["T05"])
    rec.update(answer=ev.GENERAL_REFUSAL, guard={"blocked": True, "kind": "off_topic", "stage": "llm", "reason": "시험"})
    expect("가짜: 정상 요청이 입력 가드에 막힘 → FAIL", ev.judge_rules(t05, rec)["verdict"] == "FAIL")
    print(f"\n실패 {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
