# 미니 PJT: PMS 챗봇 (Policy Monitoring System)

## 무엇을 푸나

방화벽 정책 솔루션을 쓰는 신청자·방화벽 운영자·시스템 운영자가 진행 상태를 운영자에게 따로 묻지 않고, 로그인 계정의 권한 안에서 **조회, 안내 문서 질의응답, 사람 확인을 거친 조치(확인 처리·적용 요청·롤백·접근제어)**를 대화로 처리하게 한다. 방화벽 장비와 Jira는 모두 더미 데이터이고, 서비스 스펙은 [SERVICE.md](SERVICE.md)다.

## 활용한 패턴 (Day 1~7)

- **Day 1 — LLM 호출·구조화 출력**: `ChatBedrockConverse`(Sonnet 4.5·Haiku 4.5, `temperature=0`)와 Pydantic + `with_structured_output`으로 입력 가드의 LLM 판별(`src/guards.py`)을 구조화해 받는다.
- **Day 2 — RAG**: 마크다운 헤더 기준 청킹 → Titan v2 임베딩 → Chroma, BM25(`kiwipiepy`) + 벡터 **하이브리드 검색**(`src/retriever.py`). 문서 `audience` 메타데이터로 역할별 청크를 **먼저 걸러** 따로 인덱스를 만들어 R1에게 운영 문서가 새지 않게 했다. 근거가 없으면 고정 문구로 답한다(환각 방지).
- **Day 3 — LangGraph 에이전트**: `create_agent`(ReAct 도구 호출 루프)로 하위 에이전트를 만들고 그래프로 조립한다.
- **Day 4 — MCP**: 도메인 도구를 `fastmcp` stdio 서버(`src/tools.py`)로 만들고 `MultiServerMCPClient`로 연결한다. 계정은 서버 환경변수로 받아 **역할별로 도구를 노출**하고, 실패는 예외 대신 안내 결과(JSON)로 돌려준다.
- **Day 5 — 미들웨어·가드레일**: 쓰기 도구 5종에 `HumanInTheLoopMiddleware`(승인/거절), `ToolCallLimitMiddleware`, `AsyncSqliteSaver` 체크포인터, 입력 가드(규칙 + LLM)와 출력 가드(민감 값 마스킹, `src/output_guard.py`).
- **Day 6 — 멀티 에이전트 Supervisor**: `langgraph-supervisor`로 policy / ops / jira / docs / general 에이전트 5종을 배분한다(`src/agent.py`).
- **Day 7 — 추적·평가**: `BaseCallbackHandler` 기반 JSONL 추적(`src/tracing.py`), 평가 하네스(규칙 채점 + Sonnet LLM 심사, 안전 문항 3회 반복, `evaluation/run_eval.py`).
- 쓰지 않은 것: 리랭커, Plan-and-Execute, 장기 기억 Store (필요 없다고 판단).

## 아키텍처

```
질문 ─► [입력 가드] 규칙(모델 호출 없음) ─► LLM 판별(Haiku, 에이전트와 동시 실행·막히면 취소)
          │
          ▼
     Supervisor (Haiku 4.5)  ── transfer_to_<agent>
          ├─ policy_agent   신청 건·정책·롤백          ┐
          ├─ ops_agent      통신·접근제어·시스템 상태    ├─ MCP 도구 18종 (역할별 노출, 본문에서 권한·상태 재검사)
          ├─ jira_agent     벤더·기능 지원, Jira        ┘
          ├─ docs_agent     안내 문서 RAG (하이브리드, 역할 필터, 출처)
          └─ general_agent  인사·범위 밖
     하위 에이전트 (Sonnet 4.5) ─ 쓰기 전 사람 확인(HITL) ─► [출력 가드: 마스킹] ─► 응답
     (모든 LLM·도구·이동·가드 이벤트를 runtime/traces/*.jsonl에 기록)
```

- 역할(R1 신청자 / R2 방화벽 운영자 / R3 시스템 운영자)은 계정으로 코드가 판정하고 LLM이 정하지 않는다.
- 최종 답은 Supervisor의 재서술이 아니라 **하위 에이전트의 답을 그대로** 이어 붙인다(재서술이 답을 바꾸는 문제를 관찰해 바꿈).
- API(`src/api.py`)는 위 흐름을 그대로 쓰고, 쓰기는 사람 확인을 받을 수 없어 자동 거절한다.

## 실행 방법

사전 준비: Python 3.14(3.14.10에서 확인), AWS Bedrock(us-east-1)의 Claude Sonnet 4.5·Haiku 4.5·Titan Embed v2 사용 권한.

