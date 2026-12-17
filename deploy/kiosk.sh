#!/bin/sh
# 상황판 키오스크: 서버가 뜰 때까지 기다렸다가 Chromium 전체 화면으로 연다.
URL="${1:-http://localhost:8000/board?area=ddp}"
for i in $(seq 1 90); do curl -fs http://localhost:8000/api/health >/dev/null && break; sleep 1; done
B=$(command -v chromium || command -v chromium-browser)
exec "$B" --kiosk --noerrdialogs --disable-infobars --incognito --check-for-update-interval=31536000 \
  --disable-session-crashed-bubble --overscroll-history-navigation=0 "$URL"
