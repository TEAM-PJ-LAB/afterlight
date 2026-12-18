"""v4 연동 점검: 라즈베리파이 허브 · ESP8266 가게 단말 · 휴대폰 설정 화면이 같은 값을 쓰는지.

- 고정 IP: 펌웨어 기본값, 허브 설정 예시, 설정 스크립트가 같은 주소
- 펌웨어가 읽는 JSON 키가 허브 응답에 모두 있는지(키가 빠지면 단말이 조용히 기본값을 씀)
- OLED QR(대문자 주소)이 영숫자 모드로 담기고 허브가 그 주소를 받는지
- 사장님 화면에서 기억한 가게 코드를 설정 화면이 같은 키로 읽는지
"""
import os
import re

from conftest import demo_stores

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, 'firmware', 'esp8266_store_node')
FIXED = 'http://172.30.1.61:8000'
QR_ALNUM = set('0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:')


def _read(*p):
    return open(os.path.join(ROOT, *p), encoding='utf-8').read()


def test_fixed_ip_same_everywhere():
    fw = re.search(r'#define DEFAULT_LAN_URL\s+"([^"]*)"', _read('firmware', 'esp8266_store_node', 'config.h')).group(1)
    env = re.findall(r'^AFTERLIGHT_PUBLIC_URL=(.*)$', _read('deploy', 'afterlight.env.example'), re.M)
    script = re.search(r'^IP="([0-9.]+)"', _read('deploy', 'set-demo-env.sh'), re.M).group(1)
    assert fw == FIXED
    assert env == [FIXED]                       # 같은 키가 두 번 있으면 어느 값이 쓰이는지 헷갈린다
    assert f'http://{script}:8000' == FIXED


def test_firmware_keys_present_in_hub_responses(client, hub):
    ino = open(os.path.join(FW, 'esp8266_store_node.ino'), encoding='utf-8').read()
    need = {
        'hello': {'setup_url', 'public_base'},
        'config': {'device_token', 'store_id', 'store_name', 'lat', 'lon', 'total', 'used', 'public_base'},
        'report': {'incoming', 'wave_on', 'public_base'},
        'state': {'total', 'used', 'incoming', 'wave_on', 'public_base'},
    }
    for keys in need.values():                  # 펌웨어가 정말 이 키들을 읽는지(펌웨어가 바뀌면 여기도 바꿀 것)
        for k in keys:
            assert f'["{k}"]' in ino, k

    dev, claim = 'esp8266-0a0b0c', 'ZxCvBnM12345'
    sid, stok = demo_stores(hub, n=1, used=2)[0]
    h = client.post('/api/device/hello', json={'device_id': dev, 'claim': claim, 'fw': 'esp8266-1.0.2', 'display': True})
    assert h.status_code == 200 and need['hello'] <= h.json().keys()
    url = h.json()['setup_url']

    qr = url.upper()                            # 펌웨어 qrFriendly(): /S/가 있으면 통째로 대문자
    assert '/S/' in qr and set(qr) <= QR_ALNUM
    path = '/' + qr.split('/', 3)[3]
    assert client.get(path, follow_redirects=False).status_code == 302

    assert client.get('/api/device/config', params={'device_id': dev, 'claim': claim}).status_code == 202
    code = url.rsplit('/S/', 1)[1]
    r = client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'lat': None, 'lon': None,
                                                         'total': 8, 'used': 1})
    assert r.status_code == 200, r.text         # 위치 없이(http라 GPS 불가) 끝내면 가게 목록 좌표를 쓴다
    c = client.get('/api/device/config', params={'device_id': dev, 'claim': claim})
    assert c.status_code == 200 and need['config'] <= c.json().keys()
    assert c.json()['lat'] is not None and (c.json()['total'], c.json()['used']) == (8, 1)
    tok = c.json()['device_token']

    body = f'{dev},{sid},1,paired,1,8,7,0,{c.json()["lat"]:.6f},{c.json()["lon"]:.6f},-55,12,esp8266-1.0.2'
    rp = client.post('/api/device/report', content=body.encode(), headers={'X-Device-Token': tok, 'Content-Type': 'text/csv'})
    assert rp.status_code == 200 and need['report'] <= rp.json().keys()
    s = client.get('/api/device/state', params={'device_id': dev}, headers={'X-Device-Token': tok})
    assert s.status_code == 200 and need['state'] <= s.json().keys()


def test_fixed_ip_qr_fits_small_version():
    url = (FIXED + '/S/ABCDEF').upper()
    assert set(url) <= QR_ALNUM and len(url) <= 47   # 영숫자 모드 버전 2(25칸) → OLED에 2배로 50px


