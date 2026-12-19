#!/bin/bash
# 맥용 NCS DB 업데이트 빌더 실행 (윈도우의 run_ncs_builder.bat과 같은 역할)
cd "$(dirname "$0")" || exit 1
export PYTHONUTF8=1
exec .venv/bin/python scripts/run_ncs_builder.py
