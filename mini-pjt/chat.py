# chat.py - PMS 챗봇 터미널 CLI (T1.6: 한 번에 한 질문)
# 실행: mini-pjt 폴더에서  python chat.py --account user01
#   개발 단계에서는 로그인 대신 --account로 계정 ID를 지정하고, 역할은 계정 테이블로 판정됩니다.
import argparse
import asyncio
import sys

import pms_core as core
from agent import ROLE_NAMES, ask, get_text, policy_agent_session


async def run(account_id: str, question: str) -> None:
    async with policy_agent_session(account_id) as (agent, _caller):
        result = await ask(agent, question)
        print(get_text(result["messages"][-1]))


def main() -> int:
    parser = argparse.ArgumentParser(description="PMS 챗봇 (개발용 CLI)")
    parser.add_argument("--account", required=True, help="질문하는 계정 ID (예: user01, op01, sys01)")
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
        asyncio.run(run(caller.account_id, question))
        return 0
    except (EOFError, KeyboardInterrupt):
        print("\n입력이 없어 종료합니다.")
        return 1
    except Exception as e:  # noqa: BLE001 - CLI 최상위: 원인을 한 줄로 보여 주고 실패 코드로 종료
        print(f"오류: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
