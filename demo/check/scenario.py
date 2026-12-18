"""S2 시연 시나리오(대조용): demo_seed.py → S2 설정 → 회차 → 손님 5명 → 방문 확인 → 단말 −1(+중복)
→ ESP8266 QR 연결(hello → 설정 화면 → config) → CSV 보고(+중복) → 추천 지도 → CSV 내보내기."""
import asyncio, json, math

ADMIN, DEV_TOKEN = 'parity-admin-token', 'esp32-demo-token-0001'
_rid = [0]


async def call(pi, method, path, body=None, headers=(), ip='10.0.0.9', cookie=None, raw=None):
    _rid[0] += 1
    out, buf = {}, []
    hs = ([] if raw is not None else [['content-type', 'application/json']]) + [*headers] + ([['cookie', cookie]] if cookie else [])
    p, _, q = path.partition('?')
    await pi.request(str(_rid[0]), ip, method, p, q, json.dumps(hs), raw if raw is not None else json.dumps(body) if body is not None else '',
                     lambda st, h: out.update(status=st, headers=json.loads(h)), lambda t, more: buf.append(t))
    t = ''.join(buf)
    return out['status'], (json.loads(t) if t[:1] and t[0] in '{[' else t), out['headers']   # 302 등 빈 본문은 그대로


def spread_pick(stores, dist, n, gap):            # tools/demo_seed.py 그대로
    out = []
    for s in sorted(stores, key=lambda s: abs(s['dist'] - dist)):
        if all(math.hypot((s['lon'] - t['lon']) * 88200, (s['lat'] - t['lat']) * 110540) >= gap for t in out):
            out.append(s)
        if len(out) == n:
            break
    return out


