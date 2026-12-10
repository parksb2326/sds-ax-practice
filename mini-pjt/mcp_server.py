# mcp_server.py - PMS 챗봇 MCP 서버 (fastmcp, stdio) - T1.4 최소 버전
"""노출하는 도구 (현재 1개):
  - get_request_status(request_id)  신청 건 상태 조회

호출자 계정은 도구 인자가 아니라 서버를 띄울 때의 환경변수 PMS_ACCOUNT_ID로 받고,
서버가 시작할 때 역할(R1/R2/R3)을 판정합니다. LLM은 계정이나 역할을 정할 수 없습니다.
DB 경로는 환경변수 PMS_DB_PATH (없으면 firewall_dummy.db).
실제 DB 접근과 권한 검사는 pms_core.py가 하고, 여기는 그 결과를 JSON 문자열로 돌려주는 래퍼입니다.

실행: PMS_ACCOUNT_ID=user01 python mcp_server.py   (stdio 모드로 대기합니다)
주의: stdio는 표준 출력이 프로토콜 통로이므로 이 파일에서 print()를 쓰지 않습니다.
"""
import json
import os
import sys
import warnings

# 서버는 CLI 화면(stderr)에 시작 로그와 경고를 섞어 내보내지 않게 조용히 띄웁니다
os.environ.setdefault("FASTMCP_LOG_LEVEL", "WARNING")
# fastmcp가 쓰는 authlib은 import할 때 자기 경고를 "always"로 켜므로, 그 모듈을 먼저 불러온 뒤 무시 필터를 겁니다
from authlib.deprecate import AuthlibDeprecationWarning  # noqa: E402

warnings.filterwarnings("ignore", category=AuthlibDeprecationWarning)

from fastmcp import FastMCP  # noqa: E402  (위 환경변수와 경고 설정 뒤에 import)

import pms_core as core  # noqa: E402

account_id = os.environ.get("PMS_ACCOUNT_ID", "").strip()
if not account_id:
    sys.exit("환경변수 PMS_ACCOUNT_ID가 필요합니다. 예: PMS_ACCOUNT_ID=user01")

CALLER = core.resolve_role(account_id)

mcp = FastMCP("pms-chatbot")


@mcp.tool()
def get_request_status(request_id: str) -> str:
    """방화벽 정책 신청 건의 현재 상태를 신청 ID로 조회한다.

    사용자가 신청 ID(예: FW-2026-0001)를 말하며 정책 적용 여부나 진행 상태를 물을 때 사용한다.
    신청 ID가 없으면 호출하지 말고 사용자에게 신청 ID를 먼저 물어본다.
    신청 건 목록 조회에는 사용하지 않는다.

    Args:
        request_id: 신청 ID. 'FW-2026-' 다음에 4자리 숫자 (예: FW-2026-0001)

    Returns:
        JSON 문자열. ok가 true면 request_id, status(영문 상태값), status_label(한국어 의미)이 들어 있고,
        false면 code와 message(사용자에게 전할 안내)가 들어 있다.
    """
    return json.dumps(core.get_request_status(CALLER, request_id), ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(show_banner=False)  # stdio 모드로 실행
