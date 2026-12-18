"""AFTERLIGHT 수신부 예시 (DEVICE_SETUP_API.md v1.0 기준)

두 가지로 쓴다.
  1) serve : 허브 없이 단말을 시험하는 작은 서버. 단말이 보낸 값을 CSV 파일에 쌓는다.
             python receiver_example.py serve --port 8000
             (휴대폰 GPS까지 시험하려면 https가 필요: cloudflared tunnel --url http://localhost:8000)
  2) pull  : 다른 곳·다른 Wi-Fi의 기기가 허브(또는 위 서버)에서 CSV를 받아 반영하는 예시.
             python receiver_example.py pull https://<허브 주소> --admin <운영자 토큰> --every 5

실제 서비스는 라즈베리파이 허브(afterlight/api.py)가 같은 규약으로 받는다. 이 파일은 예시다.
필요한 것: pip install fastapi uvicorn requests
"""

import argparse
import csv
import hashlib
import io
import os
import secrets
import time
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
REPORT_FIELDS = ['device_id', 'store_id', 'seq', 'event', 'used', 'total', 'free', 'turnaway',
                 'lat', 'lon', 'rssi', 'uptime_s', 'fw']
CODE_CHARS = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _now_iso() -> str:
    return datetime.now(KST).isoformat(timespec='seconds')


# ======================================================================
# 1) serve: 단말 시험용 수신 서버
# ======================================================================
def make_app(data_dir: str, public_base: str = ''):
    from fastapi import FastAPI, Header, HTTPException, Request
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

    os.makedirs(data_dir, exist_ok=True)
    reports_csv = os.path.join(data_dir, 'device_reports.csv')
    app = FastAPI(title='AFTERLIGHT receiver example')
    pending: dict[str, dict] = {}      # code -> 연결 대기 단말
    devices: dict[str, dict] = {}      # device_id -> 연결된 단말(가게 값 포함)

    def base(req: Request) -> str:
        return public_base.rstrip('/') or str(req.base_url).rstrip('/')

    def by_token(device_id: str, token: str) -> dict:
        d = devices.get(device_id)
        if not d or not secrets.compare_digest(d['token_hash'], _h(token or '')):
            raise HTTPException(401, 'bad_device_token')
        return d

    def config_of(d: dict, req: Request, token: str | None = None) -> dict:
        c = {k: d[k] for k in ('store_id', 'store_name', 'lat', 'lon', 'total', 'used')}
        c['public_base'] = base(req)
        if token:
            c['device_token'] = token
        return c

    @app.post('/api/device/hello')
    async def hello(req: Request):
        b = await req.json()
        dev, claim = str(b.get('device_id', '')), str(b.get('claim', ''))
        if not dev or len(claim) < 10:
            raise HTTPException(422, 'bad_hello')
        for code, p in pending.items():                       # 같은 단말·같은 claim → 같은 코드
            if p['device_id'] == dev and p['claim_hash'] == _h(claim):
                return {'setup_url': f'{base(req)}/S/{code}', 'public_base': base(req), 'paired': False}
        for code in [c for c, p in pending.items() if p['device_id'] == dev]:
            pending.pop(code)                                 # claim이 바뀜 = 새로 시작
        code = ''.join(secrets.choice(CODE_CHARS) for _ in range(6))
        pending[code] = {'device_id': dev, 'claim_hash': _h(claim), 'fw': b.get('fw'),
                         'display': bool(b.get('display')), 'status': 'waiting_store', 'token': None,
                         'ready_at': 0.0, 'created': time.time()}
        print(f'[hello] {dev} → 설정 주소 {base(req)}/S/{code}')
        return {'setup_url': f'{base(req)}/S/{code}', 'public_base': base(req), 'paired': False}

    @app.get('/S/{code}')
    @app.get('/s/{code}')
    def short(code: str):
        return RedirectResponse(f'/setup?code={code.upper()}', 302)

    @app.get('/setup', response_class=HTMLResponse)
    def setup_page(code: str):
        # 예시라 가게 코드를 그대로 가게 id로 쓴다(실제 허브는 가게 토큰을 확인)
        return f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>가게 단말 설정</title><body style="font-family:sans-serif;max-width:420px;margin:20px auto;padding:0 14px">
