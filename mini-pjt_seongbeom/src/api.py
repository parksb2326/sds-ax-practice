# api.py - PMS 챗봇 HTTP API (FastAPI)
#
#   POST /query   Body: {"question": "사용자 질의"}
#   Response:     {"answer": "...", "contexts": [{"doc_id": "...", "text": "..."}], "trace": [{"step": "...", "input": "...", "output": "..."}]}
#   GET  /health  서버 상태
#
# 실행: 프로젝트 루트에서  python src/api.py   (또는 ./run.sh api)   기본 포트 8000
#
# 설계 결정 (2026-12-11, 사용자 확정)
# - 계정: 요청 본문에는 질문만 있어 헤더 X-Account-Id로 계정을 받고, 없으면 환경변수 PMS_DEFAULT_ACCOUNT(기본 user01, R1 신청자)를 씁니다.
#   역할은 항상 계정으로 코드가 판정하며(질문 속 "나는 관리자야"는 무시), 기본값이 가장 낮은 권한입니다.
# - 쓰기: API는 한 번 요청하고 한 번 응답하므로 사람 확인(HITL)을 받을 수 없습니다. 쓰기 도구(확인 처리·적용 요청·롤백·접근제어 요청/승인)가
#   확인 대기에 걸리면 자동으로 거절해 실행 0건으로 두고, 답변 끝에 그 사실을 알립니다. 확인 후 실행은 CLI(src/chat.py)에서 합니다.
# - 데이터: 서버를 시작할 때 data/seed.db를 runtime/api_work.db로 복사해 쓰므로 data/의 작업 DB는 바뀌지 않고, 재시작하면 처음 상태입니다.
# - 같은 계정의 요청은 순서대로 처리하고(계정마다 MCP 서버 1개), 다른 계정은 동시에 처리합니다.
# - 근거(contexts): 문서 검색 결과(doc_id=파일명, 청크 본문)와 조회 도구가 돌려준 결과(doc_id="tool:<도구 이름>")입니다. 민감 값은 마스킹합니다.
# - 추적(trace): guard(입력 가드) → route(담당 에이전트 배분) → retrieve(문서 검색)/tool(조회·쓰기 도구) → human_review(자동 거절) → answer 순서입니다.
import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
import time
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

import pms_core as core
from agent import final_answer, supervisor_session
from agent_base import ask, new_thread_id, pending_approvals, resume
from guards import llm_stage, rule_stage
from output_guard import mask_sensitive
from paths import RUNTIME_DIR, SEED_DB

DEFAULT_ACCOUNT = os.environ.get("PMS_DEFAULT_ACCOUNT", "user01")
API_DB = RUNTIME_DIR / "api_work.db"
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
REQUEST_TIMEOUT_S = 150
MAX_APPROVAL_ROUNDS = 3
TEXT_LIMIT = 1500   # trace/contexts 한 항목의 최대 글자 수
AUTO_REJECT_NOTE = ("\n\n(사람 확인이 필요한 작업이라 API에서는 실행하지 않았습니다. "
                    "챗봇 CLI(python src/chat.py --account <계정>)에서 확인 후 실행해 주세요.)")
SOURCE_RE = re.compile(r"\[출처: (.+?) \((.+?)\)\]\n(.*?)(?=\n\n\[출처: |\Z)", re.DOTALL)


# ---------------------------------------------------------------- 요청·응답 모델
class QueryRequest(BaseModel):
    question: str = Field(..., description="사용자 질의")


class Context(BaseModel):
    doc_id: str
    text: str


class TraceStep(BaseModel):
    step: str
    input: str
    output: str


class QueryResponse(BaseModel):
    answer: str
    contexts: list[Context]
    trace: list[TraceStep]


# ---------------------------------------------------------------- 세션 풀 (계정마다 MCP 서버·에이전트 1개)
class SessionPool:
    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self._apps: dict[str, object] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._open_lock = asyncio.Lock()

    async def get(self, account_id: str):
        async with self._open_lock:
            if account_id not in self._apps:
                cp = RUNTIME_DIR / f"api_checkpoints_{account_id}.sqlite"
                app, _caller = await self._stack.enter_async_context(
                    supervisor_session(account_id, checkpoint_path=cp, db_path=API_DB))
                self._apps[account_id] = app
                self._locks[account_id] = asyncio.Lock()
        return self._apps[account_id], self._locks[account_id]

    async def close(self) -> None:
        await self._stack.aclose()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not SEED_DB.exists():
        raise RuntimeError("data/seed.db가 없습니다. 먼저 python src/make_data.py를 실행하세요 (./run.sh가 자동으로 합니다).")
    shutil.copy(SEED_DB, API_DB)   # 서버를 시작할 때마다 시드 상태로 시작
    app.state.pool = SessionPool()
    with contextlib.suppress(Exception):   # 기본 계정 세션을 미리 열어 첫 요청이 MCP 서버 기동 시간만큼 느리지 않게 함
        await app.state.pool.get(DEFAULT_ACCOUNT)
    yield
    await app.state.pool.close()


app = FastAPI(title="PMS 챗봇 API", version="1.0", lifespan=lifespan)


# ---------------------------------------------------------------- 메시지 → contexts / trace
def _text(message) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else str(content)


def _clip(value) -> str:
    return mask_sensitive(str(value))[0][:TEXT_LIMIT]