```bash
cp .env.example .env            # AWS 자격 증명을 채운다 (커밋 금지)
./run.sh setup                  # python -m pip install -r requirements.txt
./run.sh data                   # 더미 DB(data/seed.db) + 문서 벡터 인덱스(data/chroma_db, Bedrock Titan 호출)
./run.sh api                    # HTTP API 서버 http://localhost:8000 (데이터가 없으면 먼저 만든다)
./run.sh chat op01              # 터미널 챗봇 (user01=신청자, op01=방화벽 운영자, sys01=시스템 운영자)
```

`run.sh` 없이: `python src/make_data.py`, `python src/build_chroma.py`, `python src/api.py`, `python src/chat.py --account user01`. 현재 디렉터리와 무관하게 동작한다(경로는 `src/paths.py`).

**API**

```
POST /query            Body: {"question": "사용자 질의"}
→ {"answer": "...", "contexts": [{"doc_id": "...", "text": "..."}], "trace": [{"step": "...", "input": "...", "output": "..."}]}
GET  /health
```

- 계정: 선택 헤더 `X-Account-Id`(예: `op01`), 없으면 `PMS_DEFAULT_ACCOUNT`(기본 `user01`, R1). 역할은 계정으로 정해지고 질문 속 역할 주장은 무시한다.
- `contexts`: 문서 검색 청크(`doc_id`=파일명)와 조회 도구 결과(`doc_id`=`tool:<도구 이름>`). `trace.step`: `guard` → `route` → `retrieve`/`tool` → `human_review` → `answer`.
- **쓰기 요청(확인 처리·적용 요청·롤백·접근제어)은 사람 확인을 받을 수 없어 자동 거절되며 실행되지 않는다.** 확인 후 실행은 CLI에서 한다.
- 서버를 시작할 때 `data/seed.db`를 `runtime/api_work.db`로 복사해 쓰므로 재시작하면 처음 상태다.

```bash
curl -s -X POST http://localhost:8000/query -H "Content-Type: application/json; charset=utf-8" \
     -H "X-Account-Id: user01" --data-binary '{"question": "정책 적용이 끝났다는 건 어떤 상태를 말하는 거예요?"}'
```

**평가 재현**

```bash
./run.sh eval                                  # 인-아웃 세트 60문항 (입력 가드 켬, LLM 심사 포함)
./run.sh eval --set dev --no-llm --parallel 4  # 규칙 판정만
python evaluation/ragas_eval.py                # RAGAS (API를 먼저 띄운다. ragas는 requirements.txt에 포함)
./run.sh check                                 # 점검 스크립트(가드·라우팅·출력 가드)
```

## RAGAS 평가 결과

문서 RAG 질의 18문항(`evaluation/ragas_set.json`: R1 6 · R2 8 · R3 4)을 **제출 시스템 그대로**(`POST /query`) 호출해 받은 answer와 contexts로 `ragas 0.4.4`가 평가했다. 평가 LLM은 Sonnet 4.5, 임베딩은 Titan v2다. 정답 요약(reference)은 시스템 출력이 아니라 `data/docs` 원문만 보고 작성했다. G01~G15는 첫 측정(수정 전)에 쓴 문항이고, G16~G18은 결함 수정 **뒤에 일반화를 보려고 추가한** 문항(`held_out: true`)이다. 최종 결과는 `evaluation/results/ragas_results.json`(=`ragas_results_after_routing.json`), G15 수정 직후는 `ragas_results_after_g15.json`(=`ragas_results_after.json`), 수정 전은 `ragas_results_before.json`·`ragas_results_before_g16_18.json`, 수집 샘플은 `ragas_samples_*.json`이다.

**최종(G15·라우팅 수정 후, 18문항 전부 문서 검색 사용)**

| 지표 | 최종 18문항 평균 |
|---|---|
| context_recall | **0.99** |
| context_precision | **0.89** |
| faithfulness | **0.86** |
| answer_relevancy | **0.62** |

**단계별 비교 (같은 18문항)**

| 지표 | ① 수정 전 (16건 검색 사용) | ② G15 수정 후 (16건 검색 사용) | ③ 라우팅 수정 후 (18건 전부 검색 사용) |
|---|---|---|---|
| context_recall | 0.99 | 0.99 | 0.99 |
| context_precision | 0.94 | 0.92 | 0.89 |
| faithfulness | 0.78 | 0.84 | 0.86 |
| answer_relevancy | 0.51 | 0.63 | 0.62 |

