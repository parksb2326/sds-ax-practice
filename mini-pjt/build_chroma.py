# build_chroma.py - docs/ 마크다운을 청킹하고 Titan v2로 임베딩해 로컬 Chroma(pms_docs)에 적재합니다.
# (T5.1, day2 vectorstore.py의 ingest 방식 + 문서별 내용 해시로 변경분만 다시 적재)
#
# 실행: python build_chroma.py            (이미 적재된 문서는 건너뜀, 바뀐 문서만 다시 적재)
# 메타데이터: source(파일명), title, section(제목 경로), chunk_index, doc_hash,
#            for_R1 / for_R2 / for_R3 (front matter의 audience를 불리언으로 풀어 둔 것)
# 역할 필터는 이 불리언으로 겁니다 (Chroma 메타데이터는 리스트를 못 담음, DESIGN 5-1).
import hashlib
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from langchain_aws import BedrockEmbeddings
from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
PERSIST_DIR = str(BASE_DIR / "chroma_db")  # 커밋하지 않는 산출물 (.gitignore)
COLLECTION = "pms_docs"
EMBED_MODEL = "amazon.titan-embed-text-v2:0"
ROLES = ("R1", "R2", "R3")

MAX_CHUNK = 800     # 제목 단위 섹션이 이보다 길면 추가로 나눕니다
OVERLAP = 100

HEADERS = [("#", "h1"), ("##", "h2"), ("###", "h3")]


def get_db() -> Chroma:
    embeddings = BedrockEmbeddings(model_id=EMBED_MODEL, region_name="us-east-1")
    return Chroma(
        collection_name=COLLECTION,
        embedding_function=embeddings,
        persist_directory=PERSIST_DIR,
    )


def parse_front_matter(text: str) -> tuple[dict, str]:
    """문서 맨 위의 --- 블록(title, audience)을 읽어 (메타데이터, 본문)으로 돌려줍니다."""
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not m:
        raise ValueError("front matter(--- 블록)가 없습니다")
    meta: dict = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip()
    if "title" not in meta or "audience" not in meta:
        raise ValueError("front matter에 title, audience가 필요합니다")
    audience = [a.strip() for a in meta["audience"].strip("[]").split(",") if a.strip()]
    unknown = [a for a in audience if a not in ROLES]
    if not audience or unknown:
        raise ValueError(f"audience 값이 올바르지 않습니다: {audience}")
    meta["audience"] = audience
    return meta, text[m.end():]


def split_document(path: Path) -> list[Document]:
    """한 문서를 제목(#, ##, ###) 단위로 나누고, 길면 추가로 나눠 청크 목록을 만듭니다."""
    text = path.read_text(encoding="utf-8")
    fm, body = parse_front_matter(text)
    doc_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    sections = MarkdownHeaderTextSplitter(headers_to_split_on=HEADERS, strip_headers=True).split_text(body)
    splitter = RecursiveCharacterTextSplitter(chunk_size=MAX_CHUNK, chunk_overlap=OVERLAP)

    chunks: list[Document] = []
    for sec in sections:
        # 제목 경로(h1은 문서 제목과 같으므로 front matter의 title로 대신함)를 청크 앞에 붙입니다
        path_parts = [fm["title"]] + [sec.metadata[k] for k in ("h2", "h3") if k in sec.metadata]
        section = " > ".join(path_parts)
        content = sec.page_content.strip()
        if not content:
            continue
        pieces = splitter.split_text(content) if len(content) > MAX_CHUNK else [content]
        for piece in pieces:
            chunks.append(Document(
                page_content=f"[{section}]\n{piece}",
                metadata={
                    "source": path.name,
                    "title": fm["title"],
                    "section": section,
                    "doc_hash": doc_hash,
                    **{f"for_{r}": (r in fm["audience"]) for r in ROLES},
                },
            ))
    for i, c in enumerate(chunks):
        c.metadata["chunk_index"] = i
    return chunks


def load_chunks() -> list[Document]:
    """docs/ 전체의 청크 목록 (Chroma에 넣지 않고 메모리에서만 필요할 때, 예: BM25 인덱스용)."""
    chunks: list[Document] = []
    for path in sorted(DOCS_DIR.glob("*.md")):
        chunks.extend(split_document(path))
    return chunks


def ingest(db: Chroma) -> dict[str, int]:
    """문서별로 내용 해시를 비교해 새 문서·바뀐 문서만 적재합니다. 문서별 청크 수를 돌려줍니다."""
    counts: dict[str, int] = {}
    existing = db.get(include=["metadatas"])
    stored: dict[str, str] = {}
    for meta in existing["metadatas"]:
        stored[meta["source"]] = meta["doc_hash"]

    # 지워진 문서의 청크 정리
    current = {p.name for p in DOCS_DIR.glob("*.md")}
    for source in sorted(set(stored) - current):
        db.delete(where={"source": source})
        print(f"삭제됨(문서 없음): {source}")

    for path in sorted(DOCS_DIR.glob("*.md")):
        chunks = split_document(path)
        counts[path.name] = len(chunks)
        if stored.get(path.name) == chunks[0].metadata["doc_hash"]:
            print(f"이미 적재됨: {path.name} ({len(chunks)}개 청크) → 건너뜀")
            continue
        if path.name in stored:
            db.delete(where={"source": path.name})  # 문서가 바뀌었으니 이전 청크를 지우고 다시 적재
            print(f"문서 변경 감지: {path.name} → 다시 적재")
        ids = [f"{path.name}#{c.metadata['chunk_index']}" for c in chunks]
        db.add_documents(chunks, ids=ids)
        print(f"적재 완료: {path.name} ({len(chunks)}개 청크)")
    return counts


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    db = get_db()
    counts = ingest(db)
    print(f"\n컬렉션 {COLLECTION}: 문서 {len(counts)}개, 청크 합계 {db._collection.count()}개")
    # 메타데이터 for_R*가 audience와 맞는지 한눈에 확인
    print("\n문서별 청크 수와 열람 역할 (메타데이터 기준):")
    for path in sorted(DOCS_DIR.glob("*.md")):
        got = db.get(where={"source": path.name}, include=["metadatas"])
        roles = sorted({r for m in got["metadatas"] for r in ROLES if m[f"for_{r}"]})
        flags = {tuple(m[f"for_{r}"] for r in ROLES) for m in got["metadatas"]}
        same = "일관" if len(flags) == 1 else "불일치!"
        print(f"  {path.name}: 청크 {len(got['ids'])}개, 열람 {roles} ({same})")
