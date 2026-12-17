#!/bin/bash
# 라즈베리파이 허브 설치 (Raspberry Pi OS 64-bit 데스크톱). 저장소를 ~/afterlight에 두고 그 폴더에서: sudo deploy/install.sh
# 하는 일: 패키지, 파이썬 가상환경, 서비스 3개(서버·수집기·터널), 키오스크 자동 시작, 시간대·NTP, 로그 크기 제한.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "sudo로 실행하세요"; exit 1; }
DIR="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${SUDO_USER:-pi}"
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
echo "설치 폴더: $DIR, 사용자: $USER_NAME"

# 1) 패키지
apt-get update
apt-get install -y python3-venv python3-pip fonts-noto-cjk avahi-daemon curl
command -v chromium >/dev/null || command -v chromium-browser >/dev/null || apt-get install -y chromium || apt-get install -y chromium-browser
if ! command -v cloudflared >/dev/null; then
  ARCH="$(dpkg --print-architecture)"      # arm64
  curl -fsSL -o /tmp/cloudflared.deb "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}.deb"
  dpkg -i /tmp/cloudflared.deb && rm -f /tmp/cloudflared.deb
fi

# 2) 이름·시간
hostnamectl set-hostname afterlight            # 같은 망에서 afterlight.local
timedatectl set-timezone Asia/Seoul
timedatectl set-ntp true

# 3) 파이썬
sudo -u "$USER_NAME" python3 -m venv "$DIR/.venv"
sudo -u "$USER_NAME" "$DIR/.venv/bin/pip" install --upgrade pip
sudo -u "$USER_NAME" "$DIR/.venv/bin/pip" install -r "$DIR/requirements-hub.txt"     # 허브에 필요한 4개만(pandas·pyproj는 노트북용)

# 4) 설정 파일(처음 한 번)
if [ ! -f /etc/afterlight.env ]; then
  install -m 600 -o "$USER_NAME" "$DIR/deploy/afterlight.env.example" /etc/afterlight.env
  echo "/etc/afterlight.env 에 SEOUL_API_KEY를 넣으세요"
fi
[ -d /etc/cloudflared ] && chown -R "$USER_NAME" /etc/cloudflared || true

# 5) 서비스
for s in afterlight-server afterlight-collector cloudflared; do
  sed -e "s|@USER@|$USER_NAME|g" -e "s|@DIR@|$DIR|g" "$DIR/deploy/$s.service" > "/etc/systemd/system/$s.service"
done
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=50M\n' > /etc/systemd/journald.conf.d/afterlight.conf
systemctl daemon-reload
systemctl restart systemd-journald
systemctl enable --now afterlight-server afterlight-collector cloudflared

# 6) 키오스크: 데스크톱 자동 로그인 + 상황판 자동 실행(labwc·X11 둘 다)
command -v raspi-config >/dev/null && raspi-config nonint do_boot_behaviour B4 || true
sudo -u "$USER_NAME" mkdir -p "$HOME_DIR/.config/labwc" "$HOME_DIR/.config/autostart"
grep -qs kiosk.sh "$HOME_DIR/.config/labwc/autostart" || echo "\"$DIR/deploy/kiosk.sh\" &" | sudo -u "$USER_NAME" tee -a "$HOME_DIR/.config/labwc/autostart" >/dev/null
sudo -u "$USER_NAME" tee "$HOME_DIR/.config/autostart/afterlight-kiosk.desktop" >/dev/null <<EOF
[Desktop Entry]
Type=Application
Name=AFTERLIGHT kiosk
Exec="$DIR/deploy/kiosk.sh"
EOF

# 7) 확인
for i in $(seq 1 60); do curl -fs http://localhost:8000/api/health >/dev/null && break; sleep 1; done
curl -fs http://localhost:8000/api/health && echo
echo "관리 토큰: $DIR/data/secrets.json"
echo "공개 주소: $("$DIR/deploy/tunnel-url.sh" || true)"
echo "시민 화면: <공개 주소>/c?o=ddp   상황판: http://localhost:8000/board?area=ddp&k=<관리 토큰>"