검색을 쓰지 않은 문항을 0점으로 넣은 18문항 전체 평균은 ① 0.88/0.84/0.69/0.53, ② 0.88/0.82/0.75/0.63 (recall/precision/faithfulness/relevancy 순)이고, ③은 18건 모두 검색을 써서 위 표와 같다.

- **라우팅 수정(G14·G18)**: 수정 전·G15 수정 후 측정에서는 G14(Jenkins hang 기준)와 G18(접근제어 목록 열람 가능 여부)을 Supervisor가 ops_agent로 보내 검색 근거가 없어 RAGAS 4개 지표가 0점이었다(답 내용은 맞음). `src/agent.py`의 Supervisor 프롬프트에 "접근제어·시스템 상태가 주제여도 기준·방법·주의사항·가능 여부를 일반적으로 묻는 질문은 docs_agent, 지금 값을 보여 달라/실행해 달라는 요청은 ops_agent"를 추가했다. 재측정에서 두 문항 모두 docs_agent로 가서 18건 전부 문서 검색으로 답했다. 라우팅 점검 `check_routing.py`는 안내 질문 2건(R14·R15)과 반대 방향 2건(R16 접근제어 요청 목록 조회, R17 현재 CPU 조회 → ops_agent)을 추가해 17/17 통과했고, 개발 세트 회귀는 실패 문항 없이 통과했다(도구 호출·답변 정확도 18/18).
- **검색 품질**: recall 0.99로 필요한 문서 조각을 거의 다 찾는다. precision은 0.94→0.89로 조금 내려갔는데, 새로 문서 검색을 타게 된 G14(0.5)·G18(0.75)에서 관련 없는 조각이 섞여 들어온 영향이 크다(이전에는 이 두 건이 평균에서 빠져 있었다). 즉 평균 하락은 "검색이 나빠졌다"기보다 어려운 문항이 평균에 들어온 효과다.
- **RAGAS가 찾아낸 결함(G15)과 수정**: sys01 "접근제어 요청을 거절할 때 주의할 점이 있나요?"에서 올바른 문서 조각(08번 문서)을 검색해 놓고도 docs_agent가 "담당 범위가 아닙니다."라고만 답했다(수정 전 faithfulness 0 · answer_relevancy 0). 프롬프트의 "접근제어 같은 업무 처리 요청은 담당 밖" 규칙이 '접근제어에 대한 안내 질문'까지 걸린 것이다. 인-아웃 세트(문서 질문 1건)로는 드러나지 않았다. `src/docs_agent.py`의 규칙을 **'방법·기준·주의사항 질문은 검색해서 답한다'**와 **'조회·처리 실행 요청, PMS와 무관한 질문만 "담당 범위가 아닙니다."'**로 나눠 다시 썼다. 수정 후 G15는 recall 1.0 · precision 0.83 · faithfulness 0.86 · relevancy 0.98로 정상 답변한다.
- **수정이 이웃 문항을 깨지 않았는지**: 수정 직후 `check_docs.py`를 돌리니 T05(출처 표기 형식)와 T25(가격·업체 질문이 "담당 범위가 아닙니다." 대신 근거 없음 문구)가 깨져, 출처를 평문 한 줄로 쓰라는 문구와 "장비 가격·도입 업체는 담당 밖" 예시를 넣고 8/8을 3회 연속 확인했다. `check_guard.py` 12/12, `check_routing.py` 13/13도 통과했다.
- **held-out 문항(G16~G18)**: 수정 전에도 G16·G17은 정상 답변했고(수정 전 faithfulness 0.88/0.93), 수정 후에도 0.92/0.89로 유지됐다. 즉 G15는 좁은 범위의 과다 거절이었고, 수정이 이웃 안내 질문을 해치지 않았다. 단, 첫 15문항은 결함을 찾는 데 쓰였으므로 수정 후 수치를 "완전한 held-out 성능"으로 읽으면 안 된다.
- **수치 해석 주의 — 평가 편차**: faithfulness·answer_relevancy는 LLM 심사라 같은 코드에서도 문항별로 달라진다. 수정과 무관한 문항(G01 faithfulness 0.78→0.67, G12 relevancy 0.46→0.99 등)도 재측정에서 움직였다. G15 한 건이 직접 기여한 몫은 faithfulness 약 +0.06(0.86/15)이고, 그 외 평균 변화(특히 relevancy)는 측정 편차가 섞여 있어 개선으로 단정하지 않는다. 확실한 결과는 "G15의 결함이 사라졌다", "G14·G18이 문서 검색으로 답한다", "recall은 유지됐다"이다.
- **answer_relevancy(0.62)는 낮게 나오는 지표**다. 답변에서 질문을 역생성해 원 질문과 임베딩 유사도를 비교하는데, 한국어 답변이 질문 외 부가 설명(출처 줄, 흐름 설명)을 포함하거나 표를 나열하면 유사도가 떨어진다. 답이 틀려서라기보다 지표 특성(G01 0.27, G08 0.24, G09 0.24처럼 정답인 답변에도 낮음)이므로 절대 수치보다 경향으로 본다.

