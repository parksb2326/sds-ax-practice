# docs_retriever.py - 역할별 하이브리드(BM25 + 벡터) 문서 검색기 (T5.2)
#
# 역할 제한 방식 (DESIGN 5-4, 5-7 지침 10):
#   - 벡터: Chroma 메타데이터 필터 for_<역할>=True
#   - BM25: Chroma 필터가 적용되지 않으므로 역할이 볼 수 있는 청크만 먼저 걸러 그 청크로 인덱스를 따로 만듭니다
#   - 그래도 결과를 한 번 더 확인해, 허용되지 않은 청크가 섞이면 버립니다 (방어용)
# 구성: EnsembleRetriever([BM25, 벡터], weights=[0.3, 0.7]), 각 k=3 (day2 시작값, T5.2 확정)
from functools import lru_cache

from kiwipiepy import Kiwi
from langchain_classic.retrievers import EnsembleRetriever
from langchain_community.retrievers import BM25Retriever
from langchain_core.documents import Document

from build_chroma import ROLES, get_db, load_chunks

BM25_WEIGHT = 0.3
VECTOR_WEIGHT = 0.7
TOP_K = 3

_kiwi = Kiwi()
_KEEP = {"NNG", "NNP", "NNB", "NR", "NP", "VV", "VA", "SL", "SN"}


def korean_tokenizer(text: str) -> list[str]:
    """한국어 형태소 단위 토크나이저 (day2). 명사, 어간, 숫자, 외래어만 남깁니다."""
    return [t.form for t in _kiwi.tokenize(text) if t.tag in _KEEP]


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"알 수 없는 역할입니다: {role!r}")


@lru_cache(maxsize=None)
def build_retriever(role: str) -> EnsembleRetriever:
    """역할이 볼 수 있는 청크로만 만든 하이브리드 검색기 (역할마다 한 번만 만들고 재사용)."""
    _check_role(role)
    allowed = [c for c in load_chunks() if c.metadata[f"for_{role}"]]
    bm25 = BM25Retriever.from_documents(allowed, preprocess_func=korean_tokenizer)
    bm25.k = TOP_K
    vector = get_db().as_retriever(search_kwargs={"k": TOP_K, "filter": {f"for_{role}": True}})
    return EnsembleRetriever(retrievers=[bm25, vector], weights=[BM25_WEIGHT, VECTOR_WEIGHT])


def search_docs(role: str, query: str) -> list[Document]:
    """역할에 허용된 문서에서만 검색한 청크 목록 (점수순)."""
    _check_role(role)
    hits = build_retriever(role).invoke(query)
    return [d for d in hits if d.metadata.get(f"for_{role}") is True]


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cases = [
        ("적용 실패 일반 원인", ["R1", "R2", "R3"]),
        ("시스템 상태 모니터링 CPU Memory 임계값", ["R1", "R2", "R3"]),
        ("룰 분석 중복 섀도 룰", ["R1", "R2"]),
        ("COMMITED 상태 의미", ["R1", "R2"]),
    ]
    for q, roles in cases:
        print("=" * 70)
        print(f"질문: {q}")
        for role in roles:
            hits = search_docs(role, q)
            print(f"  {role}: {[h.metadata['source'][:2] for h in hits]}  "
                  f"{[h.metadata['section'].split(' > ')[-1][:14] for h in hits]}")
