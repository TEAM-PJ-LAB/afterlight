"""ESP8266 단말 QR 연결·CSV 보고(docs/DEVICE_SETUP_API.md v1.0)와 추천 지역 지도(/api/map/state)."""
import csv
import io
import os
import re

from conftest import ADMIN, demo_stores

H = {'X-Admin-Token': ADMIN}
DEV, CLAIM = 'esp8266-1a2b3c', 'Ab3dE5fG7hJk'
HEADER = ('received_at,device_id,store_id,seq,event,used,total,free,turnaway,lat,lon,rssi,uptime_s,fw,store_id_hub')


def hello(client, claim=CLAIM, dev=DEV, ip='10.0.0.1', display=True):
    return client.post('/api/device/hello', json={'device_id': dev, 'claim': claim, 'fw': 'esp8266-1.0.0',
                                                   'display': display}, headers={'cf-connecting-ip': ip})


def code_of(r):
    return r.json()['setup_url'].rsplit('/S/', 1)[1]


def pair(client, hub, total=10, used=3, lat=37.5665, lon=127.0094):
    """hello → 휴대폰 설정 → 단말이 설정을 받음. (store_id, 가게 토큰, 단말 토큰, 연결 코드)"""
    sid, stok = demo_stores(hub, n=1, used=4)[0]
    code = code_of(hello(client))
    r = client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'lat': lat, 'lon': lon, 'accuracy_m': 12,
                                                         'total': total, 'used': used})
    assert r.status_code == 200, r.text
    c = client.get('/api/device/config', params={'device_id': DEV, 'claim': CLAIM})
    assert c.status_code == 200, c.text
    return sid, stok, c.json()['device_token'], code


def line(sid, seq, used=6, total=10, event='in'):
    return f'{DEV},{sid},{seq},{event},{used},{total},{total - used},3,37.566500,127.009400,-61,3605,esp8266-1.0.0'


def report(client, tok, body):
    return client.post('/api/device/report', content=body.encode(),
                       headers={'X-Device-Token': tok, 'Content-Type': 'text/csv'})


def test_hello_same_claim_same_code_new_claim_new_code(client):
    r1, r2 = hello(client), hello(client)
    assert r1.status_code == 200 and r1.json()['paired'] is False
    assert r1.json()['setup_url'] == r2.json()['setup_url']
    assert r1.json()['setup_url'].startswith(r1.json()['public_base'] + '/S/')
    c1 = code_of(r1)
    assert re.fullmatch(r'[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{6}', c1)
    c2 = code_of(hello(client, claim='ZZZZZZZZZZZZ'))
    assert c2 != c1
    assert client.get(f'/api/setup/{c1}').json()['status'] == 'expired'      # 공장 초기화 전 코드는 닫힘
    assert client.get(f'/api/setup/{c2.lower()}').json() == {'device_id': DEV, 'fw': 'esp8266-1.0.0',
                                                             'display': True, 'status': 'waiting_store'}
    assert hello(client, dev='ESP8266!').status_code == 422
    assert hello(client, claim='short').status_code == 422


def test_hello_rate_limit_per_ip(client):
    assert all(hello(client, ip='10.9.9.9').status_code == 200 for _ in range(30))
    assert hello(client, ip='10.9.9.9').status_code == 429
    assert hello(client, ip='10.9.9.8').status_code == 200


def test_short_url_redirects_to_setup(client):
    for p in ('S', 's'):
        r = client.get(f'/{p}/k7q2mx', follow_redirects=False)
        assert r.status_code == 302 and r.headers['location'] == '/setup?code=K7Q2MX'
    assert client.get('/setup?code=K7Q2MX').status_code == 200
    assert 'text/html' in client.get('/setup').headers['content-type']


