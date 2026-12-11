# chat.py - PMS 챗봇 터미널 CLI (한 번에 한 질문, 쓰기 도구는 실행 전에 승인/거절을 입력받음)
# 실행: 프로젝트 루트에서  python src/chat.py --account user01   (--single: 단일 policy_agent, --no-guard: 입력 가드 끔, --trace: 실행 추적)
#   질문은 먼저 입력 가드(guards.py)를 거치고, 통과하면 Supervisor가 담당 에이전트(policy/ops/jira/docs/general)에 맡깁니다.
#   개발 단계에서는 로그인 대신 --account로 계정 ID를 지정하고, 역할은 계정 테이블로 판정됩니다.
import argparse
import asyncio
import contextlib
import sys
import time

import pms_core as core
from agent_base import ROLE_NAMES, ask, get_text, new_thread_id, pending_approvals, policy_agent_session, resume
from guards import llm_stage, rule_stage
from tracing import FileTracer, trace_guard
from agent import final_answer, supervisor_session


def read_decision() -> dict:
    """승인(y)/거절(n)을 입력받습니다. 그 밖의 입력은 다시 묻고, 입력이 끊기면(EOF) 안전하게 거절합니다."""
    while True:
        try:
            answer = input("승인하시겠습니까? (y=승인 / n=거절)> ").strip().lower()
        except EOFError:
            print("\n입력이 없어 거절로 처리합니다.")
            return {"type": "reject"}
        if answer == "y":
            return {"type": "approve"}
        if answer == "n":
            return {"type": "reject"}
        print("y 또는 n으로 입력해 주세요.")


async def converse(agent, question: str, thread_id: str, callbacks):
    """질문 하나를 보냅니다. 쓰기 도구에서 멈추면 승인 대기 상태로 돌아오고, 확인 입력은 run()이 가드 통과를 확인한 뒤 받습니다."""
    return await ask(agent, question, thread_id, callbacks)


async def run(account_id: str, question: str, single: bool = False, use_guard: bool = True, trace: bool = False) -> None:
    started = time.perf_counter()
    thread_id = new_thread_id(account_id)  # 실행마다 새 대화
    tracer = FileTracer(account_id, thread_id) if trace else None
    callbacks = [tracer] if tracer else None

    def blocked(guard: dict) -> None:
        print(guard["message"])
        if tracer:
            trace_guard(account_id, thread_id, guard)
            tracer.end_question(time.perf_counter() - started, blocked=True)

    if use_guard:
        guard = rule_stage(question, account_id)   # 규칙에서 막히면 모델도 MCP 서버도 부르지 않고 끝냄
        if guard:
            return blocked(guard)
    open_session = policy_agent_session if single else supervisor_session
    async with open_session(account_id) as (agent, _caller):
        # LLM 가드(약 3초)는 에이전트 실행과 동시에 돌리고, 막히면 에이전트 작업을 취소합니다.
        guard_task = asyncio.create_task(asyncio.to_thread(llm_stage, question, account_id)) if use_guard else None
        agent_task = asyncio.create_task(converse(agent, question, thread_id, callbacks))
        if guard_task is not None:
            guard = await guard_task
            if guard["blocked"]:
                agent_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await agent_task
                return blocked(guard)
        result = await agent_task
        # 쓰기 도구에서 멈추면(가드 통과 뒤) 확인 문구를 보여 주고 결정을 받아 재개
        while pending := await pending_approvals(agent, thread_id):
            decisions = []
            for req in pending:
                print("\n[확인 필요]")
                print(req["description"])
                decisions.append(read_decision())
            result = await resume(agent, thread_id, decisions, callbacks)
        print(final_answer(result["messages"]))
        if tracer:
            tracer.end_question(time.perf_counter() - started)


def main() -> int:
    parser = argparse.ArgumentParser(description="PMS 챗봇 (개발용 CLI)")
    parser.add_argument("--account", required=True, help="질문하는 계정 ID (예: user01, op01, sys01)")
    parser.add_argument("--single", action="store_true", help="Supervisor 대신 단일 policy_agent 사용 (비교용)")
    parser.add_argument("--no-guard", action="store_true", help="입력 가드를 끔 (개발 확인용)")
    parser.add_argument("--trace", action="store_true", help="실행 추적을 runtime/traces/trace_<날짜>.jsonl에 남김")
    args = parser.parse_args()

    # 한글 입출력: 출력은 항상 UTF-8, 파이프로 들어오는 입력도 UTF-8로 읽습니다
    sys.stdout.reconfigure(encoding="utf-8")
    if not sys.stdin.isatty():
        sys.stdin.reconfigure(encoding="utf-8")

    try:
        caller = core.resolve_role(args.account)
        print(f"[계정 {caller.account_id} / 역할 {caller.role} ({ROLE_NAMES[caller.role]})]")
        # 질문은 MCP 서버를 띄우기 전에 받습니다 (입력이 없으면 서버를 띄우지 않고 끝냄)
        question = input("질문> ").strip()
        if not question:
            print("질문이 비어 있습니다.")
            return 1
        asyncio.run(run(caller.account_id, question, args.single, not args.no_guard, args.trace))
        return 0
    except (EOFError, KeyboardInterrupt):
        print("\n입력이 없어 종료합니다.")
        return 1
    except Exception as e:  # noqa: BLE001 - CLI 최상위: 원인을 한 줄로 보여 주고 실패 코드로 종료
        print(f"오류: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