def test_owner_page_remembers_store_code_for_setup():
    owner, setup = _read('afterlight', 'web', 'owner.html'), _read('afterlight', 'web', 'setup.html')
    assert "localStorage.setItem('afterlight_store_code'" in owner
    assert "localStorage.getItem('afterlight_store_code')" in setup


def _app(tmp_path, **kw):
    from fastapi.testclient import TestClient
    from afterlight.api import create_app
    from afterlight.config import Settings
    from afterlight.hub import Hub
    from conftest import ADMIN
    cfg = Settings(db_path=str(tmp_path / 'h.db'), admin_token=ADMIN, data_dir=os.path.join(ROOT, 'data'),
                   params_path=str(tmp_path / 'p.json'), **kw)
    return TestClient(create_app(cfg, Hub(cfg))), ADMIN


def _hello(c):
    return c.post('/api/device/hello', json={'device_id': 'esp8266-0d0e0f', 'claim': 'Gps1234567Ab', 'fw': 'esp8266-1.0.2',
                                             'display': True}).json()


def test_setup_qr_uses_https_tunnel_for_gps(tmp_path, monkeypatch):
    """공개 주소가 http 고정 IP여도 설정 QR은 https 터널: 휴대폰 GPS는 https에서만 된다. 단말 통신은 고정 IP 그대로."""
    import afterlight.api as api
    tun = 'https://seasonal-deck-organisms-sf.trycloudflare.com'
    monkeypatch.setattr(api, '_quick_tunnel_url', lambda cfg: tun)
    c, admin = _app(tmp_path, public_url=FIXED)
    h = _hello(c)
    assert h['setup_url'].startswith(tun + '/S/') and h['public_base'] == FIXED
    assert c.get('/api/admin/pending_devices', headers={'X-Admin-Token': admin}).json()[0]['setup_url'] == h['setup_url']
    qr = h['setup_url'].upper()                 # OLED: 영숫자 모드 버전 3(29칸, 2배) 안에 들어가는지
    assert set(qr) <= QR_ALNUM and len(qr) <= 77
    code = h['setup_url'].rsplit('/S/', 1)[1]
    assert c.get(f'/S/{code}', follow_redirects=False).headers['location'] == f'/setup?code={code}'   # 상대 주소라 터널에서도


def test_setup_qr_falls_back_to_fixed_ip_without_tunnel(tmp_path, monkeypatch):
    import afterlight.api as api
    monkeypatch.setattr(api, '_quick_tunnel_url', lambda cfg: '')
    c, _ = _app(tmp_path, public_url=FIXED)
    assert _hello(c)['setup_url'].startswith(FIXED + '/S/')     # 터널이 없으면 지금처럼 http(지도 핀으로 위치)


def test_setup_url_setting_wins(tmp_path, monkeypatch):
    import afterlight.api as api
    monkeypatch.setattr(api, '_quick_tunnel_url', lambda cfg: 'https://other.trycloudflare.com')
    c, _ = _app(tmp_path, public_url=FIXED, setup_url='https://setup.afterlight.kr/')
    assert _hello(c)['setup_url'].startswith('https://setup.afterlight.kr/S/')


def test_gps_location_saved_and_sent_to_device(client, hub):
    """설정 화면이 보낸 휴대폰 위치(위도·경도·정확도)가 허브에 저장되고 단말 설정·가게 CSV로 나간다."""
    sid, stok = demo_stores(hub, n=1)[0]
    h = client.post('/api/device/hello', json={'device_id': 'esp8266-0a1b2c', 'claim': 'Loc12345678Z', 'display': True}).json()
    code = h['setup_url'].rsplit('/S/', 1)[1]
    r = client.post(f'/api/setup/{code}/complete', json={'store_code': stok, 'lat': 37.5651234, 'lon': 127.0098765,
                                                         'accuracy_m': 8.5, 'total': 6, 'used': 0})
    assert r.status_code == 200, r.text
    c = client.get('/api/device/config', params={'device_id': 'esp8266-0a1b2c', 'claim': 'Loc12345678Z'}).json()
    assert (c['lat'], c['lon']) == (37.5651234, 127.0098765)
    row = hub.con.execute('SELECT lat, lon, loc_accuracy_m FROM devices WHERE id=?', ('esp8266-0a1b2c',)).fetchone()
    assert tuple(row) == (37.5651234, 127.0098765, 8.5)
    from conftest import ADMIN
    csv_rows = client.get('/api/export/stores.csv', headers={'X-Admin-Token': ADMIN}).text
    assert f'{sid},' in csv_rows and '37.5651234' in csv_rows
