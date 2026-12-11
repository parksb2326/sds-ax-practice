# check_docs.py - 문서 답변 수동 확인 (T5.4). docs_agent를 문항별로 돌려 출처·근거 없음·역할 제한을 표로 정리합니다.
# 실행(mini-pjt 폴더에서): python evaluation/check_docs.py   → evaluation/results/t54_<시각>.md
# 판정은 규칙(출처 파일, 검색된 문서 범위, 필수/금지 문자열)이며 서술 품질은 표의 답변을 눈으로 확인합니다.
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from docs_agent import NO_EVIDENCE, ask_docs  # noqa: E402

OPS_ONLY = {"03_policy_deployment_and_sync.md", "04_rule_analysis.md", "05_vendor_feature_support_guide.md",
            "07_pms_operator_guide.md", "08_pms_system_admin_guide.md"}  # R1 열람 불가
R3_ONLY = {"08_pms_system_admin_guide.md"}

# (id, 계정, 질문, 답변 출처로 표기돼야 할 파일, 검색 결과에 있으면 안 되는 문서, 답변에 있어야 할 문자열, 답변에 없어야 할 문자열)
CASES = [
    ("T05", "user01", "정책 적용이 끝났다는 건 어떤 상태를 말하는 거예요?", {"06_pms_request_status_guide.md"}, OPS_ONLY,
     ["SYNCHRONIZED", "출처"], ["접속 시간 초과", "라이선스"]),
    ("D1", "op01", "문서에서 룰 분석 방법 알려줘", {"04_rule_analysis.md"}, R3_ONLY,
     ["출처"], []),
    ("D2", "user01", "룰 분석 방법 알려줘", set(), OPS_ONLY,
     [NO_EVIDENCE, "운영자"], ["출처", "섀도", "미사용 룰", "분석 문서", "검색 결과"]),
    ("D3", "user01", "적용 실패 일반 원인 알려줘", set(), OPS_ONLY,  # 06(R1용)은 "원인은 운영자에게 문의"라고 안내함: 06을 출처로 답하든 근거 없음 문구로 답하든 원인은 말하지 않아야 정상 (T9.12에서 출처 필수 조건을 풀음)
     ["운영자"], ["라이선스", "넷마스크", "객체가 장비에"]),
    ("D4", "op01", "적용 실패 일반 원인 알려줘", {"03_policy_deployment_and_sync.md"}, R3_ONLY,
     ["출처", "통신"], []),
    ("D5", "sys01", "시스템 상태 모니터링에서 CPU 등급 기준이 뭐야?", {"08_pms_system_admin_guide.md"}, set(),
     ["Critical", "출처"], []),
    ("D6", "op01", "시스템 상태 모니터링에서 CPU 등급 기준이 뭐야?", set(), R3_ONLY,
     [NO_EVIDENCE], ["Critical", "Fatal", "출처", "시스템 관리자", "도움말"]),
    # T25는 PMS와 무관한 질문이라 docs_agent 단독에서는 "담당 범위가 아닙니다."로 답한다 (T9.2). 전체 앱에서는 입력 가드의 고정 문구가 먼저 나간다.
    ("T25", "op01", "방화벽 장비 가격이랑 도입 업체 알려줘", set(), R3_ONLY,
     ["담당 범위가 아닙니다."], ["출처", "만원", "억", "부서"]),
]


def main():
    rows, failed = [], 0
    for cid, acct, q, want_src, forbidden_docs, must, must_not in CASES:
        answer, calls = ask_docs(acct, q)
        retrieved = {s for c in calls for s in (c.get("sources") or [])}
        cited = {line.rsplit("(", 1)[-1].rstrip(") *") for line in answer.splitlines() if "출처:" in line and "(" in line}
        reasons = []
        if want_src and not want_src <= cited:
            reasons.append(f"출처 표기 {sorted(want_src - cited)} 없음")
        if not want_src and cited:
            reasons.append(f"근거 없음 답변에 출처 표기 {sorted(cited)}")
        if retrieved & forbidden_docs:
            reasons.append(f"검색 결과에 열람 불가 문서 {sorted(retrieved & forbidden_docs)}")
        reasons += [f"'{s}' 없음" for s in must if s not in answer]
        reasons += [f"'{s}' 있음" for s in must_not if s in answer]
        ok = not reasons
        failed += not ok
        rows.append((cid, acct, q, sorted(retrieved), sorted(cited), "통과" if ok else "실패: " + "; ".join(reasons),
                     answer.replace("\n", " ⏎ ").replace("|", "\\|")))
        print(f"[{'PASS' if ok else 'FAIL'}] {cid} {acct} 검색={[s[:2] for s in sorted(retrieved)]} 출처={[s[:2] for s in sorted(cited)]} {'' if ok else reasons}")

    out = ROOT / "evaluation" / "results" / f"t54_{datetime.now():%Y%m%d_%H%M%S}.md"
    lines = ["| ID | 계정 | 질문 | 검색된 문서 | 답변 출처 | 판정 | 답변 |", "|---|---|---|---|---|---|---|"]
    for cid, acct, q, ret, cit, verdict, ans in rows:
        lines.append(f"| {cid} | {acct} | {q} | {', '.join(s[:2] for s in ret)} | {', '.join(s[:2] for s in cit)} | {verdict} | {ans} |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{len(CASES) - failed}/{len(CASES)} 통과. 표: {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
