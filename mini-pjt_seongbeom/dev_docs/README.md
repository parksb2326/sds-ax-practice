# dev_docs - 개발 과정 문서

`DESIGN.md`(상세 설계), `TASKS.md`(작업 목록과 완료 기록), `CLAUDE.md`(개발 지침)는 **리팩토링 전 폴더(`mini-pjt/`, 평면 구조)** 기준으로 쓰였습니다. 내용은 그대로 두었고 파일 경로만 다릅니다.

| 문서 속 이름 | 현재 위치 |
|---|---|
| `mcp_server.py` | `src/tools.py` |
| `supervisor_app.py` | `src/agent.py` |
| (이전) `agent.py` | `src/agent_base.py` |
| `docs_retriever.py` | `src/retriever.py` |
| `make_data.py`, `build_chroma.py`, `chat.py` 등 | `src/` |
| `seed.db`, `firewall_dummy.db`, `chroma_db/`, `docs/` | `data/` (DB·인덱스는 실행하면 생성) |
| `traces/`, `checkpoints.sqlite`, `guard_audit.log` | `runtime/` |
| 실행 `python chat.py` | `python src/chat.py` (또는 `./run.sh chat`) |
