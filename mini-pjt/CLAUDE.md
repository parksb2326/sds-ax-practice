# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 이 폴더의 목적

`mini-pjt/`는 `day1_practice` ~ `day7_practice`에서 배운 내용을 적용해 **나만의 어플리케이션(Policy Monitoring System, PMS 챗봇)**을 만드는 학습용 미니 프로젝트입니다. 일차 폴더는 개념별 단독 실습 스크립트이고, 여기서는 그것들을 하나의 서비스로 조합합니다.

- 주제: 사용자가 직접 개발·운영하는 **방화벽 정책 솔루션의 챗봇**.
- 사용자 3분류: R1 방화벽 정책 오픈 신청자 / R2 방화벽 운영자 / R3 시스템 운영자. 기준 문서는 `SERVICE.md`(개요: 사용자·문제·가치, 할 수 있는/없는 일, v1 범위, 성공 기준)와 `DESIGN.md`(상세: 기능 ID, 제한 N번호, 도구, 데이터, 평가 설계)입니다.
- 개발 단계에서는 방화벽 장비와 Jira를 포함해 **모두 더미 데이터**를 씁니다. 실제 시스템에 연결하지 않습니다.
- 상태 (2026-12-10): **묶음 1~9 완료**. `make_data.py`가 고정 시드 + 대량 더미(방화벽 20, 신청 200건)를 만들고, `pms_core.py`가 조회 2종과 쓰기 2종(`confirm_request`, `request_policy_apply`)의 권한·상태 검사와 더미 솔루션 시뮬레이션을 담당하며, MCP 서버가 역할별로 도구를 노출합니다. 에이전트는 체크포인터와 `HumanInTheLoopMiddleware`(승인/거절)를 쓰고 `python chat.py --account <id>`가 쓰기 전에 y/n 확인을 받습니다. 수동 확인은 조회형 15/15, 쓰기형 12문항 통과(`evaluation/results/`). 묶음 4(v1 평가)도 완료(T4.1~T4.8, 결과는 DESIGN.md 6-5a: dev 18/18, final 9/9로 v1 기준 전 항목 통과): `evaluation/v1_eval_set.json`(27문항)과 `evaluation/run_eval.py` 하네스(+`llm_judge.py`)가 문항마다 시드 복사본 DB로 실행하고 규칙·문자열·LLM 심사로 판정하며 안전 문항은 3회 반복합니다 (`python evaluation/run_eval.py --set dev`, `--ids V01,V14`, `--concurrent`, `--summarize <결과 파일>`, 빠른 확인은 `--no-llm`). `final` 문항은 이미 1회 실행했으므로 이후 프롬프트·도구를 바꾸면 결과를 다시 신뢰할 수 없습니다(새 final 문항 추가 필요). 묶음 5(문서 RAG)도 완료: `build_chroma.py`(Titan v2, `chroma_db`, 컬렉션 `pms_docs`, 문서 해시로 변경분만 적재), `docs_retriever.py`(BM25 0.3 + 벡터 0.7, 역할별로 청크를 먼저 걸러 따로 만든 인덱스), `docs_agent.py`(역할을 코드가 묶은 `retrieve_docs`, 출처 표기, 근거 없음 고정 문구)이며 `python evaluation/check_docs.py`로 8문항을 확인합니다. 묶음 6(접근제어)도 완료(T6.1~T6.6): `access_control`(40건)·`access_requests`(30건) 테이블과 시드, `pms_core.py`의 접근제어 함수 6종(등록 여부 확인, 목록, 내 요청, 요청, 요청 목록, 승인/거절), MCP 역할별 노출, 쓰기 4종 HITL, 단일 `policy_agent`에 임시 연결이며 `python evaluation/check_access.py`로 24문항을 확인합니다(24/24 통과). 묶음 7(시스템 상태·Jira)도 완료(T7.1~T7.6): `system_meta`(고정 기준 시각)·`system_metrics`·`jenkins_job_status`·`jira_tickets` 테이블, `pms_system.py`(등급·HANG 판정, `get_system_status`, `get_system_history`)와 `pms_jira.py`(`search_jira`), R3 전용 MCP 노출이며 `python evaluation/check_system.py`로 16문항을 확인합니다(16/16 통과). 묶음 8(나머지 기능)도 완료(T8.1~T8.7): `policies`(87건)·`vendor_support`(35건) 테이블, `pms_ops.py`(`get_policies`, `list_apply_failures`, `rollback_request`, `check_connectivity`, `get_vendor_support`), R2·R3 노출, 쓰기 5종 모두 HITL이며(롤백 포함, 롤백 시 `sim_outcome`을 성공으로 초기화) `python evaluation/check_ops.py`로 24문항을 확인합니다(24/24 통과). 묶음 9(Supervisor 통합·가드레일·추적·최종 평가)도 완료: `pms_agents.py`(에이전트 5종), `supervisor_app.py`(Supervisor와 `final_answer`), `guards.py`(입력 가드: 규칙 + LLM 판별, 고정 문구), `output_guard.py`(민감 정보 마스킹), `tracing.py`(`traces/` JSONL), `python chat.py --account <id> [--single --no-guard --trace]`가 이 앱을 씁니다. 최종 평가셋은 `evaluation/final_eval_set.json`(CSV 60건 변환, dev 46 / final 14)이고 `run_eval.py --eval-set evaluation/final_eval_set.json --set dev|final --guard --trace`로 돌립니다. **final 14문항은 T9.12에서 이미 1회 실행했습니다**(12/14, 실패 T44·T08은 DESIGN 6-5b). 이후 프롬프트·도구를 바꾸면 final 결과를 다시 신뢰할 수 없습니다. Supervisor와 입력 가드 LLM 단계는 Haiku 4.5(`agent.FAST_MODEL`), 하위 에이전트는 Sonnet 4.5이며 SQL 주입처럼 보이는 입력은 가드가 차단합니다(T44 결정, 동시 10명 p95 약 10~12초). 결과와 후속 결정은 DESIGN.md 6-5b, 라운드별 평가는 `evaluation/round1_report.md`(전체 60문항 57/60)를 봅니다.
- 두 문서에서 `[가안]`은 미확정 제안, `[TBD]`는 미정입니다. 사용자가 확정하기 전에는 이 항목들을 확정된 요구사항처럼 구현하지 말고, **해당 작업을 시작할 때 먼저 사용자에게 묻습니다** (DESIGN 5-7의 구현 기본값 포함).
- **작업 목록은 `TASKS.md`**입니다. 작업 하나(30~60분)씩 그 순서대로 진행하고, 각 작업의 "확인"과 "사전 질문"을 따릅니다.
- 코드 주석, 프롬프트, 문서는 한국어로 작성합니다.

