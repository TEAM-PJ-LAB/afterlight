#!/bin/sh
# 지금 열려 있는 공개 주소를 보여 준다(임시 터널이면 켤 때마다 바뀐다).
curl -fs http://127.0.0.1:20241/quicktunnel 2>/dev/null && echo && exit 0
grep -h '^AFTERLIGHT_PUBLIC_URL=' /etc/afterlight.env 2>/dev/null