def test_config_pending_then_token_then_purged(client, hub, clock):
    sid, stok = demo_stores(hub, n=1, used=4)[0]
    code = code_of(hello(client))
    q = {'device_id': DEV, 'claim': CLAIM}
    r = client.get('/api/device/config', params=q)
    assert (r.status_code, r.json()) == (202, {'status': 'pending'})
    assert client.get('/api/device/config', params={'device_id': DEV, 'claim': 'WRONGWRONG12'}).status_code == 404
    assert client.get('/api/device/config', params={'device_id': 'esp8266-ffffff', 'claim': CLAIM}).status_code == 404

    assert client.post(f'/api/setup/{code}/store', json={'store_code': 'nope'}).status_code == 401
    st = client.post(f'/api/setup/{code}/store', json={'store_code': stok}).json()
    assert st['store_id'] == sid and st['total'] == 10 and st['used'] == 4 and 37 < st['lat'] < 38
    assert client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'total': 5, 'used': 6}).status_code == 422
    assert client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'total': 5, 'used': 1,
                                                            'lat': 10.0, 'lon': 127.0}).status_code == 422
    ok = client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'lat': 37.5665, 'lon': 127.0094,
                                                          'accuracy_m': 12.5, 'total': 10, 'used': 3}).json()
    assert ok['ok'] and ok['store_id'] == sid
    assert client.get(f'/api/setup/{code}/status').json() == {'status': 'ready'}

    c = client.get('/api/device/config', params=q)
    assert c.status_code == 200
    j = c.json()
    tok = j['device_token']
    assert (j['store_id'], j['total'], j['used'], j['lat'], j['lon']) == (sid, 10, 3, 37.5665, 127.0094)
    assert j['public_base'] and j['store_name']
    assert client.get(f'/api/setup/{code}/status').json() == {'status': 'delivered'}
    assert client.get('/api/device/config', params=q).json()['device_token'] == tok      # 10분 안: 같은 토큰
    assert client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'total': 10}).status_code == 409

    clock.t += 601
    assert client.get('/api/device/config', params=q).status_code == 404               # 평문 토큰 지움
    assert hub.con.execute('SELECT COUNT(*) FROM pending_devices WHERE token_plain IS NOT NULL').fetchone()[0] == 0
    c2 = client.get('/api/device/config', params={'device_id': DEV}, headers={'X-Device-Token': tok}).json()
    assert 'device_token' not in c2 and c2['store_id'] == sid
    assert client.get('/api/device/config', params={'device_id': DEV}, headers={'X-Device-Token': 'x'}).status_code == 401
    assert code_of(hello(client)) != code                       # 토큰을 잃고 다시 인사하면 새 코드


def test_setup_without_location_uses_store_coords(client, hub):
    sid, stok = demo_stores(hub, n=1)[0]
    code = code_of(hello(client))
    assert client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'total': 8}).status_code == 200
    j = client.get('/api/device/config', params={'device_id': DEV, 'claim': CLAIM}).json()
    a = hub.areas['ddp']
    i = a.index[sid]
    assert (j['lat'], j['lon'], j['used'], j['total']) == (float(a.lat[i]), float(a.lon[i]), 0, 8)


def test_ready_not_picked_up_in_10_min_expires(client, hub, clock):
    sid, stok = demo_stores(hub, n=1)[0]
    code = code_of(hello(client))
    client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'total': 8})
    clock.t += 601
    assert client.get('/api/device/config', params={'device_id': DEV, 'claim': CLAIM}).status_code == 404
    assert client.get(f'/api/setup/{code}').json()['status'] == 'expired'
    assert client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'total': 8}).status_code == 410
    assert code_of(hello(client)) != code


def test_report_applies_dedups_and_writes_csv(client, hub, cfg):
    sid, _, tok, _ = pair(client, hub)
    r = report(client, tok, line(sid, 42))
    assert r.status_code == 200, r.text
    j = r.json()
    assert (j['used'], j['total'], j['free'], j['duplicate']) == (6, 10, 4, False)
    assert j['public_base'] and 'incoming' in j and 'wave_on' in j
    assert report(client, tok, line(sid, 42, used=9)).json()['duplicate'] is True      # 같은 seq
    d = report(client, tok, line(sid, 41, used=1)).json()                              # 작은 seq
    assert d['duplicate'] is True and d['used'] == 6
    assert report(client, tok, line(sid, 43, used=7, event='in') + '\r\n').json()['used'] == 7
    assert report(client, tok, line(sid, 44).rsplit(',', 1)[0]).status_code == 422     # 12칸
    assert report(client, tok, line(sid, 44).replace(',6,', ',six,', 1)).status_code == 422
    assert report(client, tok, line(sid, 44, used=11)).status_code == 422               # 사용 중 > 전체
    assert report(client, 'wrong', line(sid, 44)).status_code == 401
    assert report(client, tok, line(sid, 44).replace(DEV, 'esp8266-ffffff')).status_code == 401
    assert hub.con.execute('SELECT used_tables FROM stores WHERE id=?', (sid,)).fetchone()[0] == 7

    path = os.path.join(os.path.dirname(cfg.params_path), 'device_reports.csv')
    rows = open(path, encoding='utf-8').read().splitlines()
    assert rows[0] == HEADER
    assert len(rows) == 3                                       # 반영한 두 줄만(중복·거절 제외)
    rec = next(csv.reader([rows[1]]))
    assert rec[1:14] == line(sid, 42).split(',') and rec[14] == sid
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+09:00', rec[0])


