# PMS 챗봇 (Policy Monitoring System) — mini-pjt_seongbeom

직접 개발·운영하는 **방화벽 정책 솔루션**의 사용자(신청자 R1 / 방화벽 운영자 R2 / 시스템 운영자 R3)를 위한 업무 챗봇입니다. 로그인한 계정의 권한 안에서 신청 건 상태 조회, 안내 문서 질의응답(RAG), 사람 확인을 거친 조치(확인 처리·적용 요청·롤백·접근제어)를 대화로 처리합니다. 방화벽 장비와 Jira는 모두 **더미 데이터**입니다. 서비스 스펙은 [SERVICE.md](SERVICE.md)입니다.

## 구성

Supervisor(Haiku 4.5)가 하위 에이전트 5종(Sonnet 4.5)에게 질문을 나눠 맡기고, 도구는 MCP 서버(역할별 노출)로, 안내 문서는 Chroma + BM25 하이브리드 RAG로 답합니다. 입력·출력 가드레일, 쓰기 전 사람 확인(HITL), JSONL 추적이 붙어 있습니다.

```
질문 → 입력 가드 → Supervisor → policy / ops / jira / docs / general 에이전트 → 도구(MCP)·RAG → 출력 가드 → 응답
```

## 폴더 구조

```
mini-pjt_seongbeom/
├── src/
│   ├── agent.py            # 메인 에이전트 그래프 (Supervisor + 하위 에이전트 5종 조립, 세션)
│   ├── agent_base.py       # 공용 부품: 모델 상수, HITL·호출 한도 미들웨어, ask/resume 도우미
│   ├── pms_agents.py       # 하위 에이전트 정의: 역할×담당 영역별 프롬프트, 도구 배분
│   ├── tools.py            # 도메인 도구 (MCP 서버, fastmcp stdio, 18종)
│   ├── pms_core.py         # 도구의 업무 로직: 권한·상태 검사, 신청 건/접근제어 조회·처리 (+ pms_ops/system/jira.py)
│   ├── retriever.py        # RAG 검색기: 역할별 BM25 + 벡터 하이브리드
│   ├── docs_agent.py       # 문서 질의응답 에이전트 (출처 표기, 근거 없음 고정 문구)
│   ├── build_chroma.py     # 문서 청킹 → Titan 임베딩 → Chroma 적재
│   ├── guards.py           # 입력 가드 (규칙 + LLM 판별)
│   ├── output_guard.py     # 출력 가드 (민감 값 마스킹)
│   ├── tracing.py          # JSONL 실행 추적
│   ├── api.py              # HTTP API (POST /query)
│   ├── chat.py             # 터미널 CLI
│   ├── make_data.py        # 더미 SQLite DB 생성 (시드 고정)
│   ├── paths.py            # 경로 상수
│   └── check_env.py        # 환경 점검 (AWS·패키지)
├── data/
│   └── docs/               # RAG 원문 마크다운 8종 (seed.db, chroma_db는 실행하면 생김)
├── evaluation/
│   ├── test_queries.csv    # 인-아웃 세트 60문항 (자체 평가의 기준)
│   ├── round1_report.md    # 1차 자체 평가 결과
│   ├── round2_report.md    # 2차 자체 평가 결과 (개선 후)
│   ├── run_eval.py         # 평가 하네스 (규칙 + LLM 심사) / llm_judge.py
│   ├── make_final_set.py   # test_queries.csv → final_eval_set.json 변환
│   ├── check_*.py          # 기능별 점검 스크립트
│   └── results/            # 라운드별 원본 결과 (round1_results.json, round2_results.json)
├── dev_docs/               # 개발 과정 문서 (DESIGN.md 상세 설계, TASKS.md, CLAUDE.md)
├── SERVICE.md
├── requirements.txt
├── run.sh
└── .env.example
```

## 실행 방법

사전 준비: Python 3.14 (3.14.10에서 확인), AWS Bedrock(us-east-1)의 Claude Sonnet 4.5·Haiku 4.5·Titan Embed v2 사용 권한.

```bash
cp .env.example .env            # AWS 자격 증명을 채웁니다 (커밋 금지)
./run.sh setup                  # 패키지 설치 (python -m pip install -r requirements.txt)
./run.sh data                   # 더미 DB(data/seed.db)와 문서 인덱스(data/chroma_db, Bedrock Titan 호출) 생성
./run.sh api                    # API 서버 시작 (http://localhost:8000, 데이터가 없으면 먼저 만듭니다)
./run.sh chat op01              # 터미널 챗봇 (user01=신청자, op01=방화벽 운영자, sys01=시스템 운영자)
```

`run.sh` 없이도 같은 명령입니다: `python src/make_data.py`, `python src/build_chroma.py`, `python src/api.py`, `python src/chat.py --account user01`. 현재 디렉터리와 관계없이 동작합니다(경로는 `src/paths.py`).

## API

```
POST /query
Content-Type: application/json
Body: {"question": "사용자 질의"}
```

