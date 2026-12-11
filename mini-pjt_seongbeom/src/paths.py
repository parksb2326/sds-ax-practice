# paths.py - 프로젝트 경로를 한 곳에서 정합니다. 어느 폴더에서 실행해도 같은 위치를 가리킵니다(현재 디렉터리에 의존하지 않음).
#
# 구성: src/(소스) · data/(문서·DB·벡터 인덱스) · runtime/(대화 체크포인트·추적·감사 로그, 커밋하지 않음) · evaluation/(평가)
# 환경변수 PMS_DB_PATH가 있으면 pms_core가 그 DB를 우선 씁니다(MCP 서버·평가 하네스가 문항마다 복사본 DB를 넘길 때).
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
DATA_DIR = ROOT / "data"
DOCS_DIR = DATA_DIR / "docs"                      # RAG 원문 (마크다운)
SEED_DB = DATA_DIR / "seed.db"                    # 평가가 복사해서 쓰는 시드 DB (make_data.py가 생성)
WORK_DB = DATA_DIR / "firewall_dummy.db"          # 챗봇이 읽고 쓰는 작업 DB (seed.db의 복사본)
CHROMA_DIR = DATA_DIR / "chroma_db"               # 벡터 인덱스 (build_chroma.py가 생성)
RUNTIME_DIR = ROOT / "runtime"
CHECKPOINT_DB = RUNTIME_DIR / "checkpoints.sqlite"
TRACE_DIR = RUNTIME_DIR / "traces"
AUDIT_LOG = RUNTIME_DIR / "guard_audit.log"
SERVER_PATH = SRC_DIR / "tools.py"                # MCP 서버(도메인 도구) 실행 파일

RUNTIME_DIR.mkdir(exist_ok=True)