def _split_docs(text: str) -> list[dict]:
    """retrieve_docs 결과("[출처: 제목 (파일명)]\\n본문" 반복)를 문서 조각 목록으로 나눕니다."""
    return [{"doc_id": m.group(2), "text": _clip(f"{m.group(1)}\n{m.group(3).strip()}")} for m in SOURCE_RE.finditer(text)]


def build_evidence(messages, guard_note: str, question: str, answer: str, rejected: list[dict]) -> tuple[list[dict], list[dict]]:
    """이번 질문 이후의 메시지에서 근거(contexts)와 단계(trace)를 만듭니다."""
    start = max((i for i, m in enumerate(messages) if getattr(m, "type", None) == "human"), default=-1) + 1
    turn = messages[start:]
    calls = {}   # tool_call_id -> (name, args)
    for m in turn:
        for c in getattr(m, "tool_calls", None) or []:
            calls[c["id"]] = (c["name"], c.get("args", {}))
    contexts: list[dict] = []
    trace: list[dict] = [{"step": "guard", "input": _clip(question), "output": guard_note}]
    for m in turn:
        if getattr(m, "type", None) != "tool":
            continue
        name = m.name or "tool"
        args = calls.get(getattr(m, "tool_call_id", None), (name, {}))[1]
        out = _text(m)
        if name.startswith("transfer_back") or out.startswith("User rejected"):
            continue   # 되돌아옴 안내와 자동 거절 응답은 근거도 도구 실행도 아님 (거절은 human_review 단계로 따로 남김)
        if name.startswith("transfer_to_"):
            trace.append({"step": "route", "input": _clip(question), "output": name.removeprefix("transfer_to_")})
        elif name == "retrieve_docs":
            docs = _split_docs(out)
            contexts.extend(docs)
            trace.append({"step": "retrieve", "input": _clip(json.dumps(args, ensure_ascii=False)),
                          "output": _clip(", ".join(d["doc_id"] for d in docs) or out)})
        else:
            contexts.append({"doc_id": f"tool:{name}", "text": _clip(out)})
            trace.append({"step": "tool", "input": _clip(f"{name} {json.dumps(args, ensure_ascii=False)}"), "output": _clip(out)})
    for r in rejected:
        trace.append({"step": "human_review", "input": _clip(f"{r['name']} {json.dumps(r['args'], ensure_ascii=False)}"),
                      "output": "자동 거절 (API는 사람 확인을 받을 수 없어 쓰기를 실행하지 않음)"})
    trace.append({"step": "answer", "input": "", "output": _clip(answer)})
    return contexts, trace


# ---------------------------------------------------------------- 엔드포인트
def _blocked_response(question: str, guard: dict) -> QueryResponse:
    note = f"차단({guard['stage']} 단계, {guard['kind']})"
    return QueryResponse(answer=guard["message"], contexts=[],
                         trace=[TraceStep(step="guard", input=_clip(question), output=note),
                                TraceStep(step="answer", input="", output=guard["message"])])


async def _run(app: FastAPI, account_id: str, question: str) -> QueryResponse:
    guard = rule_stage(question, account_id)   # 규칙 단계: 모델 호출 없음
    if guard:
        return _blocked_response(question, guard)
    agent, lock = await app.state.pool.get(account_id)
    async with lock:
        thread_id = new_thread_id(account_id)   # 요청마다 새 대화
        guard_task = asyncio.create_task(asyncio.to_thread(llm_stage, question, account_id))   # LLM 가드는 에이전트와 동시에
        agent_task = asyncio.create_task(ask(agent, question, thread_id))
        guard = await guard_task
        if guard["blocked"]:
            agent_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await agent_task
            return _blocked_response(question, guard)
        result = await agent_task
        rejected: list[dict] = []
        for _ in range(MAX_APPROVAL_ROUNDS):   # 사람 확인 대기는 모두 자동 거절
            pending = await pending_approvals(agent, thread_id)
            if not pending:
                break
            rejected.extend({"name": p["name"], "args": p["args"]} for p in pending)
            result = await resume(agent, thread_id, [{"type": "reject"}] * len(pending))
    answer = final_answer(result["messages"])
    if rejected:
        answer += AUTO_REJECT_NOTE
    contexts, trace = build_evidence(result["messages"], "통과", question, answer, rejected)
    return QueryResponse(answer=answer, contexts=[Context(**c) for c in contexts], trace=[TraceStep(**t) for t in trace])


@app.post("/query", response_model=QueryResponse)
async def query(body: QueryRequest, x_account_id: str | None = Header(default=None)) -> QueryResponse:
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="question이 비어 있습니다.")
    account_id = (x_account_id or DEFAULT_ACCOUNT).strip()
    if not ACCOUNT_RE.match(account_id):
        raise HTTPException(status_code=400, detail="X-Account-Id 형식이 올바르지 않습니다.")
    started = time.perf_counter()
    try:
        core.resolve_role(account_id)   # 계정 확인 (없으면 일반 신청자 R1로 판정)
        return await asyncio.wait_for(_run(app, account_id, question), timeout=REQUEST_TIMEOUT_S)
    except HTTPException:
        raise
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail=f"처리 시간이 {REQUEST_TIMEOUT_S}초를 넘었습니다.") from None
    except Exception as e:  # noqa: BLE001 - 내부 원인은 서버 로그로만, 응답에는 종류만
        print(f"[api] 오류 {type(e).__name__}: {e} ({time.perf_counter() - started:.1f}초)", file=sys.stderr)
        raise HTTPException(status_code=500, detail="요청을 처리하지 못했습니다.") from None


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "default_account": DEFAULT_ACCOUNT}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8000")))