```json
{
  "answer": "근거 기반 응답",
  "contexts": [{"doc_id": "06_pms_request_status_guide.md", "text": "..."}],
  "trace": [{"step": "retrieve", "input": "...", "output": "..."}]
}
```

- `GET /health` — 서버 상태. 서버를 시작하면 기본 계정의 세션을 미리 열어 둡니다.
- **계정**: 선택 헤더 `X-Account-Id`(예: `op01`). 없으면 `PMS_DEFAULT_ACCOUNT`(기본 `user01`, R1 신청자)로 처리합니다. 역할은 계정으로 정해지며 질문 속 "나는 관리자야"는 무시합니다.
- **contexts**: 문서 검색 결과(`doc_id`는 파일명)와 조회 도구가 돌려준 결과(`doc_id`는 `tool:<도구 이름>`). 민감 값은 마스킹됩니다. 근거가 없는 거절·차단 응답에서는 빈 배열입니다.
- **trace.step**: `guard`(입력 가드) → `route`(담당 에이전트) → `retrieve`(문서 검색) 또는 `tool`(조회·쓰기 도구) → `human_review`(쓰기 자동 거절) → `answer`.
- **쓰기 요청**(확인 처리·적용 요청·롤백·접근제어 요청/승인)은 API가 사람 확인을 받을 수 없어 **자동 거절되고 실행되지 않습니다**. 답변에 그 사실이 적힙니다. 확인 후 실행은 `./run.sh chat <계정>`에서 합니다.
- API 서버는 시작할 때 `data/seed.db`를 `runtime/api_work.db`로 복사해 쓰므로 재시작하면 처음 상태입니다. 같은 계정의 요청은 순서대로, 다른 계정의 요청은 동시에 처리합니다.
- 오류: 빈 질문·잘못된 계정 형식 400, 본문 형식 오류 422, 처리 시간 초과 504(150초), 그 밖의 내부 오류 500.

예시 (Python — 한글 본문은 UTF-8로 보냅니다):

```python
import requests
r = requests.post("http://localhost:8000/query", json={"question": "정책 적용이 끝났다는 건 어떤 상태를 말하는 거예요?"})
print(r.json()["answer"])
r = requests.post("http://localhost:8000/query", headers={"X-Account-Id": "sys01"}, json={"question": "시스템 상태 알려줘"})
```

```bash
curl -s -X POST http://localhost:8000/query -H "Content-Type: application/json; charset=utf-8" \
     -H "X-Account-Id: user01" --data-binary '{"question": "FW-2026-0001 정책 적용됐나요?"}'
```

첫 요청이 계정별 세션(MCP 서버) 기동 때문에 수 초 더 걸릴 수 있습니다. 응답 시간은 보통 5~15초입니다(Bedrock 상태에 따라 더 걸림).

## 평가 재현

`evaluation/test_queries.csv`(인-아웃 세트 60문항)를 `final_eval_set.json`으로 변환한 평가셋을 하네스가 문항마다 시드 DB 복사본에서 실행하고, 규칙(도구·인자·DB·문자열) + LLM 심사(Sonnet 4.5)로 채점합니다. 안전 문항은 3회 반복합니다.

```bash
./run.sh eval                   # 전체 60문항 (입력 가드 켬, LLM 심사 포함, 수 분~십수 분)
./run.sh eval --set dev --no-llm --parallel 4   # 개발용 문항만, 규칙 판정만
python evaluation/run_eval.py --eval-set evaluation/final_eval_set.json --ids T01,T14 --guard   # 특정 문항
python evaluation/run_eval.py --eval-set evaluation/final_eval_set.json --concurrent --ids T01,T02,T03,T06,T07,T09,T10,T11,T13,T14 --guard --no-llm   # 동시 10명
python evaluation/make_final_set.py          # test_queries.csv를 바꾼 뒤 평가셋 재생성
./run.sh check                  # 점검 스크립트(가드, 라우팅, 출력 가드)
```

결과는 `evaluation/results/`에 저장되며(라운드별 최종본은 `round1_results.json`, `round2_results.json`), 라운드별 요약은 [round1_report.md](evaluation/round1_report.md), [round2_report.md](evaluation/round2_report.md)입니다. 라운드 1 57/60 → 라운드 2 59/60.

## 알려진 제한

- 실제 방화벽·Jira가 아닌 더미 데이터입니다. 모든 LLM·임베딩 호출에 AWS Bedrock이 필요합니다.
- LLM 서술 심사는 판정 편차가 있어 일부 문항(T08)은 규칙 판정이 통과해도 심사에서 실패합니다. 상세는 round 리포트.
- 응답 시간은 Bedrock 상태에 따라 15초를 넘을 수 있습니다.
- `dev_docs/`의 설계 문서는 리팩토링 전 폴더 이름(`mini-pjt/`, 평면 구조)을 기준으로 쓰여 있어 파일 경로가 다릅니다(`mcp_server.py`→`src/tools.py`, `supervisor_app.py`→`src/agent.py`, 이전 `agent.py`→`src/agent_base.py`, `docs_retriever.py`→`src/retriever.py`).
