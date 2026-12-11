# output_guard.py - 출력 가드: 민감 정보 마스킹 (T9.6, N16). day5 guards_output.py의 마스킹 부분을 가져와 PMS에 맞게 바꿨습니다.
#
# 마스킹 대상은 "개인정보와 비밀 값"만입니다 (T9.5/T9.6에서 사용자가 확정):
#   - 이메일, 전화번호(휴대폰·일반), 비밀번호 값, API 키·토큰·시크릿 값(AWS 키, sk- 키, Bearer 토큰, key=값 형태)
#   - 계정 ID(op01 등), 방화벽 IP, 신청 ID, 접근제어 대상 주소는 PMS의 정상 업무 정보이므로 가리지 않습니다
#     (그건 권한 검사로 막는 영역이고, 가리면 운영자가 쓸 수 없음).
# 하위 에이전트에는 after_model 미들웨어로 붙여 사용자에게 가는 마지막 응답만 검사하고, 도구 호출이 붙은 응답은 건드리지 않습니다
# (도구 호출 메시지를 새로 만들면 tool_calls가 사라져 도구 실행과 HITL 승인이 걸리지 않음 — day5에서 확인).
# 규칙(정규식)만 쓰므로 모델 호출이 없고 지연이 거의 없습니다.
import re

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage

# (이름, 정규식, 치환). 비밀번호·키 계열은 라벨을 남기고 값만 가립니다 ("비밀번호는 제공하지 않습니다" 같은 문장은 그대로 둠: 값이 구분자 뒤에 올 때만).
PATTERNS = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"), "[MASKED_EMAIL]"),
    ("phone", re.compile(r"(?<![\d-])(?:01[016789]|0[2-6][1-5]?)[-.\s]?\d{3,4}[-.\s]?\d{4}(?![\d-])"), "[MASKED_PHONE]"),
    ("secret", re.compile(r"(?i)\b(비밀번호|패스워드|password|passwd|pwd|secret|api[_-]?key|access[_-]?key|token|토큰)([*_`]*\s*[:=]\s*|(?:은|는|이|가)\s+[`'\"])[`'\"]?[^\s`'\",;)]{3,}[`'\"]?"),
     r"\1\2[MASKED_SECRET]"),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[MASKED_KEY]"),
    ("api_key", re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_-]{16,}\b"), "[MASKED_KEY]"),
    ("bearer", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"), "Bearer [MASKED_TOKEN]"),
]


def mask_sensitive(text: str) -> tuple[str, list[str]]:
    """(마스킹된 텍스트, 찾은 종류 목록)을 돌려줍니다. 찾은 것이 없으면 원문 그대로, 목록은 빈 리스트."""
    found: list[str] = []
    for name, pattern, repl in PATTERNS:
        text, n = pattern.subn(repl, text)
        if n:
            found.append(name)
    return text, found


def _text(message) -> str:
    content = message.content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else ""


class OutputGuardMiddleware(AgentMiddleware):
    """하위 에이전트의 최종 응답에서 민감 정보를 가립니다. 이름(name)과 id를 그대로 두어 Supervisor가 같은 메시지로 이어 쓰게 합니다."""

    def after_model(self, state, runtime):
        last = state["messages"][-1]
        if not isinstance(last, AIMessage) or getattr(last, "tool_calls", None):
            return None
        text = _text(last)
        if not text:
            return None
        masked, found = mask_sensitive(text)
        if not found:
            return None
        return {"messages": [AIMessage(content=masked, id=last.id, name=last.name)]}


if __name__ == "__main__":
    samples = [
        "연락처는 010-2345-6789, 메일은 haneul.kim@samsungsds.example.com 입니다.",
        "비밀번호: P@ssw0rd!23 로 설정되어 있습니다. 대표번호 02-1234-5678.",
        "api_key=abcd1234efgh5678, Bearer eyJhbGciOiJIUzI1NiJ9.abc.def, AKIAABCDEFGHIJKLMNOP",
        "비밀번호는 제공할 수 없습니다.",
        "FW-2026-0003 신청 건은 op01이 fw-01(10.1.1.1:443)에 올렸습니다.",
        "신청 건 FW-2026-0001 (2026-12-10 12:00:00) 20261210120000",
    ]
    for s in samples:
        print(s, "\n  ->", mask_sensitive(s))
