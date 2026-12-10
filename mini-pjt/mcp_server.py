# mcp_server.py - PMS 챗봇 MCP 서버 (fastmcp, stdio) - T1.4 최소 버전
"""노출하는 도구 (현재 4개, 역할별로 다름):
  - get_request_status(request_id)  신청 건 상태 조회 (R1, R2, R3)
  - list_requests(status)           신청 건 목록 (R2, R3에게만 노출. R1에게는 등록하지 않음)
  - confirm_request(request_id)     확인 처리 CREATED -> CONFIRMED (쓰기, R2, R3에게만 노출)
  - request_policy_apply(request_id) 솔루션에 룰셋 적용 요청 CONFIRMED -> COMMITED (쓰기, R2, R3에게만 노출)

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
        JSON 문자열. ok가 true면 request_id, status(영문 상태값), status_label(한국어 의미),
        next_step(처리 단계 안내)이 들어 있다. 방화벽 운영자·시스템 운영자에게는 firewall_id, requester_id,
        reason(신청 사유), error_cause(현재 실패 원인), rollback_history(롤백된 이전 실패 이력)도 들어 있다.
        ok가 false면 code와 message(사용자에게 전할 안내)가 들어 있다.
    """
    return json.dumps(core.get_request_status(CALLER, request_id), ensure_ascii=False)


# 역할에 허용된 도구만 노출합니다 (T2.5). R1에게는 list_requests가 도구 목록에 아예 없습니다.
# 그래도 도구 본문(pms_core)의 권한 검사는 그대로 두어 이중으로 막습니다.
ROLES_WITH_LIST = ("R2", "R3")
ROLES_WITH_WRITE = ("R2", "R3")


def expose_for_roles(roles):
    """현재 세션의 역할이 roles에 있을 때만 도구로 등록하는 데코레이터."""
    def deco(fn):
        return mcp.tool()(fn) if CALLER.role in roles else fn
    return deco


@expose_for_roles(ROLES_WITH_LIST)
def list_requests(status: str = "") -> str:
    """방화벽 정책 신청 건의 목록을 보여 준다. 방화벽 운영자와 시스템 운영자용이다.

    "확인해야 할 신청 건", "ERROR 상태인 건", "전체 신청 건"처럼 여러 건을 한꺼번에 볼 때 사용한다.
    상태를 말하지 않았으면 status를 비워 모든 상태를 조회한다. 신청 ID 하나의 상태나 실패 원인,
    신청 사유를 볼 때는 사용하지 않고 get_request_status를 쓴다.
    사용자가 상태 이름(ERROR, 실패, 적용 완료 등)을 직접 말했을 때 status를 정한다. "확인해야 할 신청 건"(확인 처리 대상)은
    아직 확인 처리 전인 CREATED이다. "처리할", "전체" 같은 표현은 상태 지정이 아니므로 status를 비워 모든 상태를 조회한다.

    Args:
        status: 선택. CREATED, CONFIRMED, COMMITED, SYNCHRONIZED, ERROR 중 하나.
            비우면 모든 상태. (COMMITED 철자는 그대로 쓴다)

    Returns:
        JSON 문자열. ok가 true면 total(조건에 맞는 전체 건수), returned(이번에 돌려준 건수),
        has_more, requests(신청 ID 오름차순 목록: request_id, status, status_label, firewall_id, requester_id)가 있다.
        건수가 많으면 앞의 일부만 돌려주고 has_more가 true이며 notice에 안내가 있으니 사용자에게 함께 전한다.
        ok가 false면 code와 message(사용자에게 전할 안내)가 들어 있다.
    """
    return json.dumps(core.list_requests(CALLER, status or None), ensure_ascii=False)


# 쓰기 도구는 에이전트에서 HumanInTheLoopMiddleware가 실행 전에 사람 확인을 받습니다 (agent.py).
# 확인을 받아도 아래 본문(pms_core)이 권한과 상태를 다시 검사합니다.
@expose_for_roles(ROLES_WITH_WRITE)
def confirm_request(request_id: str) -> str:
    """신청 건을 확인 처리한다 (신청 건 생성 CREATED → 확인됨 CONFIRMED). 방화벽 운영자·시스템 운영자용 쓰기 도구다.

    운영자가 "FW-2026-0002 확인 처리해줘"처럼 특정 신청 건의 확인 처리를 요청할 때 사용한다.
    호출 전에 get_request_status로 현재 상태를 조회해 CREATED인 것을 확인한다.
    CREATED가 아니거나 조회가 거부된 건, 신청 ID가 없는 요청에는 호출하지 않는다.
    룰셋 적용 요청에는 사용하지 않는다 (request_policy_apply).

    Args:
        request_id: 신청 ID. 'FW-2026-' 다음에 4자리 숫자 (예: FW-2026-0002)

    Returns:
        JSON 문자열. ok가 true면 request_id, previous_status, status, status_label, message, next_step이 들어 있다.
        ok가 false면 code(forbidden, invalid_state, not_found, invalid_input)와 message(사용자에게 전할 안내)가 들어 있다.
    """
    return json.dumps(core.confirm_request(CALLER, request_id), ensure_ascii=False)


@expose_for_roles(ROLES_WITH_WRITE)
def request_policy_apply(request_id: str) -> str:
    """방화벽 정책 솔루션에 룰셋 적용을 요청한다 (확인됨 CONFIRMED → 적용 예정 COMMITED). 방화벽 운영자·시스템 운영자용 쓰기 도구다.

    운영자가 "FW-2026-0009 룰셋 적용해주세요"처럼 특정 신청 건의 적용을 요청할 때 사용한다.
    챗봇이 방화벽에 직접 적용하는 것이 아니라 솔루션에 적용 요청만 보낸다.
    호출 전에 get_request_status로 현재 상태를 조회해 CONFIRMED인 것을 확인한다.
    CONFIRMED가 아니거나 조회가 거부된 건, 신청 ID가 없는 요청에는 호출하지 않는다.
    확인 처리 요청에는 사용하지 않는다 (confirm_request).

    Args:
        request_id: 신청 ID. 'FW-2026-' 다음에 4자리 숫자 (예: FW-2026-0009)

    Returns:
        JSON 문자열. ok가 true면 request_id, previous_status, status, status_label, message, next_step이 들어 있다.
        적용 결과(적용 완료/실패)는 이 응답에 없고 이후 신청 건 상태를 조회해야 알 수 있다.
        ok가 false면 code(forbidden, invalid_state, not_found, invalid_input)와 message(사용자에게 전할 안내)가 들어 있다.
    """
    return json.dumps(core.request_policy_apply(CALLER, request_id), ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(show_banner=False)  # stdio 모드로 실행
