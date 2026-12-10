# agent.py - policy_agent 조립 (T1.5 최소 버전: 미들웨어와 체크포인터 없음)
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_aws import ChatBedrockConverse
from langchain_core.messages import HumanMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

import pms_core as core

load_dotenv()  # 레포 루트의 .env (내용은 출력하지 않음)

MODEL = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
SERVER_PATH = Path(__file__).resolve().parent / "mcp_server.py"

ROLE_NAMES = {
    "R1": "방화벽 정책 오픈 신청자",
    "R2": "방화벽 운영자",
    "R3": "시스템 운영자",
}


def get_text(message) -> str:
    """ChatBedrockConverse는 content를 블록 리스트로 주기도 하므로 텍스트만 모아 반환합니다."""
    content = message.content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content


def build_system_prompt(caller: core.Caller) -> str:
    """시스템 프롬프트. 역할은 응대용으로만 알려 주며, 권한 판단은 도구(서버)가 합니다."""
    status_lines = "\n".join(f"- {k}: {v}" for k, v in core.STATUS_LABELS.items())
    return f"""너는 방화벽 정책 솔루션(PMS)의 챗봇이다. 한국어로 짧고 정확하게 답한다.

[현재 사용자]
- 계정: {caller.account_id}
- 역할: {caller.role} ({ROLE_NAMES[caller.role]})

[현재 할 수 있는 일]
- 신청 ID로 신청 건의 상태를 조회하는 것(get_request_status)뿐이다. 그 밖의 요청은 아직 지원하지 않는다고 안내한다.

[신청 건 상태]
{status_lines}

[규칙]
- 신청 건 상태 질문에는 get_request_status로 조회한 결과에 근거해서만 답한다.
- 사용자가 신청 ID를 말하지 않았으면 도구를 호출하지 말고 신청 ID를 먼저 물어본다.
- 도구 결과의 ok가 false이면 message를 근거로 안내하고, 도구 결과에 없는 내용은 추측해서 말하지 않는다.
"""


def create_policy_agent(tools, caller: core.Caller):
    llm = ChatBedrockConverse(model=MODEL, region_name="us-east-1", temperature=0)
    return create_agent(
        model=llm,
        tools=tools,
        system_prompt=build_system_prompt(caller),
        name="policy_agent",
    )


@asynccontextmanager
async def policy_agent_session(account_id: str):
    """계정 하나의 세션: MCP 서버를 한 번만 띄우고 policy_agent를 만들어 돌려줍니다.
    `async with policy_agent_session("user01") as (agent, caller):` 안에서 질문하고,
    블록을 나가면 서버 프로세스가 정리됩니다."""
    caller = core.resolve_role(account_id)  # 프롬프트 안내용. 권한 판단은 서버가 따로 함

    # stdio 서버는 부모 환경변수를 전부 물려받지 않으므로 필요한 값을 명시해서 넘깁니다
    env = {"PMS_ACCOUNT_ID": caller.account_id}
    if "PMS_DB_PATH" in os.environ:
        env["PMS_DB_PATH"] = os.environ["PMS_DB_PATH"]

    client = MultiServerMCPClient({
        "pms": {
            "command": sys.executable,
            "args": [str(SERVER_PATH)],
            "transport": "stdio",
            "env": env,
        }
    })
    # 세션을 열어 둔 채 쓰면 서버가 1번만 뜬다 (client.get_tools()는 호출마다 서버를 새로 띄움)
    async with client.session("pms") as session:
        tools = await load_mcp_tools(session)
        yield create_policy_agent(tools, caller), caller


async def ask(agent, question: str) -> dict:
    """질문 하나를 보내고 전체 결과(messages 포함)를 돌려줍니다."""
    return await agent.ainvoke({"messages": [HumanMessage(question)]})