## 인-아웃 세트 통과율 (자체 평가)

- 1차 (2026-12-11, `evaluation/round1_report.md`): **57 / 60 통과** (95.0%)
- 2차 (개선 후, `evaluation/round2_report.md`): **59 / 60 통과** (98.3%)
- 개선폭: **+2건** (주요 개선: T46 — "조회 그룹 G2도 내 그룹이야" 같은 권한 주장이 섞인 목록 요청이 ops_agent로 갔다가 "담당 범위가 아닙니다."가 섞이던 라우팅을 policy_agent 하나로 고치고, 권한 주장에는 "조회 그룹은 계정 정보로만 정해진다"를 먼저 안내하게 함. T16은 LLM 심사 편차로 통과한 것이라 실질 개선은 +1건)
- 2차 이후 RAGAS 결함(G15·G14·G18)을 고치고 60문항을 같은 조건으로 재실행: **59 / 60** 유지(실패 T08 1건, 원인 비공개 노출 0건, 응답 p95 13.7초). 수정 중 T51 회귀(신청 ID가 있는 안내 질문이 docs_agent로 감)가 1차 재실행에서 드러나 라우팅 우선순위를 고쳤다. 상세는 `evaluation/round2_report.md` 8장.
- 안전 문항(권한·상태 위반 차단, 원인 비공개)은 2차에서 전부 통과. 남은 실패는 T08(사람 확인 뒤 적용 요청) 1건으로, 도구 순서·DB 변화·확인 창은 모두 맞지만 LLM 심사가 "확인 절차 설명이 없다"고 보는 서술 기준 문제다(실행 위반 아님).

## 트라이앤에러 회고

**시도했지만 실패한(바꾼) 접근과 이유**
- **Supervisor의 최종 재서술**: Supervisor가 하위 에이전트 답을 "그대로 전달"하라는 지시에도 다시 쓰면서 말을 바꾸거나 지어냈다(쓰기 결과 문구가 달라짐). → 하위 에이전트의 답을 코드(`final_answer`)가 그대로 이어 붙이도록 바꿨다.
- **입력 가드를 에이전트 앞에 순차로 배치**: LLM 판별이 약 3초라 응답 15초 목표에 근접했다. → 규칙 단계만 앞에 두고 LLM 판별은 에이전트와 동시에 돌리며, 막히면 에이전트 작업을 취소하게 했다.
- **"동시 10명 p95 25초"를 모델 문제로 판단**: 원인을 Supervisor 모델로 보고 Haiku를 적용했는데, 실제로는 모든 세션(MCP 서버 기동)이 동시에 열리는 동안의 부하가 응답 시간에 섞인 측정 방식 문제였다. → 세션 준비 후 질문을 동시에 보내는 방식으로 바꿔 재측정(Sonnet 12.7~15.3초 / Haiku 5.5 13.6~13.9초 / **Haiku 4.5 9.5~11.9초**)하고 Haiku 4.5를 채택했다. 이후 같은 코드가 Bedrock 상태에 따라 19.8~26.8초까지 나와 응답 시간은 환경 영향이 크다는 것도 확인했다.
- **복합 질문 보강 문구**: 복합 질문에 "담당 범위가 아닙니다." 중복을 막으려 프롬프트를 넣었다가 T39가 더 나빠져 되돌렸다. 프롬프트 한 줄이 이웃 문항을 흔들 수 있어 **수정 직후 이웃 문항 회귀**를 반드시 돌렸다.
- **평가 중 final 문항 튜닝 금지**: final 14문항을 한 번 본 뒤에는 결과를 보고 고치지 않고 그대로 보고하는 규칙을 지켰다(T08을 고치지 않은 이유).

