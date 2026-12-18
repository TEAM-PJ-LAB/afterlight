"""행사 끝난 직후 시연: 녹화의 그 시각으로 맞추고, 단말을 묶고, 회차를 연다. 서버를 켠 뒤 이 명령 하나.

    python3 tools/after_event.py                      # 12/18 19:00(DDP 인구 정점 직후), 퇴장 인원은 실제 데이터로
    python3 tools/after_event.py --people 5000        # 시각·주변 인구는 실제, 퇴장 인원만 '행사 피크 가정'
    python3 tools/after_event.py --time "2026-12-18 19:30"

12/18 DDP 인구(서울시 실시간 도시데이터): 19:00 약 5,750명(정점) → 21:00 약 3,250명.
실제 데이터의 퇴장 제안은 19:00에 450명이라 보상은 꺼지고(1,500명 미만) 가까운 가게 추천만 나온다.
--people 5000이면 보상이 켜지고 시민마다 1순위가 갈린다.

관리 토큰은 data/secrets.json에서 읽는다(없으면 --admin). 참여 가게가 없으면 tools/demo_seed.py를 먼저.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://localhost:8000')
    ap.add_argument('--admin', default='')
    ap.add_argument('--time', default='2026-12-18 19:00', help='녹화에서 행사 끝난 시각')
    ap.add_argument('--people', type=int, default=None, help='퇴장 인원. 비우면 실제 인구로 계산')
    ap.add_argument('--area', default='ddp')
    ap.add_argument('--origin', default='ddp')
    ap.add_argument('--device', default='esp8266-01')
    ap.add_argument('--device-token', default='esp8266-fixed-token-01')
    a = ap.parse_args()

    tok = a.admin or os.environ.get('AFTERLIGHT_ADMIN_TOKEN', '')
    if not tok:
        try:
            tok = json.load(open(os.path.join(ROOT, 'data', 'secrets.json'))).get('admin_token', '')
        except OSError:
            pass
    if not tok:
        sys.exit('관리 토큰이 없습니다. --admin <토큰> 으로 넣어 주세요(서버를 켤 때 화면에 나옴).')

    def call(method, path, body=None):
        req = urllib.request.Request(a.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Content-Type': 'application/json', 'X-Admin-Token': tok})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            sys.exit(f'실패 {method} {path}: {e.code} {e.read().decode(errors="replace")}')
        except urllib.error.URLError as e:
            sys.exit(f'서버에 연결하지 못했습니다({a.base}). 먼저 python3 main.py --run 으로 켜 주세요. ({e.reason})')

    stores = [s for s in call('GET', f'/api/admin/stores?area={a.area}') if s['registered']]
    if not stores:
        sys.exit(f'참여 가게가 없습니다. 먼저:\n  python3 tools/demo_seed.py {a.base} {tok} '
                 f'--device {a.device} --device-token {a.device_token}')
    print(f'[1] 참여 가게 {len(stores)}곳: ' + ', '.join(f"{s['name']}({s['used']}/{s['total']})" for s in stores))

    if a.device:
        d = call('POST', '/api/admin/devices', {'device_id': a.device, 'store_id': stores[0]['id'], 'token': a.device_token})
        print(f"[2] 단말 {d['device_id']} → {stores[0]['name']} (토큰 {a.device_token})")

    r = call('POST', '/api/admin/replay', {'start': a.time, 'speed': 1})
    print(f"[3] 시계: 녹화 {r['time']}부터 재생(1배속)")

    w = call('POST', '/api/admin/waves', {'area': a.area, 'origin': a.origin, 'people': a.people})
    s = call('GET', f'/api/admin/suggest?area={a.area}')
    src = '직접 넣음(행사 피크 가정)' if a.people is not None else '실제 인구로 계산'
    print(f"[4] 회차 열림: 퇴장 {w['people']:,}명({src}), 보상 {'켬' if w['reward_on'] else '끔(붐비지 않음 = 보상비 0원)'}")
    if s.get('now') is not None:
        print(f"    DDP 인구 지금 {s['now']:,.0f}명 → 1시간 뒤 예측 {s.get('fcst_1h', 0):,.0f}명 ({s.get('time')})")

    q = call('GET', f'/api/board/qr?area={a.area}')
    for o in q['origins']:
        print(f"[5] 시민 QR: {o['url']}   (상황판 {a.base}/board?area={a.area} 오른쪽 아래)")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