def test_new_token_resets_seq(client, hub):
    sid, stok, tok, _ = pair(client, hub)
    assert report(client, tok, line(sid, 42)).json()['duplicate'] is False
    code = code_of(hello(client, claim='NewClaim1234'))          # 공장 초기화 뒤 다시 연결
    client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'total': 10, 'used': 0})
    tok2 = client.get('/api/device/config', params={'device_id': DEV, 'claim': 'NewClaim1234'}).json()['device_token']
    assert tok2 != tok
    assert report(client, tok, line(sid, 43)).status_code == 401
    assert report(client, tok2, line(sid, 1, used=2)).json()['duplicate'] is False       # seq가 0부터 다시
    assert hub.con.execute('SELECT last_seq FROM devices WHERE id=?', (DEV,)).fetchone()[0] == 1


def test_state_has_public_base_and_esp32_api_unchanged(client, hub):
    sid, _, tok, _ = pair(client, hub)
    st = client.get('/api/device/state', params={'device_id': DEV}, headers={'X-Device-Token': tok}).json()
    assert st['public_base'].startswith('http') and st['total'] == 10 and st['used'] == 3
    r = client.post('/api/device/tables', json={'device_id': DEV, 'delta': 1, 'seq': 5},
                    headers={'X-Device-Token': tok}).json()
    assert r['used'] == 4 and r['duplicate'] is False


def test_exports_need_admin_and_have_headers(client, hub):
    sid, _, tok, _ = pair(client, hub)
    assert client.get('/api/export/stores.csv').status_code == 401
    assert client.get('/api/export/device_reports.csv').status_code == 401
    r = client.get('/api/export/device_reports.csv', headers=H)
    assert r.status_code == 200 and r.text.splitlines() == [HEADER]                     # 보고 전: 머리줄만
    report(client, tok, line(sid, 1))
    assert len(client.get('/api/export/device_reports.csv', params={'k': ADMIN}).text.splitlines()) == 2
    rows = list(csv.DictReader(io.StringIO(client.get('/api/export/stores.csv', headers=H).text)))
    assert list(rows[0]) == ['store_id', 'name', 'area', 'lat', 'lon', 'total', 'used', 'free', 'updated_at',
                             'device_id', 'device_seen_at', 'turnaway_total']
    me = next(r for r in rows if r['store_id'] == sid)
    assert (me['device_id'], me['used'], me['free'], me['turnaway_total'], me['lat']) == (DEV, '6', '4', '3', '37.5665')


def test_admin_pending_list(client, hub):
    hello(client, display=False)
    assert client.get('/api/admin/pending_devices').status_code == 401
    rows = client.get('/api/admin/pending_devices', headers=H).json()
    assert len(rows) == 1 and rows[0]['device_id'] == DEV and rows[0]['display'] is False
    assert '/S/' in rows[0]['setup_url'] and 'code' not in rows[0]


def test_map_state_public_values(client, hub):
    stores = demo_stores(hub, n=5, used=7)
    sid, _, tok, _ = pair(client, hub, lat=37.5671, lon=127.0101)
    m = client.get('/api/map/state', params={'area': 'ddp'}).json()
    assert m['basis'] == 'utility' and m['wave'] is None and m['origin'] == 'ddp'
    assert 1 <= len(m['recommend']) <= 10 and all(r['free'] > 0 for r in m['recommend'])
    assert {'store_id': sid, 'lat': 37.5671, 'lon': 127.0101, 'acc_m': 12} in m['gps']
    assert not any(k in str(m) for k in (tok, CLAIM))
    w = client.post('/api/admin/waves', json={'area': 'ddp', 'people': 6000}, headers=H).json()
    m = client.get('/api/map/state', params={'area': 'ddp', 'origin': 'nowhere'}).json()
    if w['reward_on']:
        assert m['basis'] == 'alloc' and m['wave']['id'] == w['id']
        rem = [r['remaining'] for r in m['recommend']]
        assert rem == sorted(rem, reverse=True)
        assert {r['store_id'] for r in m['recommend']} <= {s for s, _ in stores} | {sid}
    assert client.get('/api/map/state', params={'area': 'nope'}).status_code == 404
    assert 'text/html' in client.get('/map').headers['content-type']
