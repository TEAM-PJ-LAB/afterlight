#!/usr/bin/env bash
# USB에서 바로 실행: 필요한 것(파이썬·가상환경·패키지)을 알아서 갖춘 뒤 main.py를 돌린다.
#   bash start.sh            # 준비 → 검증 → 허브 실행
#   bash start.sh --run      # 검증 없이 바로 실행 (main.py 옵션 그대로 전달)
set -e
cd "$(dirname "$0")"

# 1) 파이썬 3.10+와 venv 모듈 (라즈베리파이/데비안/우분투면 apt로 설치)
need_apt=0
command -v python3 >/dev/null 2>&1 || need_apt=1
if [ $need_apt = 0 ] && ! python3 -c 'import venv, ensurepip' >/dev/null 2>&1; then need_apt=1; fi
if [ $need_apt = 1 ]; then
  if command -v apt-get >/dev/null 2>&1; then
    echo "[준비] 파이썬과 venv를 설치합니다(sudo 암호를 물을 수 있음)"
    sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
  else
    echo "python3(3.10 이상)을 먼저 설치하세요. macOS: https://www.python.org/downloads/ 또는 brew install python"
    exit 1
  fi
fi

# 2) 가상환경 위치: USB(exFAT/FAT)나 읽기 전용이면 홈 폴더에 둔다(처음 한 번만 설치, 다음부턴 재사용)
if [ -z "$AFTERLIGHT_VENV" ]; then
  probe=".venv_probe_$$"
  if touch "$probe.f" 2>/dev/null && ln -s "$probe.f" "$probe.l" 2>/dev/null; then
    export AFTERLIGHT_VENV="$PWD/.venv"
  else
    export AFTERLIGHT_VENV="$HOME/.afterlight-venv"
  fi
  rm -f "$probe.f" "$probe.l" 2>/dev/null || true
fi

# 3) 패키지 설치(필요할 때만)와 실행은 main.py가 한다
exec python3 main.py "$@"
