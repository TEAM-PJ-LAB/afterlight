#!/bin/bash
# 저사양(라즈베리파이 4 상당) 환경에서 100명 동시 접속 시험(T6). 노트북에 docker가 있어야 한다.
#   tools/lowspec/run_t6.sh            # 파이 4 상당: CPU 1코어의 1/8, 메모리 1GB, 확정 쓰기 15ms
#   tools/lowspec/run_t6.sh worst      # 최악: 1/12, 40ms
set -e
cd "$(dirname "$0")/../.."
PERIOD=8000; FS=15; [ "$1" = worst ] && { PERIOD=12000; FS=40; }
docker build -q -f tools/lowspec/Dockerfile -t afterlight-pi-sim . >/dev/null
docker rm -f alpi >/dev/null 2>&1 || true
docker run -d --name alpi --cpu-period=$PERIOD --cpu-quota=1000 --memory=1g -e SIM_FSYNC_MS=$FS \
  -e AFTERLIGHT_DB_PATH=/tmp/h.db -e AFTERLIGHT_PARAMS_PATH=/tmp/p.json -e AFTERLIGHT_ADMIN_TOKEN=tk \
  -p 8790:8000 -v "$PWD":/app:ro afterlight-pi-sim python -m uvicorn afterlight.api:app --host 0.0.0.0 --port 8000 >/dev/null
for i in $(seq 1 90); do curl -fs localhost:8790/api/health >/dev/null && break; sleep 1; done
# 시험하는 쪽(100명 폰)은 CPU 제한 없는 별도 컨테이너에서, 서버와 같은 네트워크로
docker run --rm --network container:alpi -v "$PWD":/app:ro afterlight-pi-sim sh -c '
  python tools/demo_seed.py http://localhost:8000 tk --device esp32-01 --device-token esp32-fixed-token-01 >/dev/null &&
  python tools/loadtest.py http://localhost:8000 --users 100 --admin tk --people 5000 --device esp32-01 --device-token esp32-fixed-token-01'
docker rm -f alpi >/dev/null