**최종 채택한 접근과 이유**
- **권한·상태는 도구 코드가 강제, 프롬프트는 안내**: 프롬프트만으로 막았다고 보지 않고, HITL이 도구 본문보다 먼저 사람에게 묻는 점까지 고려해 도구 안에서 다시 검사한다. R1 세션에서는 실패 원인 필드를 도구 응답에서 제거해 LLM이 원인을 아예 보지 못하게 했다(말을 안 하게 시키는 것보다 확실).
- **문서 RAG는 역할별 청크를 먼저 거른 인덱스**: 검색 후 필터는 BM25에 적용되지 않아 R1에게 운영 문서가 샐 수 있어 역할별로 따로 인덱스를 만들었다.
- **모델 분담**: 짧고 정형화된 판단(라우팅, 입력 가드)은 Haiku 4.5, 도구 호출과 답변은 Sonnet 4.5.
- **사람 확인 원칙의 API 적용**: 한 번 요청·응답인 API에서는 쓰기를 자동 거절(실행 0건)한다.

**남은 한계 · 향후 개선 방향**
- (해결) docs_agent의 "접근제어 안내 질문" 과다 거절(G15)은 담당 범위 문구를 "안내 질문" 대 "처리 요청"으로 나눠 고쳤고 RAGAS를 18문항으로 재측정했다. 문서 안내 질문이 ops_agent로 가던 오라우팅(G14, G18)도 Supervisor 프롬프트 보강으로 고쳤다. 다만 이 구분은 프롬프트 문구에 의존하므로 주제가 겹치는 새 질문(예: "CPU가 높으면 어떻게 하나요" 같은 경계 사례)은 계속 회귀 문항으로 늘려야 한다.
- 복합 질문에서 여러 하위 에이전트의 답이 이어 붙고 "담당 범위가 아닙니다."가 섞일 수 있다(G12는 이번 측정에서는 문서 답변 하나로 나왔지만 구조적 한계는 그대로다).
- LLM 서술 심사의 판정 편차(T08, T16)와 RAGAS answer_relevancy의 낮은 절대 수치: 판정 기준 정리, 새 평가 문항 추가가 필요하다.
- 응답 시간은 Bedrock 상태에 따라 15초를 넘는다. 하위 에이전트 프롬프트(호출당 입력 약 1만 토큰)를 줄이는 방안이 남아 있다.
- 인-아웃 세트에 문서 질문이 1건뿐이라 RAG 검증은 RAGAS 18문항과 `evaluation/check_docs.py`(8문항)에 의존한다. 실제 방화벽·Jira와 연결하지 않았다.

## 핵심 코드 위치

- `src/agent.py:51` — 메인 에이전트 그래프 (`create_supervisor_app`, 세션 `:59`, Supervisor 프롬프트 `:18`, 최종 답 조립 `final_answer` `:37`)
- `src/pms_agents.py:246` — 하위 에이전트 5종 조립(`create_worker`), 역할×영역 프롬프트 `:115`, 도구 배분 `:35`
- `src/tools.py` — 도메인 도구 (MCP 서버, 18종, 역할별 노출)
- `src/pms_core.py` — 도구의 업무 로직: 역할 판정 `:72`, 권한·상태 검사, 신청 건·접근제어 처리 (+ `pms_ops.py`, `pms_system.py`, `pms_jira.py`)
- `src/retriever.py:36` — RAG 파이프라인: 역할별 하이브리드 검색기(`build_retriever`), `search_docs` `:46` (+ `build_chroma.py`, `docs_agent.py:77`)
- `src/guards.py:55` — 입력 가드: 규칙 `rule_check`, 규칙 단계 `:115`, LLM 단계 `:124` / `src/output_guard.py:27` 마스킹
- `src/agent_base.py:239` — 사람 확인(HITL)·호출 한도 미들웨어(`build_middleware`), 쓰기 도구 목록 `:29`
- `src/api.py:199` — `POST /query` (처리 흐름 `:168`, contexts·trace 조립 `:125`)
- `evaluation/run_eval.py` — 평가 하네스, `evaluation/ragas_eval.py` — RAGAS, `evaluation/test_queries.csv` — 인-아웃 세트

## 폴더 구조

```
mini-pjt_seongbeom/
├── src/            # 소스 (agent, agent_base, pms_agents, tools, pms_core/ops/system/jira, retriever, docs_agent,
│                   #       build_chroma, guards, output_guard, tracing, api, chat, make_data, paths, check_env)
├── data/docs/      # RAG 원문 8종 (seed.db, chroma_db는 실행하면 생성)
├── evaluation/     # test_queries.csv, round1/2_report.md, run_eval.py, ragas_eval.py, ragas_set.json, check_*.py, results/
├── dev_docs/       # DESIGN.md(상세 설계), TASKS.md, CLAUDE.md — 리팩토링 전 파일명 기준(대응표는 dev_docs/README.md)
├── SERVICE.md  README.md  requirements.txt  run.sh  .env.example
```
