#!/usr/bin/env bash
# run.sh - PMS 챗봇 실행 스크립트
#   ./run.sh setup            패키지 설치 (python -m pip install -r requirements.txt)
#   ./run.sh data             더미 DB 생성(data/seed.db) + 문서 벡터 인덱스 생성(data/chroma_db, Bedrock Titan 호출)
#   ./run.sh api              HTTP API 서버 시작 (기본 포트 8000, PORT 환경변수로 변경). 데이터가 없으면 먼저 만듦
#   ./run.sh chat [계정]      터미널 챗봇 (기본 user01; op01=운영자, sys01=시스템 운영자). 쓰기 전에 y/n 확인을 받음
#   ./run.sh eval [인자...]   평가 하네스 (기본: 전체 60문항, 입력 가드 켬)  예) ./run.sh eval --set dev --no-llm
#   ./run.sh check            점검 스크립트(라우팅·가드·도구)
# 사전 준비: AWS 자격 증명이 든 .env (.env.example 참고). 파이썬은 PYTHON 환경변수로 지정(기본 python).
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python}"

ensure_data() {
  [ -f data/seed.db ] || "$PY" src/make_data.py
  [ -d data/chroma_db ] || "$PY" src/build_chroma.py
}

case "${1:-api}" in
  setup) "$PY" -m pip install -r requirements.txt ;;
  data)  "$PY" src/make_data.py && "$PY" src/build_chroma.py ;;
  api)   ensure_data; exec "$PY" src/api.py ;;
  chat)  ensure_data; exec "$PY" src/chat.py --account "${2:-user01}" ;;
  eval)  ensure_data; shift; exec "$PY" evaluation/run_eval.py --eval-set evaluation/final_eval_set.json --set all --guard "$@" ;;
  check) ensure_data
         for f in check_guard check_routing check_output_guard; do echo "== $f"; "$PY" "evaluation/$f.py"; done ;;
  *)     sed -n '2,10p' "$0"; exit 1 ;;
esac
