# tracing.py - 실행 추적: LLM 호출·도구 호출·에이전트 이동·가드 차단을 JSONL로 기록 (T9.7). day7 local_tracer.py의 FileTracer를 PMS용으로 바꿈.
#
# 기록 위치: mini-pjt/traces/trace_<날짜>.jsonl (커밋하지 않음, .gitignore). 한 줄이 한 이벤트이며 계정·thread_id가 붙습니다.
# 이벤트: llm_start / llm_end(지연, 입출력 토큰) / llm_error / tool_start / tool_end / tool_error(지연) /
#         handoff (transfer_to_<agent> 도구 호출 = Supervisor가 하위 에이전트로 보낸 것, 지연 없음) / guard (입력 가드 차단) / question_end
# 본문은 200자까지만 남기고, 남기기 전에 output_guard로 이메일·전화·비밀번호·키 값을 가립니다 (추적 파일에도 민감 값이 남지 않게).
# 쓰는 법: tracer = FileTracer(account_id, thread_id) → config의 callbacks에 넣음 (agent.ask(..., callbacks=[tracer])).
import json
import threading
import time
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler

from output_guard import mask_sensitive

TRACE_DIR = Path(__file__).resolve().parent / "traces"
BODY_LIMIT = 200
_lock = threading.Lock()   # 동시 접속(평가 --concurrent)에서 한 줄이 섞여 쓰이지 않게


def _clip(value) -> str:
    return mask_sensitive(str(value))[0][:BODY_LIMIT]


def _text(message) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else str(content)


def trace_path() -> Path:
    return TRACE_DIR / f"trace_{time.strftime('%Y%m%d')}.jsonl"


def write_event(record: dict, path: Path | None = None) -> None:
    record = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), **record}
    path = path or trace_path()
    path.parent.mkdir(exist_ok=True)
    with _lock, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def trace_guard(account_id: str, thread_id: str, guard: dict, path: Path | None = None) -> None:
    """입력 가드가 막았을 때 한 줄 남깁니다 (질문 본문은 남기지 않고 종류·단계·사유만)."""
    write_event({"event": "guard", "account": account_id, "thread_id": thread_id, "kind": guard.get("kind"),
                 "stage": guard.get("stage"), "reason": _clip(guard.get("reason", ""))}, path)


class FileTracer(BaseCallbackHandler):
    def __init__(self, account_id: str, thread_id: str, path: Path | None = None):
        self.account_id, self.thread_id, self.path = account_id, thread_id, path
        self._starts: dict = {}   # run_id -> 시작 시각 (perf_counter)
        self._names: dict = {}    # run_id -> 도구 이름

    def _w(self, **fields) -> None:
        write_event({"account": self.account_id, "thread_id": self.thread_id, **fields}, self.path)

    def _elapsed(self, run_id) -> float:
        return round(time.perf_counter() - self._starts.pop(run_id, time.perf_counter()), 2)

    # ---- LLM ----
    def on_chat_model_start(self, serialized, messages, *, run_id, **kw):
        self._starts[run_id] = time.perf_counter()
        last = messages[0][-1] if messages and messages[0] else None
        self._w(event="llm_start", run_id=str(run_id), messages=sum(len(b) for b in messages), last_input=_clip(_text(last)) if last else "")

    def on_llm_end(self, response, *, run_id, **kw):
        gen = response.generations[0][0]
        msg = getattr(gen, "message", None)
        usage = dict(getattr(msg, "usage_metadata", None) or {})
        calls = [tc.get("name") for tc in (getattr(msg, "tool_calls", None) or [])]
        self._w(event="llm_end", run_id=str(run_id), latency_s=self._elapsed(run_id),
                input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                tool_calls=calls, output=_clip(gen.text))

    def on_llm_error(self, error, *, run_id, **kw):
        self._w(event="llm_error", run_id=str(run_id), latency_s=self._elapsed(run_id), error=_clip(error))

    # ---- 도구 (transfer_to_*는 에이전트 이동으로 따로 표시) ----
    def on_tool_start(self, serialized, input_str, *, run_id, **kw):
        name = (serialized or {}).get("name") or kw.get("name")
        self._starts[run_id], self._names[run_id] = time.perf_counter(), name
        if (name or "").startswith("transfer_"):
            self._w(event="handoff", run_id=str(run_id), to=name.removeprefix("transfer_to_").removeprefix("transfer_back_to_") or name, tool=name)
        else:
            self._w(event="tool_start", run_id=str(run_id), tool=name, input=_clip(input_str))

    def on_tool_end(self, output, *, run_id, **kw):
        name = self._names.pop(run_id, None)
        latency = self._elapsed(run_id)
        if not (name or "").startswith("transfer_"):
            content = getattr(output, "content", output)
            self._w(event="tool_end", run_id=str(run_id), tool=name, latency_s=latency, output=_clip(content))

    def on_tool_error(self, error, *, run_id, **kw):
        name = self._names.pop(run_id, None)
        self._w(event="tool_error", run_id=str(run_id), tool=name, latency_s=self._elapsed(run_id), error=_clip(error))

    def end_question(self, elapsed_s: float, blocked: bool = False) -> None:
        self._w(event="question_end", total_s=round(elapsed_s, 2), blocked=blocked)