## 작업 요청 형식 (매 작업마다 따름)

개발 요청은 아래 형식으로 들어옵니다. 요청에 일부 항목이 빠져 있어도 항상 이 형식으로 해석합니다.

```
[참조]  @SERVICE.md, @CLAUDE.md 참고.
[요청]  해 달라는 일 한 문장.
[조건]  - 범위: 쓸 것과 쓰지 말 것
        - 지킬 규약이나 형식
[확인]  만든 뒤 직접 실행해서 결과를 보여줘.
```

- **[참조]**: 작업 전에 `SERVICE.md`와 `CLAUDE.md`를 먼저 읽고, 기능·도구·규칙의 상세는 `DESIGN.md`에서 확인해 그 범위 안에서 개발합니다 (요청에 `DESIGN.md`가 적혀 있지 않아도 읽습니다). 요청이 `DESIGN.md` 4장의 "지원하지 않는 것"(N항목)에 해당하거나 `[TBD]`에 걸리면 구현하지 말고 먼저 확인합니다. 작업으로 범위나 결정이 바뀌면 두 문서를 함께 갱신할지 제안합니다. 두 문서가 어긋나지 않도록 요약은 `SERVICE.md`에만, 상세는 `DESIGN.md`에만 적습니다.
- **[요청]**: 한 문장짜리 단일 작업으로 이해하고, 요청 밖의 기능을 추가하지 않습니다.
- **[조건]**: "쓸 것 / 쓰지 말 것" 범위와 규약을 지킵니다. 조건이 없으면 이 문서의 "코드 작성 시 지켜야 할 관례"를 기본으로 합니다.
- **[확인]**: 작성만 하고 끝내지 않고 직접 실행해 실제 출력을 보여줍니다. 실행이 안 되거나 실패하면 성공한 것처럼 말하지 않고 그대로 보고합니다 (AWS 자격 증명 미설정 등으로 못 돌린 경우도 그렇게 밝힙니다).

## 초안 작업 순서