<h2>가게 단말 설정</h2><p>연결 코드 <b>{code}</b></p>
<label>가게 코드<br><input id=sc style="width:100%;padding:8px"></label><br><br>
<label>전체 테이블<br><input id=t type=number value=10 style="width:100%;padding:8px"></label><br><br>
<label>지금 사용 중<br><input id=u type=number value=0 style="width:100%;padding:8px"></label><br><br>
<button onclick=loc() style="padding:10px;width:100%">현재 위치 가져오기</button><p id=lp>위치 없음</p>
<button onclick=done() style="padding:10px;width:100%">설정 완료</button><p id=m></p>
<script>let la=null,lo=null,ac=null;
function loc(){{navigator.geolocation.getCurrentPosition(p=>{{la=p.coords.latitude;lo=p.coords.longitude;ac=p.coords.accuracy;
document.getElementById('lp').innerText=la.toFixed(6)+', '+lo.toFixed(6)+' (±'+Math.round(ac)+'m)'}},
e=>document.getElementById('lp').innerText='위치를 못 받음: '+e.message+' (https 주소인지 확인)',{{enableHighAccuracy:true,timeout:10000}})}}
async function done(){{const r=await fetch('/api/setup/{code}/complete',{{method:'POST',headers:{{'Content-Type':'application/json'}},
body:JSON.stringify({{store_code:document.getElementById('sc').value,lat:la,lon:lo,accuracy_m:ac,
total:+document.getElementById('t').value,used:+document.getElementById('u').value}})}});
document.getElementById('m').innerText=r.ok?'완료. 단말 화면이 바뀔 때까지 몇 초 기다리세요.':'실패: '+await r.text()}}</script>"""

    @app.post('/api/setup/{code}/complete')
    async def complete(code: str, req: Request):
        p = pending.get(code.upper())
        if not p:
            raise HTTPException(404, 'unknown_code')
        b = await req.json()
        sc = str(b.get('store_code', '')).strip()
        total, used = int(b.get('total') or 0), int(b.get('used') or 0)
        if not sc or not 1 <= total <= 500 or not 0 <= used <= total:
            raise HTTPException(422, 'bad_setup')
        lat, lon = b.get('lat'), b.get('lon')
        token = secrets.token_urlsafe(16)
        devices[p['device_id']] = {'token_hash': _h(token), 'store_id': sc, 'store_name': sc,
                                   'lat': float(lat) if lat is not None else 0.0,
                                   'lon': float(lon) if lon is not None else 0.0,
                                   'total': total, 'used': used, 'last_seq': -1, 'turnaway': 0, 'seen': _now_iso()}
        p.update(status='ready', token=token, ready_at=time.time())
        print(f'[setup] {p["device_id"]} → 가게 {sc} 위치 {lat},{lon} 테이블 {used}/{total}')
        return {'ok': True, 'store_id': sc, 'name': sc}

    @app.get('/api/device/config')
    def config(req: Request, device_id: str, claim: str = '', x_device_token: str = Header('')):
        if x_device_token:                                    # 연결 뒤: 토큰으로
            return config_of(by_token(device_id, x_device_token), req)
        for code, p in list(pending.items()):                 # 연결 중: claim으로
            if p['device_id'] != device_id or p['claim_hash'] != _h(claim):
                continue
            if p['status'] == 'waiting_store':
                return JSONResponse({'status': 'pending'}, 202)
            if time.time() - p['ready_at'] > 600:              # 토큰은 10분만 다시 준다
                pending.pop(code)
                break
            p['status'] = 'delivered'
            return config_of(devices[device_id], req, p['token'])
        raise HTTPException(404, 'unknown_device')

    @app.post('/api/device/report')
    async def report(req: Request, x_device_token: str = Header('')):
        line = (await req.body()).decode('utf-8', 'replace').strip()
        rows = list(csv.reader([line]))
        if len(rows) != 1 or len(rows[0]) != len(REPORT_FIELDS):
            raise HTTPException(422, 'bad_csv')
        r = dict(zip(REPORT_FIELDS, rows[0]))
        try:
            seq, used, total, turn = int(r['seq']), int(r['used']), int(r['total']), int(r['turnaway'])
        except ValueError:
            raise HTTPException(422, 'bad_csv_number')
        d = by_token(r['device_id'], x_device_token)
        if not 1 <= total <= 500 or not 0 <= used <= total:
            raise HTTPException(422, 'bad_tables')
        dup = seq <= d['last_seq']
        if not dup:
            d.update(total=total, used=used, last_seq=seq, turnaway=turn)
        d['seen'] = _now_iso()
        new = not os.path.exists(reports_csv)
        with open(reports_csv, 'a', newline='', encoding='utf-8') as f:   # CSV에 쌓기
            w = csv.writer(f)
            if new:
                w.writerow(['received_at'] + REPORT_FIELDS + ['store_id_hub', 'duplicate'])
            w.writerow([_now_iso()] + [r[k] for k in REPORT_FIELDS] + [d['store_id'], int(dup)])
        print(f'[report] {line}{"  (중복)" if dup else ""}')
        return {'store': d['store_name'], 'total': d['total'], 'used': d['used'],
                'free': d['total'] - d['used'], 'incoming': 0, 'wave_on': False,
                'public_base': base(req), 'duplicate': dup}

    @app.get('/api/device/state')
    def state(req: Request, device_id: str, x_device_token: str = Header('')):
        d = by_token(device_id, x_device_token)
        d['seen'] = _now_iso()
        return {'store': d['store_name'], 'total': d['total'], 'used': d['used'], 'incoming': 0,
                'wave_on': False, 'public_base': base(req)}

    @app.get('/api/export/device_reports.csv', response_class=PlainTextResponse)
    def export_reports():
        if not os.path.exists(reports_csv):
            return ''
        with open(reports_csv, encoding='utf-8') as f:
            return f.read()

    @app.get('/api/export/stores.csv', response_class=PlainTextResponse)
    def export_stores():
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(['store_id', 'name', 'area', 'lat', 'lon', 'total', 'used', 'free', 'updated_at',
                    'device_id', 'device_seen_at', 'turnaway_total'])
        for dev, d in devices.items():
            w.writerow([d['store_id'], d['store_name'], '', d['lat'], d['lon'], d['total'], d['used'],
                        d['total'] - d['used'], d['seen'], dev, d['seen'], d['turnaway']])
        return out.getvalue()

    return app


# ======================================================================
# 2) pull: 다른 곳의 기기가 CSV를 받아 반영
# ======================================================================
def pull(base: str, admin: str, every: float, out_path: str):
    import requests
    last: dict[str, tuple] = {}
    print(f'[pull] {base}/api/export/stores.csv 를 {every}초마다 받아 {out_path}에 반영')
    while True:
        try:
            r = requests.get(base.rstrip('/') + '/api/export/stores.csv', headers={'X-Admin-Token': admin},
                             timeout=10)
            r.raise_for_status()
            rows = list(csv.DictReader(io.StringIO(r.text)))
            for row in rows:                                   # 바뀐 가게만 알린다
                key = (row['total'], row['used'])
                if last.get(row['store_id']) != key:
                    print(f"[반영] {row['name']}({row['store_id']}) 사용 {row['used']}/{row['total']} "
                          f"빈자리 {row['free']} 위치 {row['lat']},{row['lon']}")
                    last[row['store_id']] = key
            tmp = out_path + '.tmp'                            # 받은 CSV를 그대로 저장(원자적으로 바꿈)
            with open(tmp, 'w', encoding='utf-8', newline='') as f:
                f.write(r.text)
            os.replace(tmp, out_path)
            # 여기서 자기 쪽 시스템에 반영하면 된다(예: 지도 갱신, DB 넣기)
        except Exception as e:  # noqa: BLE001
            print(f'[pull] 실패: {e} — {every}초 뒤 다시')
        time.sleep(every)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('serve')
    s.add_argument('--port', type=int, default=8000)
    s.add_argument('--data', default='receiver_data')
    s.add_argument('--public-base', default='', help='터널 주소(https://...). 비우면 요청 주소')
    p = sub.add_parser('pull')
    p.add_argument('base')
    p.add_argument('--admin', default='')
    p.add_argument('--every', type=float, default=5)
    p.add_argument('--out', default='stores_latest.csv')
    a = ap.parse_args()
    if a.cmd == 'serve':
        import uvicorn
        uvicorn.run(make_app(a.data, a.public_base), host='0.0.0.0', port=a.port)
    else:
        pull(a.base, a.admin, a.every, a.out)


if __name__ == '__main__':
    main()
