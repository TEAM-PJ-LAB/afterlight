"""검증 T6: 시민 N명이 동시에 세션 → 추천 → 선택 → 내 상태를 부르고, 단말이 1초마다 +/−를 보낸다.

    python tools/loadtest.py http://afterlight.local:8000 --users 100 --admin 관리토큰 --people 3000
    python tools/loadtest.py ... --device esp32-01 --device-token 기기토큰

통과 기준(PRD T6): 추천 응답 p95 1초 이내, 오류 0.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import statistics
import sys
import time

import httpx

SSL = ssl.create_default_context()   # 클라이언트마다 새로 만들면 시험 쪽 CPU가 막혀 서버 지연처럼 보인다


async def citizen(base: str, i: int, origin: str, lat: list, errors: list):
    ip = {'CF-Connecting-IP': f'10.77.{i // 250}.{i % 250 + 1}'}   # 사람마다 다른 폰(다른 IP)으로 본다
    async with httpx.AsyncClient(base_url=base, timeout=10, headers=ip, verify=SSL) as c:
        try:
            r = await c.post('/api/session')
            r.raise_for_status()
            t = time.perf_counter()
            r = await c.get('/api/offers', params={'origin': origin})
            lat.append(time.perf_counter() - t)
            r.raise_for_status()
            o = r.json()
            if o['status'] == 'offered':
                r = await c.post(f"/api/offers/{o['offer_id']}/choose", json={'store_id': o['stores'][0]['store_id']})
                if r.status_code not in (200, 409):      # 409 taken은 정상 흐름(다른 사람이 먼저 고름)
                    errors.append(('choose', r.status_code, r.text[:80]))
            r = await c.get('/api/me')
            r.raise_for_status()
        except Exception as e:  # noqa: BLE001
            errors.append(('citizen', i, repr(e)[:120]))


async def device(base: str, dev: str, token: str, stop: asyncio.Event, errors: list, sent: list):
    """sent에 누름마다 응답 시간(초)을 넣는다."""
    seq = int(time.time())                     # 이전 시험과 겹치지 않는 시작 번호
    async with httpx.AsyncClient(base_url=base, timeout=5, headers={'X-Device-Token': token}, verify=SSL) as c:
        d = 1
        while not stop.is_set():
            seq += 1
            t = time.perf_counter()
            r = await c.post('/api/device/tables', json={'device_id': dev, 'delta': d, 'seq': seq})
            if r.status_code != 200:
                errors.append(('device', r.status_code, r.text[:80]))
            sent.append(time.perf_counter() - t)
            d = -d
            await asyncio.sleep(1)


async def main(a) -> int:
    base = a.base.rstrip('/')
    if a.admin:
        async with httpx.AsyncClient(base_url=base, timeout=30, headers={'X-Admin-Token': a.admin}, verify=SSL) as c:
            r = await c.post('/api/admin/waves', json={'area': a.area, 'origin': a.origin, 'people': a.people})
            r.raise_for_status()
            w = r.json()
            print(f"회차 {w['id']}: 보상 {'켬' if w['reward_on'] else '끔'}, 배정 {sum(x['planned'] for x in w['alloc'])}팀")
    lat, errors, sent = [], [], []
    stop = asyncio.Event()
    dev = asyncio.create_task(device(base, a.device, a.device_token, stop, errors, sent)) if a.device else None
    await asyncio.sleep(0)
    t0 = time.perf_counter()
    await asyncio.gather(*(citizen(base, i, a.origin, lat, errors) for i in range(a.users)))
    total = time.perf_counter() - t0
    if dev:
        await asyncio.sleep(max(0.0, 5 - total))
        stop.set()
        await dev
    lat.sort()
    p95 = lat[int(0.95 * (len(lat) - 1))] if lat else float('nan')
    out = {'users': a.users, 'done': len(lat), 'errors': len(errors), 'p50_s': round(statistics.median(lat), 3) if lat else None,
           'p95_s': round(p95, 3), 'max_s': round(lat[-1], 3) if lat else None, 'total_s': round(total, 2),
           'device_presses': len(sent), 'device_max_s': round(max(sent), 3) if sent else None}
    print(json.dumps(out, ensure_ascii=False))
    for e in errors[:10]:
        print('오류', e)
    ok = not errors and len(lat) == a.users and p95 <= 1.0
    print('T6 통과' if ok else 'T6 실패')
    return 0 if ok else 1


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('base')
    ap.add_argument('--users', type=int, default=100)
    ap.add_argument('--area', default='ddp')
    ap.add_argument('--origin', default='ddp')
    ap.add_argument('--admin', default='', help='주면 시작 전에 회차를 연다')
    ap.add_argument('--people', type=int, default=3000)
    ap.add_argument('--device', default='')
    ap.add_argument('--device-token', default='')
    sys.exit(asyncio.run(main(ap.parse_args())))