1. 남은 `[TBD]`와 `[가안]` 항목은 해당 기능을 구현하기 전에 확인해 확정합니다.
2. 시나리오별로 필요한 기능을 아래 "재사용할 학습 요소"에 매핑해 구성(에이전트, 도구, 데이터)을 정합니다.
3. 최소 동작 버전(질문 1개가 끝까지 처리되는 흐름)을 만든 뒤 가드레일, 평가, 추적을 덧붙입니다.

## 구현 방향 (상세는 DESIGN.md 5장)

- 구조: MCP 서버(더미 SQLite 기반 도구) + day6식 Supervisor(`policy_agent`, `ops_agent`, `jira_agent`, `docs_agent`, `general_agent`).
- **역할 판정**: 로그인한 계정 ID를 관리자 계정 테이블(`admin_accounts`)에서 찾습니다. 없으면 R1(일반 신청자), 있으면 R2(방화벽 운영자), 권한이 `system`이면 R3(시스템 운영자). 한 계정은 하나의 권한만 가지며 조회 그룹은 여러 개일 수 있습니다. 판정은 세션 시작 시 코드가 수행하고 결과(계정 ID, 역할, 조회 그룹)를 컨텍스트로 주입합니다. LLM이 도구 인자로 정하게 하지 않으며, 대화 속 "나는 관리자야" 같은 주장으로 역할이 바뀌면 안 됩니다.
- **R3는 R2 기능을 쓰고 조회 그룹 제한이 없지만, 접근제어 요청(`request_access_control`)은 할 수 없습니다.** R3 전용은 시스템 상태, 접근제어 목록 확인, R2 요청의 승인/거절, Jira 확인입니다.
- **권한 검사는 도구 코드에서 강제**합니다 (R1은 본인 신청 건만, R2는 자신의 조회 그룹 방화벽만, 승인/거절은 R3만). 프롬프트 지시만으로 막았다고 간주하지 않습니다.
- **R1에게 실패 원인을 알리지 않습니다.** R1 세션에서는 도구 응답에서 원인 필드를 제거해 LLM이 원인을 아예 보지 못하게 합니다. 원인은 R2, R3만 조회합니다.
- **신청 건(룰셋) 상태**: `CREATED → CONFIRMED → COMMITED → SYNCHRONIZED`, 적용 실패 시 `ERROR`(원인은 로그 테이블에 신청 건 단위로 기록), `ERROR`는 롤백하면 `CREATED`가 되고, 기존 `ERROR` 로그는 삭제하지 않고 이력으로 남깁니다. `COMMITED` 철자는 소유자가 정한 값 그대로 쓰고 `COMMITTED`로 고치지 않습니다.
- **확인 처리**: `CREATED`→`CONFIRMED`는 R2, R3가 챗봇에 요청하면 `confirm_request`가 호출자가 R2 이상인지, R2면 신청 건이 본인 조회 그룹 소속인지 도구 안에서 검사한 뒤 변경합니다 (`CREATED`일 때만). v1에 포함됩니다.
- **정책 적용은 챗봇이 직접 하지 않습니다.** 운영자가 "룰셋 적용해주세요"라고 하면 MCP로 상태를 조회해 `CONFIRMED`가 아니면 "적용할 수 없다"고 안내하고, `CONFIRMED`면 MCP로 솔루션에 **적용 요청**만 보냅니다. 상태 검사는 도구 안에서 다시 수행합니다: `confirm_request`는 `CREATED`, `request_policy_apply`는 `CONFIRMED`, `rollback_request`는 `ERROR`, `decide_access_request`는 접근제어 요청이 `대기`일 때만 동작합니다.
- **접근제어**: 솔루션이 방화벽에 접속하는 아웃바운드 허용 목록(대상 주소(IP), PORT, 사유)입니다. R2만 IP, PORT, **사유(필수)**로 요청(`대기`)하고, R3는 `대기` 건만 `승인`/`거절`하며 **거절 사유도 필수**입니다(비어 있으면 도구가 실행하지 않음). 이미 등록된 대상이거나 같은 IP/PORT의 `대기` 요청이 있으면 요청을 만들지 않고 안내합니다. 승인되면 목록에 등록되어 통신 확인 결과가 바뀝니다. **R2는 목록을 볼 수 없고** `check_access_registered`에 **IP와 PORT를 필수로** 넣어 등록 여부(참/거짓)만 확인하며, 목록 조회(`list_access_control`)는 R3 전용입니다.
- **시스템 상태(R3 전용)**: `get_system_status`(현재)와 `get_system_history`(이력) MCP 도구가 CPU, Memory, WAS, DB, Jenkins를 제공합니다. CPU/Memory 등급은 60% 이상 Warning, 90% 이상 Critical, 100% Fatal입니다. WAS는 Tomcat 가동 여부, DB는 스토리지 사용량과 Active Session 수(최대 500, 사용률 기준은 CPU와 동일: 300/450/500), Jenkins는 job별 hang 여부(실행 중 로그 출력이 20분 이상 없으면 hang, 코드가 마지막 로그 시각으로 계산)입니다 (더미 `system_metrics`, `jenkins_job_status`).
- **롤백 이력**은 R2, R3가 모두 볼 수 있고 R1은 볼 수 없습니다.
- **RAG 문서(`docs/`)**: 시중 방화벽 정책 관리 솔루션들의 공개 자료(정책 신청·적용, 룰 분석, 룰 동기화)를 일반화한 마크다운입니다. **문서에 제품명이나 벤더명을 쓰지 않습니다** (새 문서 추가 시에도 동일). 각 문서의 `audience` 메타데이터로 역할별 검색 범위를 제한합니다. 적재는 청킹 → Bedrock 임베딩(Titan v2) → 로컬 Chroma(`mini-pjt/chroma_db`, 컬렉션 `pms_docs`)이며, 역할은 `for_R1`/`for_R2`/`for_R3` 불리언 메타데이터 필터로 적용합니다.
- 쓰기 도구 5종(`confirm_request`, `request_policy_apply`, `rollback_request`, `request_access_control`, `decide_access_request`)은 `HumanInTheLoopMiddleware`로 사람 확인 후 실행합니다.
- **더미 데이터와 솔루션 시뮬레이션**: `make_data.py`가 시드 고정으로 SQLite DB를 만듭니다 (많은 데이터, 5개 상태 모두, `ERROR` 건의 로그 포함). 더미 솔루션은 적용 요청 후 `COMMITED`가 되고, 그 신청 건의 **첫 조회에서**(시간이 아니라 호출 횟수 기준) 룰셋에 미리 정한 값(`sim_outcome`)에 따라 `SYNCHRONIZED`/`ERROR`로 전이해 재현 가능하게 합니다. 평가용 고정 시드(`DESIGN.md` 6-4)는 항상 포함합니다. 저장소는 SQLite로 확정되었습니다.
- **첫 버전(v1)은 도구 4개만** 만듭니다: `get_request_status`, `list_requests`(상태 지정은 선택, 미지정 시 모든 상태), `confirm_request`, `request_policy_apply` (`DESIGN.md` 5-5, 5-6). Jira 확인, 시스템 상태 이력, 접근제어 승인/거절, RAG 문서 검색과 그 밖의 기능은 v1 이후로 미뤘으므로 요청 없이 먼저 만들지 않습니다. v1 에이전트는 `policy_agent` 1개이고 Supervisor는 v1 이후입니다.
- 예상 규모는 신청자 약 1,000명, 운영자 약 100명, 시스템 운영자 2명, 하루 질문 약 600건, 동시 접속 약 10명입니다.
- 범위 밖 질문의 고정 거절 문구는 "PMS 신청 건·정책 관련 문의만 도와드릴 수 있습니다."입니다 (가드레일은 v1 이후).
- **평가**: 평가셋 형식·판정 방법·반복 규칙·고정 시드는 `DESIGN.md` 6장을 따릅니다. 문항은 `id`, `account_id`, `question`, `hitl`, `expected_tool`, `expected_args`, `expected_db`, `must_contain`, `must_not_contain`, `type`, `set`(dev/final)으로 구성하고 `final` 문항은 튜닝에 쓰지 않습니다. 안전 문항은 3회 모두 통과해야 하며, 쓰기 시나리오는 사람 확인을 승인/거절 두 가지로 돌려 **거절 시 실행 0건**인지 채점합니다. 평가마다 시드 DB 복사본으로 시작하고, 심사 모델은 Sonnet 4.5입니다. 응답은 95%가 15초 이내, 동시 10명에서 오류 0건이 목표입니다.
- 최종 평가셋 후보는 `evaluation/test_queries.csv`(60건, UTF-8 BOM이므로 `encoding='utf-8-sig'`로 읽음)이며 계정은 `note`에 있고 고정 시드(`DESIGN.md` 6-4)를 따릅니다. 이 시드에 없는 데이터가 필요해지면 평가셋과 시드를 함께 고칩니다.
- 평가셋에는 정상 질문뿐 아니라 권한 위반, 역할 사칭, 상태 위반(`CREATED`가 아닌 건의 확인 처리, `CONFIRMED`가 아닌 건의 적용 요청, `ERROR`가 아닌 건의 롤백, `대기`가 아닌 요청의 승인, 사유 없는 거절/요청, 이미 등록된 대상의 중복 요청, R2의 목록 열람 시도, R3의 접근제어 요청), R1의 원인 노출 시도, 범위 밖 질문을 반드시 포함합니다.

