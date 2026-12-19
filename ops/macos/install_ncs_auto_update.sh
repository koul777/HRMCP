#!/bin/bash
# 맥에서 NCS 자동 갱신 예약(매일 05:30)을 설치하거나 다시 설치한다.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
LABEL=local.hrmcp.ncs-auto-update
TARGET="$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$ROOT/.state/ncs-auto-update" "$HOME/Library/LaunchAgents"
sed "s#__ROOT__#$ROOT#g" "$ROOT/ops/macos/$LABEL.plist" > "$TARGET"
plutil -lint "$TARGET"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$TARGET"
# 출력 전체를 받은 뒤 고른다: grep | head는 pipefail에서 SIGPIPE로 실패할 수 있다.
STATUS="$(launchctl print "gui/$(id -u)/$LABEL")"
printf '%s\n' "$STATUS" | grep -E "state|path =" || true
echo "설치됨: $TARGET (매일 05:30)"
