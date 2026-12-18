"""시연 준비: 출발 지점에서 도보 약 dist m 떨어진 가게 n곳(서로 gap m 이상 떨어진 다른 건물)을 참여 가게로 등록한다.

    python tools/demo_seed.py http://localhost:8000 ADMIN_TOKEN            # S2 기본: 900m, 전체 10·사용 중 7
    python tools/demo_seed.py http://localhost:8000 ADMIN_TOKEN --device esp32-01

S2 기본값(12/18 다시 맞춤, docs/ENGINE.md 12장): 실제 도보 거리에서 퇴장 5,000명, 도보 900m 가게 5곳,
빈 테이블 3개. 이탈 계산·배분 방식 네 가지, 퇴장 ±15%, 사장님 입력 ±1에서 모두 보상 켬·5곳 배정·
1순위 5명 모두 다름·보상 1원당 증분 매출 점추정 2원 이상(모델 추정, 다시 고르는 횟수 5번이면 2.47원.
다른 가정에 대한 민감도는 docs/ENGINE.md 13장).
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


def spread_pick(stores: list, dist: float, n: int, gap: float) -> list:
    """도보 거리가 dist에 가까운 순서로, 이미 고른 가게와 gap m 이상 떨어진 가게만 n곳(위경도 평면 근사)."""
    import math
    out = []
    for s in sorted(stores, key=lambda s: abs(s['dist'] - dist)):
        if all(math.hypot((s['lon'] - t['lon']) * 88200, (s['lat'] - t['lat']) * 110540) >= gap for t in out):
            out.append(s)
        if len(out) == n:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('base'); ap.add_argument('token')
    ap.add_argument('--area', default='ddp'); ap.add_argument('--n', type=int, default=5)
    ap.add_argument('--dist', type=float, default=900); ap.add_argument('--total', type=int, default=10)
    ap.add_argument('--used', type=int, default=7); ap.add_argument('--hours', default='00:00-23:59')
    ap.add_argument('--gap', type=float, default=30, help='시연 가게끼리 최소 거리(m). 같은 건물만 뽑히지 않게')
    ap.add_argument('--device', default='', help='이 id의 ESP32 단말을 첫 가게에 묶는다')
    ap.add_argument('--device-token', default='', help='펌웨어 config.h의 DEVICE_TOKEN과 같은 값(12~64자). 주면 다시 묶어도 토큰이 그대로')
    a = ap.parse_args()
    stores = call(a.base, a.token, 'GET', f'/api/board/stores?area={a.area}')['stores']
    pick = spread_pick(stores, a.dist, a.n, a.gap)
    f, t = a.hours.split('-')
    for s in pick:
        r = call(a.base, a.token, 'POST', f"/api/admin/stores/{s['id']}/register",
                 {'total': a.total, 'used': a.used, 'open_from': f, 'open_to': t})
        print(f"{s['name']}\t{s['dist']}m\t{r['owner_url']}")
    if a.device:
        body = {'device_id': a.device, 'store_id': pick[0]['id']}
        if a.device_token:
            body['token'] = a.device_token
        r = call(a.base, a.token, 'POST', '/api/admin/devices', body)
        if r.get('kept'):
            print(f"단말 {a.device} → {pick[0]['name']}  토큰은 그대로(이미 등록된 단말, config.h 바꿀 필요 없음)")
        else:
            print(f"단말 {a.device} → {pick[0]['name']}  토큰: {r['token']}")
        if not a.device_token and not r.get('kept'):
            print('!! 단말 토큰이 새로 발급됐다. 예전 토큰은 이제 거절된다(단말 LED가 빠르게 계속 깜빡임).')
            print('!! config.h의 DEVICE_TOKEN을 위 토큰으로 바꾸고 펌웨어를 다시 올리거나,')
            print('!! 다음부터는 --device-token <config.h의 값> 으로 실행해 토큰을 고정할 것.')


if __name__ == '__main__':
    main()