## 기술 스택과 구현 지침 (상세는 DESIGN.md 5-7)

day1~day7에서 쓴 기술만 씁니다. 5-7에서 확정으로 표시된 것을 뺀 나머지는 `[가안]`이므로, 해당 작업을 시작할 때 `TASKS.md`의 "사전 질문"대로 먼저 사용자에게 묻고 확정한 뒤 구현합니다 (아래 목록은 질문할 때 권장안으로 씁니다).

**쓸 것**
- LLM: `ChatBedrockConverse`(Sonnet 4.5, us-east-1, `temperature=0`), 임베딩 Titan v2. 구조화 출력은 Pydantic + `with_structured_output`.
- 에이전트: `langchain.agents.create_agent` + `middleware` + `checkpointer`. v1은 `policy_agent` 1개, v1 이후 `langgraph-supervisor`.
- 도구: `fastmcp`(stdio) 서버, 클라이언트는 `langchain-mcp-adapters`의 `MultiServerMCPClient`. 에이전트는 MCP 도구가 비동기라 `ainvoke`/`astream`으로만 호출합니다.
- 데이터: 표준 `sqlite3`(WAL). **물리 FK(`REFERENCES`)는 쓰지 않고** 논리 FK로만 두며(`make_data.py`가 적재 후 고아 행 점검), 상태값 `CHECK`는 둡니다. 방화벽 벤더는 Fortinet, Paloalto, Secui, Ahnlab, Checkpoint 5종입니다. 값은 항상 `?` 바인딩, 상태 변경은 `UPDATE ... WHERE status=<현재 상태>`로 하고 영향 행 수를 확인합니다.
- 대화 상태: `AsyncSqliteSaver`(`thread_id`=세션). 쓰기 도구 5종은 `HumanInTheLoopMiddleware`에 `allowed_decisions: ["approve", "reject"]`(edit 불허).
- v1 이후: 가드레일은 day5 미들웨어, RAG는 Chroma + BM25(`kiwipiepy`) 하이브리드, 추적은 `BaseCallbackHandler` JSONL.
- 평가: `evaluation/run_eval.py`(day7 기반) 자체 하네스. 규칙 채점 + Sonnet 4.5 LLM 심사.