async def run(pi):
    A = [['x-admin-token', ADMIN]]
    r = {}
    st, b, _ = await call(pi, 'GET', '/api/board/stores?area=ddp', headers=A)
    pick = spread_pick(b['stores'], 900, 5, 30)
    owners = {}
    for s in pick:
        st, x, _ = await call(pi, 'POST', f"/api/admin/stores/{s['id']}/register", {'total': 10, 'used': 7, 'open_from': '00:00', 'open_to': '23:59'}, A)
        owners[s['id']] = x['owner_url'].rsplit('/', 1)[1]
    r['pick'] = [[s['name'], s['dist']] for s in pick]
    st, x, _ = await call(pi, 'POST', '/api/admin/devices', {'device_id': 'esp32-01', 'store_id': pick[0]['id'], 'token': DEV_TOKEN}, A)
    r['bind'] = st
    st, x, _ = await call(pi, 'POST', '/api/admin/preset', {'name': 's2', 'area': 'ddp'}, A)
    st, w, _ = await call(pi, 'POST', '/api/admin/waves', {'area': 'ddp', 'origin': 'ddp', 'people': 5000}, A)
    r['wave'] = {k: w[k] for k in ('reward_on', 'people', 'teams', 'comply', 'unmet')} | {
        'loss_none': round(w['loss_none'], 6), 'loss_with': round(w['loss_with'], 6),
        'alloc': sorted([a['store_id'][-5:], a['planned']] for a in w['alloc'])}
    cookies = []
    for i in range(5):
        st, x, h = await call(pi, 'POST', '/api/session', ip=f'10.0.1.{i + 1}')
        cookies.append([v for k, v in h if k == 'set-cookie'][0].split(';')[0])
    offers = await asyncio.gather(*[call(pi, 'GET', '/api/offers?origin=ddp', ip=f'10.0.1.{i + 1}', cookie=c) for i, c in enumerate(cookies)])
    firsts = [o[1]['stores'][0]['store_id'] for o in offers]
    r['offers_status'] = [o[0] for o in offers]
    r['first_distinct'] = len(set(firsts))
    r['rewards'] = sorted(round(o[1]['stores'][0]['reward']) for o in offers)
    codes = []
    for (st, o, _), c in zip(offers, cookies):
        st, x, _ = await call(pi, 'POST', f"/api/offers/{o['offer_id']}/choose", {'store_id': o['stores'][0]['store_id']}, cookie=c)
        codes.append((x['chosen_store'], x['code']))
    r['codes'] = [len(c) for _, c in codes]
    paid = []
    for sid, code in codes:
        st, x, _ = await call(pi, 'POST', '/api/store/visits', {'code': code, 'result': 'seated'}, [['x-store-token', owners[sid]]])
        paid.append([st, round(x.get('reward', 0))])
    r['paid'] = paid
    D = [['x-device-token', DEV_TOKEN]]
    a = await call(pi, 'POST', '/api/device/tables', {'device_id': 'esp32-01', 'delta': -1, 'seq': 1}, D)
    b2 = await call(pi, 'POST', '/api/device/tables', {'device_id': 'esp32-01', 'delta': -1, 'seq': 1}, D)
    bad = await call(pi, 'POST', '/api/device/tables', {'device_id': 'esp32-01', 'delta': 1, 'seq': 2}, [['x-device-token', 'wrong-token-xxxx']])
    r['device'] = [a[0], a[1], b2[0], b2[1], bad[0]]
    st, s, _ = await call(pi, 'GET', '/api/board/state?area=ddp')
    k = s['kpi']
    r['kpi'] = {key: (round(v, 4) if isinstance(v, float) else v) for key, v in k.items() if not isinstance(v, (dict, list))}
    st, q, _ = await call(pi, 'GET', '/api/qr.svg?d=123456')
    r['qr'] = [st, q[:5]]
    # ---- ESP8266 단말 QR 연결 (docs/DEVICE_SETUP_API.md) ----
    dev, claim, E = 'esp8266-3c71bf', 'AbCdEfGh2345', []
    st, h, _ = await call(pi, 'POST', '/api/device/hello', {'device_id': dev, 'claim': claim, 'fw': 'esp8266-1.0.2', 'display': True}, ip='172.30.1.41')
    code = h['setup_url'].rsplit('/S/', 1)[1]
    E.append([st, h['setup_url'].startswith('https://demo.afterlight/S/'), len(code), h['paired']])
    st, x, hd = await call(pi, 'GET', f'/S/{code.lower()}')
    E.append([st, dict(hd).get('location')  == f'/setup?code={code}'])
    E.append(list((await call(pi, 'GET', f'/api/device/config?device_id={dev}&claim={claim}', ip='172.30.1.41'))[:2]))
    st, x, _ = await call(pi, 'GET', f'/api/setup/{code}')
    E.append([st, x['status'], x['display']])
    st, x, _ = await call(pi, 'POST', f'/api/setup/{code}/store', {'store_code': owners[pick[0]['id']]})
    E.append([st, x['name'], x['total'], x['used']])
    lat, lon = x['lat'] + 0.00003, x['lon'] - 0.00002
    st, x, _ = await call(pi, 'POST', f'/api/setup/{code}/complete', {'store_code': owners[pick[0]['id']], 'lat': lat, 'lon': lon, 'accuracy_m': 11, 'total': 10, 'used': 7})
    E.append([st, x['ok'], x['name']])
    st, c, _ = await call(pi, 'GET', f'/api/device/config?device_id={dev}&claim={claim}', ip='172.30.1.41')
    tok = c.pop('device_token')
    E.append([st, len(tok) > 10, c['store_name'], round(c['lat'], 6) == round(lat, 6), c['total'], c['used'], c['public_base']])
    st, x, _ = await call(pi, 'GET', f'/api/setup/{code}/status')
    E.append([st, x['status']])
    D = [['x-device-token', tok], ['content-type', 'text/csv']]
    line = lambda seq, ev, used: f'{dev},{c["store_id"]},{seq},{ev},{used},10,{10 - used},0,{lat:.6f},{lon:.6f},-47,12,esp8266-1.0.2'
    for seq, ev, used in ((1, 'paired', 7), (2, 'in', 8), (2, 'in', 8), (3, 'out', 6)):
        st, x, _ = await call(pi, 'POST', '/api/device/report', None, D, ip='172.30.1.41', raw=line(seq, ev, used))
        E.append([st, x['used'], x['total'], x['free'], x['duplicate']])
    E.append((await call(pi, 'POST', '/api/device/report', None, D, raw='a,b,c'))[0])
    E.append((await call(pi, 'POST', '/api/device/report', None, [['x-device-token', 'wrong-token-xxxx']], raw=line(9, 'in', 7)))[0])
    st, x, _ = await call(pi, 'GET', f'/api/device/state?device_id={dev}', headers=[['x-device-token', tok]])
    E.append([st, x['total'], x['used'], x['public_base']])
    st, m, _ = await call(pi, 'GET', '/api/map/state?area=ddp&origin=ddp')
    E.append([st, len(m['recommend']), [round(g['lat'], 6) == round(lat, 6) for g in m['gps']]])
    st, t, _ = await call(pi, 'GET', '/api/export/device_reports.csv', headers=A)
    rows = t.strip().splitlines()
    E.append([st, len(rows), rows[0], [l.split(',')[4] for l in rows[1:]]])
    st, t, _ = await call(pi, 'GET', '/api/export/stores.csv', headers=A)
    E.append([st, len(t.strip().splitlines()), [l.split(',')[6] for l in t.strip().splitlines()[1:] if l.startswith(c['store_id'])]])
    r['esp8266'] = E
    return r
