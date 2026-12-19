#!/bin/bash
# NCS 원천(정보망 DB 게시물, 훈련과정·직업기초능력 API) 변경을 확인하고,
# 바뀌었으면 Builder 새 버전을 만든 뒤 정확도를 잰다. 배포는 하지 않는다.
cd "$(dirname "$0")" || exit 1
export PYTHONUTF8=1 PYTHONPATH="$PWD/src"
.venv/bin/python -X utf8 scripts/ncs_auto_update.py run "$@" 2>&1 | grep --line-buffered -v -i "IncompleteFieldDefinitionWarning\|warnings.warn"
echo
echo "끝났어. 이 창은 닫아도 돼."
