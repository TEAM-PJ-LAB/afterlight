"""시연 준비: 출발 지점에서 약 dist m 떨어진 가게 n곳을 참여 가게로 등록하고 사장님 링크를 찍는다.

    python tools/demo_seed.py http://localhost:8000 ADMIN_TOKEN --area ddp --n 5 --dist 700 --total 10 --used 8
"""
from __future__ import annotations

import argparse
import json
import urllib.request


def call(base, token, method, path, body=None):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json', 'X-Admin-Token': token})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('base'); ap.add_argument('token')
    ap.add_argument('--area', default='ddp'); ap.add_argument('--n', type=int, default=5)
    ap.add_argument('--dist', type=float, default=700); ap.add_argument('--total', type=int, default=10)
    ap.add_argument('--used', type=int, default=8); ap.add_argument('--hours', default='00:00-23:59')
    ap.add_argument('--device', default='', help='이 id의 ESP32 단말을 첫 가게에 묶는다')
    a = ap.parse_args()
    stores = call(a.base, a.token, 'GET', f'/api/board/stores?area={a.area}')['stores']
    pick = sorted(stores, key=lambda s: abs(s['dist'] - a.dist))[:a.n]
    f, t = a.hours.split('-')
    for s in pick:
        r = call(a.base, a.token, 'POST', f"/api/admin/stores/{s['id']}/register",
                 {'total': a.total, 'used': a.used, 'open_from': f, 'open_to': t})
        print(f"{s['name']}\t{s['dist']}m\t{r['owner_url']}")
    if a.device:
        r = call(a.base, a.token, 'POST', '/api/admin/devices', {'device_id': a.device, 'store_id': pick[0]['id']})
        print(f"단말 {a.device} → {pick[0]['name']}  토큰: {r['token']}")


if __name__ == '__main__':
    main()