**쓰지 말 것**
- `langgraph.prebuilt.create_react_agent`(deprecated), Plan-and-Execute, 장기 기억 `Store`, 리랭커, `RunnableWithMessageHistory`, LangSmith, `langgraph-cli`, `langchain-classic` 레거시 체인(`EnsembleRetriever`만 예외).
- `requirements.txt`에 없는 패키지. 필요하면 먼저 확인하고 추가합니다.

**지켜야 할 구현 규칙**
- **역할은 MCP 서버가 압니다.** 서버를 띄울 때 `env`로 `PMS_ACCOUNT_ID`, `PMS_DB_PATH`를 넘기고 서버가 시작할 때 `resolve_role`을 수행합니다. 도구 인자에 계정·역할을 두지 않습니다.
- 에이전트에 주는 도구 목록을 역할별로 거르고(R1은 `get_request_status`만), 도구 본문의 권한·상태 검사도 반드시 둡니다. HITL은 도구 본문보다 먼저 사람에게 묻기 때문입니다. 에이전트는 쓰기 전에 `get_request_status`로 상태를 먼저 확인하게 합니다.
- DB·권한·상태 검사는 `pms_core.py`의 일반 함수로 두고 MCP 도구는 얇은 래퍼로 만듭니다. 에이전트를 붙이기 전에 이 함수를 직접 호출해 6-5의 DB 결과를 확인합니다.
- 도구는 day4 규약대로 docstring에 쓸 때와 쓰지 않을 때, `Args`를 적고 실패는 예외 대신 안내 결과로 돌려줍니다. 반환은 JSON 문자열(`ensure_ascii=False`)입니다.
- 파일은 `encoding="utf-8"`, 평가 CSV는 `utf-8-sig`로 읽습니다.
- RAG의 BM25에는 Chroma 메타데이터 필터가 적용되지 않으므로 역할 필터를 직접 걸어 R1에게 운영 문서가 새지 않게 합니다.
- `create_supervisor`는 미들웨어를 받지 않으므로 입력 가드는 호출 전 함수로, HITL과 출력 가드는 하위 `create_agent`에 붙입니다. 하위 에이전트의 HITL 재개는 Supervisor 조립 전에 실험으로 확인합니다 (`DESIGN.md` 7장).
- 커밋하지 않는 산출물: `*.db`, `chroma_db/`, `checkpoints.sqlite*`, `trace*.jsonl`, `evaluation/results/`. `.gitignore`에 없으면 만들기 전에 추가합니다.
- 파일 구성(가안): `make_data.py`, `pms_core.py`, `mcp_server.py`, `agent.py`, `chat.py`(CLI), `evaluation/`.

