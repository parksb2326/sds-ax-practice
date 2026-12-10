# check_env.py - T1.1 환경 점검: 필요한 패키지 import와 Bedrock 호출 1회
# 실행: mini-pjt 폴더에서 python check_env.py (레포 루트 .venv 사용)
import importlib
import sys

from dotenv import load_dotenv

# Windows 콘솔(cp949)에서도 한글이 깨지지 않게 합니다
sys.stdout.reconfigure(encoding="utf-8")

load_dotenv()  # 레포 루트의 .env를 찾아 읽습니다 (내용은 출력하지 않음)

MODEL = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"

# 프로젝트에서 쓸 패키지와 모듈 (DESIGN 5-7 스택)
MODULES = [
    "dotenv",
    "boto3",
    "langchain",
    "langchain_core",
    "langchain_aws",
    "langgraph",
    "langgraph_supervisor",
    "langgraph.checkpoint.sqlite.aio",
    "langchain_mcp_adapters.client",
    "fastmcp",
    "mcp",
    "pydantic",
    "sqlite3",
]
# 사용할 핵심 심볼이 실제로 있는지도 확인합니다
SYMBOLS = [
    ("langchain.agents", "create_agent"),
    ("langchain.agents.middleware", "HumanInTheLoopMiddleware"),
    ("langchain.agents.middleware", "ToolCallLimitMiddleware"),
    ("langchain_aws", "ChatBedrockConverse"),
    ("langchain_mcp_adapters.client", "MultiServerMCPClient"),
    ("langgraph.checkpoint.sqlite.aio", "AsyncSqliteSaver"),
]


def get_text(message):
    """ChatBedrockConverse는 content를 블록 리스트로 주기도 하므로 텍스트만 모아 반환합니다."""
    content = message.content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content


def check_imports() -> bool:
    ok = True
    print(f"Python: {sys.version.split()[0]}")
    for name in MODULES:
        try:
            importlib.import_module(name)
            print(f"[OK] import {name}")
        except Exception as e:  # noqa: BLE001 - 점검 스크립트라 원인을 그대로 보여 줌
            ok = False
            print(f"[실패] import {name}: {type(e).__name__}: {e}")
    for mod, attr in SYMBOLS:
        try:
            getattr(importlib.import_module(mod), attr)
            print(f"[OK] {mod}.{attr}")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"[실패] {mod}.{attr}: {type(e).__name__}: {e}")
    return ok


def check_bedrock() -> bool:
    from langchain_aws import ChatBedrockConverse

    llm = ChatBedrockConverse(model=MODEL, region_name="us-east-1", temperature=0)
    try:
        reply = llm.invoke("PMS 챗봇 환경 점검입니다. 한 문장으로 짧게 인사해 주세요.")
    except Exception as e:  # noqa: BLE001
        print(f"[실패] Bedrock 호출: {type(e).__name__}: {e}")
        return False
    print(f"[OK] Bedrock 응답({MODEL}): {get_text(reply)}")
    return True


if __name__ == "__main__":
    imports_ok = check_imports()
    bedrock_ok = check_bedrock() if imports_ok else False
    print("결과:", "모두 통과" if imports_ok and bedrock_ok else "실패 항목이 있습니다")
    sys.exit(0 if imports_ok and bedrock_ok else 1)
