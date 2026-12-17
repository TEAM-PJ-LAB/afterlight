# 라즈베리파이 4 흉내: Debian 12(=Raspberry Pi OS Bookworm) arm64 + 파이썬 3.11 + 허브 패키지
# CPU·메모리 제한은 docker run 옵션으로, SD 카드 확정 쓰기 지연은 SIM_FSYNC_MS(sitecustomize.py)로.
FROM python:3.11-slim-bookworm
COPY requirements-hub.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt httpx pytest
COPY tools/lowspec/sitecustomize.py /sim/sitecustomize.py
ENV PYTHONPATH=/sim PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