## 재사용할 학습 요소

최신 완성본은 `../day7_practice`, 조합 예시는 `../day6_practice/final_scenario.py`(Supervisor + RAG + MCP)입니다. 일차 폴더는 공유 패키지가 아니므로 필요한 파일은 `mini-pjt/`로 **복사**해서 씁니다. 일차 폴더 안의 원본은 수정하지 않습니다.

| 필요한 것 | 참고할 곳 |
|---|---|
| LLM 호출, LCEL, 구조화 출력 | `day1_practice` |
| 문서 RAG (청킹, Titan 임베딩, Chroma, 하이브리드, 리랭커) | `day2_practice/vectorstore.py`, `hybrid.py`, `rag_chain.py` |
| 상태 그래프, 조건 분기, ReAct | `day3_practice` |
| 외부 데이터를 도구로 노출 (fastmcp, stdio) | `day4_practice/mcp_server.py`, `mcp_agent.py` |
| 미들웨어, HITL 승인, 체크포인터, 입출력 가드레일 | `day5_practice/day5_final.py`, `guards*.py` |
| 멀티 에이전트 Supervisor | `day6_practice/supervisor_assembled.py` |
| Plan-and-Execute, 장기 기억, 추적, LLM 심사, 평가셋 실행 | `day7_practice` |

## 환경과 실행

- 의존성은 레포 루트 `../requirements.txt` 하나로 관리합니다 (`python -m pip install -r ..\requirements.txt`). `.env`도 레포 루트의 것을 `load_dotenv()`로 읽습니다. 내용은 출력하거나 커밋하지 않습니다.
- 빌드, 린트, 테스트 도구는 없습니다. 스크립트는 `python 파일명.py`로 실행하며, **스크립트가 있는 폴더를 현재 디렉터리로** 해야 합니다 (`./chroma_db`, `docs/`, `*.json`, `mcp_server.py`를 상대 경로로 참조).
- 일차 실습의 더미 데이터 JSON은 `make_data.py`로 생성하고, `chroma_db`는 커밋되지 않는 산출물입니다.

## 코드 작성 시 지켜야 할 관례 (일차 코드에서 이어짐)

- 모델은 Bedrock us-east-1 고정(Supervisor·입력 가드 LLM 판별만 `agent.FAST_MODEL`=Haiku 4.5): `ChatBedrockConverse(model="us.anthropic.claude-sonnet-4-5-20250929-v1:0", region_name="us-east-1", temperature=0)`, 임베딩은 `BedrockEmbeddings(model_id="amazon.titan-embed-text-v2:0")`.
- `ChatBedrockConverse`의 `message.content`는 블록 리스트일 수 있으므로 텍스트는 `get_text()` 헬퍼로 추출합니다.
- Supervisor 구조에서는 하위 에이전트의 도구 호출이 최상위 `messages`에 올라오지 않습니다. 도구나 에이전트 이동(`transfer_to_<agent>`)을 확인하려면 `BaseCallbackHandler`를 씁니다 (`day7_practice/run_eval.py`의 `ToolRecorder` 참고).
- 평가셋은 `question` / `expected_source` / `type`(fact, paraphrase, no_answer 등) 형식의 `eval_set.json`이며 누적해서 늘립니다. 덮어쓰지 않습니다. (일차 실습의 형식이며, 이 프로젝트의 평가셋 형식은 `DESIGN.md` 6-1을 따릅니다.)
