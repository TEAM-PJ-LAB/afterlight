#!/usr/bin/env bash
# 시연 설정을 /etc/afterlight.env에 넣는다(v4). 허브·ESP8266 단말·휴대폰 설정 화면이 모두 파이 고정 IP를 쓰게.
#   sudo bash deploy/set-demo-env.sh                 # 고정 IP 172.30.1.61, DDP 하나, 녹화 12/18 19:00부터 재생
#   sudo bash deploy/set-demo-env.sh 172.30.1.61     # IP를 직접
#   sudo bash deploy/set-demo-env.sh 172.30.1.61 --live   # 녹화 재생 없이 실시간
# 바꾸는 키: AFTERLIGHT_ORIGINS, AFTERLIGHT_PUBLIC_URL, AFTERLIGHT_REPLAY_START. 나머지(SEOUL_API_KEY 등)는 그대로.
# 바꾸기 전 파일은 /etc/afterlight.env.bak-<시각>으로 남긴다.
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV=/etc/afterlight.env
IP="172.30.1.61"; LIVE=0
for a in "$@"; do
  case "$a" in
    --live) LIVE=1 ;;
    *) IP="$a" ;;
  esac
done
if [ "$(id -u)" != 0 ]; then echo "sudo로 실행하세요: sudo bash $0 $*"; exit 1; fi
if ! [[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then echo "IP 형식이 아님: $IP"; exit 1; fi

if ! hostname -I 2>/dev/null | tr ' ' '\n' | grep -qx "$IP"; then
  echo "! 주의: 이 파이의 지금 IP($(hostname -I 2>/dev/null))에 $IP가 없습니다. 고정 IP 설정을 확인하세요."
fi

USER_NAME="${SUDO_USER:-$(logname 2>/dev/null || echo pi)}"
if [ ! -f "$ENV" ]; then
  install -m 600 -o "$USER_NAME" "$DIR/deploy/afterlight.env.example" "$ENV"
  echo "$ENV 를 새로 만들었습니다(예시 파일에서)."
else
  cp -p "$ENV" "$ENV.bak-$(date +%Y%m%d-%H%M%S)"
fi

setkey() {   # 같은 키의 기존 줄을 지우고 맨 끝에 새 값
  local k="$1" v="$2"
  sed -i "/^[[:space:]]*$k=/d" "$ENV"
  printf '%s=%s\n' "$k" "$v" >> "$ENV"
}
setkey AFTERLIGHT_ORIGINS ddp
setkey AFTERLIGHT_PUBLIC_URL "http://$IP:8000"
if [ $LIVE = 1 ]; then setkey AFTERLIGHT_REPLAY_START ""; else setkey AFTERLIGHT_REPLAY_START "2026-12-18 19:00"; fi

echo "적용한 값:"
grep -E '^AFTERLIGHT_(ORIGINS|PUBLIC_URL|REPLAY_START)=' "$ENV" | sed 's/^/  /'
if systemctl is-active --quiet afterlight-server 2>/dev/null; then
  systemctl restart afterlight-server && echo "afterlight-server를 다시 시작했습니다."
else
  echo "허브를 (다시) 켜면 적용됩니다: bash start.sh --run"
fi
echo "ESP8266 단말 설정 화면의 '허브 같은 망 주소': http://$IP:8000"
