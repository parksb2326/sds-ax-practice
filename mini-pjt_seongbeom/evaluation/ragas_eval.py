# ragas_eval.py - 문서 RAG 질의 15문항(evaluation/ragas_set.json)을 RAGAS 4개 지표로 평가합니다.
#
# 1) 수집: 실행 중인 API(POST /query)에 질문을 보내 answer, contexts, trace(route)를 받습니다 (제출 시스템 그대로 평가).
# 2) 평가: ragas(0.4.x)로 context_recall, context_precision, faithfulness, answer_relevancy를 잽니다.
#    평가 LLM은 Bedrock Sonnet 4.5(temperature 0), 임베딩은 Titan v2 (answer_relevancy용).
#
# 실행: API를 먼저 띄운 뒤(./run.sh api)  python evaluation/ragas_eval.py [--url http://localhost:8000]
#       이미 받은 샘플로 평가만 다시: python evaluation/ragas_eval.py --samples evaluation/results/ragas_samples.json
# 결과: evaluation/results/ragas_samples.json (수집한 질문·답변·근거), ragas_results.json (샘플별·평균 점수)
#
# 점수 해석 메모
# - reference(정답 요약)는 시스템 출력이 아니라 data/docs 원문만 보고 작성했습니다 (ragas_set.json).
# - 근거(contexts)는 문서 검색 결과(retrieve) 청크입니다. 문서 검색 없이 답한 질문은 근거가 비어 있어 "검색 미사용"으로 따로 세고,
#   평균은 (a) 15문항 전체(근거 없으면 0점) (b) 검색을 쓴 문항만 두 가지로 냅니다.
import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
RESULTS = HERE / "results"
RAGAS_SET = HERE / "ragas_set.json"
SAMPLES = RESULTS / "ragas_samples.json"   # 수집을 새로 하면 덮어쓰므로 --tag를 쓸 때는 실행 직후 옮겨 두기
METRIC_KEYS = ("context_recall", "context_precision", "faithfulness", "answer_relevancy")


def collect(url: str, ids: set[str] | None = None) -> list[dict]:
    items = json.loads(RAGAS_SET.read_text(encoding="utf-8"))["items"]
    if ids:
        items = [it for it in items if it["id"] in ids]
    samples = []
    for it in items:
        req = urllib.request.Request(
            url.rstrip("/") + "/query", data=json.dumps({"question": it["question"]}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8", "X-Account-Id": it["account"]})
        started = time.time()
        try:
            with urllib.request.urlopen(req, timeout=170) as r:
                body = json.load(r)
        except urllib.error.HTTPError as e:
            body = {"answer": f"(HTTP {e.code})", "contexts": [], "trace": []}
        route = [s["output"] for s in body["trace"] if s["step"] == "route"]
        contexts = [c["text"] for c in body["contexts"] if not c["doc_id"].startswith("tool:")]
        samples.append({"id": it["id"], "account": it["account"], "source": it["source"], "user_input": it["question"],
                        "reference": it["reference"], "held_out": bool(it.get("held_out")), "response": body["answer"], "retrieved_contexts": contexts,
                        "context_docs": [c["doc_id"] for c in body["contexts"] if not c["doc_id"].startswith("tool:")],
                        "route": route, "elapsed_s": round(time.time() - started, 1)})
        print(f"[{it['id']}] {it['account']} route={route} 근거 {len(contexts)}건 {samples[-1]['elapsed_s']}초 | {it['question']}", flush=True)
    return samples


def evaluate_samples(samples: list[dict]) -> dict:
    from dotenv import load_dotenv
    from langchain_aws import BedrockEmbeddings, ChatBedrockConverse
    from ragas import EvaluationDataset, evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import _Faithfulness, _LLMContextPrecisionWithReference, _LLMContextRecall, _ResponseRelevancy

    load_dotenv()
    llm = LangchainLLMWrapper(ChatBedrockConverse(model="us.anthropic.claude-sonnet-4-5-20250929-v1:0", region_name="us-east-1",
                                                  temperature=0, max_tokens=4096),
                              is_finished_parser=lambda r: True)   # Bedrock의 stopReason(end_turn)을 ragas가 못 알아봐 실패 처리하는 것을 막음
    emb = LangchainEmbeddingsWrapper(BedrockEmbeddings(model_id="amazon.titan-embed-text-v2:0", region_name="us-east-1"))
    rows = [{k: s[k] for k in ("user_input", "response", "retrieved_contexts", "reference")} for s in samples]
    result = evaluate(EvaluationDataset.from_list(rows),
                      metrics=[_LLMContextRecall(), _LLMContextPrecisionWithReference(), _Faithfulness(), _ResponseRelevancy()],
                      llm=llm, embeddings=emb, show_progress=False)
    df = result.to_pandas()
    col = {"context_recall": "context_recall", "context_precision": "llm_context_precision_with_reference",
           "faithfulness": "faithfulness", "answer_relevancy": "answer_relevancy"}
    per_sample = []
    for s, (_, row) in zip(samples, df.iterrows()):
        per_sample.append({"id": s["id"], "account": s["account"], "route": s["route"], "context_docs": s["context_docs"],
                           "retrieved": bool(s["retrieved_contexts"]),
                           **{k: (None if row[col[k]] != row[col[k]] else round(float(row[col[k]]), 4)) for k in METRIC_KEYS}})

    def mean(vals):
        vals = [v for v in vals if v is not None]
        return round(statistics.mean(vals), 4) if vals else None

    used = [p for p in per_sample if p["retrieved"]]
    return {
        "n_samples": len(per_sample), "n_retrieved": len(used),
        "mean_retrieved_only": {k: mean([p[k] for p in used]) for k in METRIC_KEYS},
        "mean_all_missing_as_zero": {k: mean([(p[k] if p[k] is not None else 0.0) if p["retrieved"] else 0.0 for p in per_sample]) for k in METRIC_KEYS},
        "per_sample": per_sample,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="RAGAS 평가 (문서 RAG 15문항)")
    parser.add_argument("--url", default="http://localhost:8000", help="실행 중인 API 주소")
    parser.add_argument("--samples", help="이미 수집한 샘플 JSON (수집을 건너뛰고 평가만)")
    parser.add_argument("--ids", help="쉼표로 구분한 문항 ID만 평가 (예: G15,G16)")
    parser.add_argument("--tag", default="", help="결과 파일 이름에 붙일 꼬리표 (예: before, after)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    RESULTS.mkdir(exist_ok=True)

    if args.samples:
        samples = json.loads(Path(args.samples).read_text(encoding="utf-8"))
    else:
        samples = collect(args.url, set(args.ids.split(",")) if args.ids else None)
        SAMPLES.write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8")
        print("샘플 저장:", SAMPLES)
    summary = evaluate_samples(samples)
    out = RESULTS / f"ragas_results{'_' + args.tag if args.tag else ''}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=" * 70)
    for p in summary["per_sample"]:
        print(f"{p['id']} {p['account']:7s} 검색={'O' if p['retrieved'] else 'X'} " + " ".join(f"{k}={p[k]}" for k in METRIC_KEYS))
    print("-" * 70)
    print(f"샘플 {summary['n_samples']}건 중 문서 검색 사용 {summary['n_retrieved']}건")
    print("검색을 쓴 문항 평균:", summary["mean_retrieved_only"])
    print("전체 평균(검색 미사용 0점):", summary["mean_all_missing_as_zero"])
    print("결과 파일:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
