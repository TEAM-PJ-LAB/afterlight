"""시연 영향 5건(12/18): 상황판 갱신 멈춤, 단말 다시 묶기, 재시작 지연, 쿠키 없는 추천, 단말 버튼 누락."""
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN, ROOT, demo_stores

H = {'X-Admin-Token': ADMIN}


# ---------- 쿠키 없는 추천 요청이 배정을 비우지 않는다 ----------
def _held(hub):
    return hub.con.execute("SELECT COUNT(*) FROM offers WHERE status='offered' AND held_store IS NOT NULL").fetchone()[0]


def test_offers_without_session_hold_nothing(client, hub):
    demo_stores(hub)
    hub.start_wave('ddp', people=5000)
    for _ in range(20):                                    # 쿠키를 버리는 요청 20번
        r = TestClient(client.app, cookies={}).get('/api/offers?origin=ddp')
        assert r.status_code == 428 and r.json()['error'] == 'no_session'
    assert _held(hub) == 0


def test_forged_cookie_is_not_a_session(client, hub):
    demo_stores(hub)
    hub.start_wave('ddp', people=5000)
    for i in range(10):                                    # 아무 값이나 쿠키로 만들어 보내도 세션이 아니다
        r = TestClient(client.app, cookies={'al_sid': f'made-up-{i}'}).get('/api/offers?origin=ddp')
        assert r.status_code == 428
    assert _held(hub) == 0


def test_session_then_offers_works(client, hub):
    demo_stores(hub)
    hub.start_wave('ddp', people=5000)
    c = TestClient(client.app, cookies={})
    assert c.post('/api/session').status_code == 200
    o = c.get('/api/offers?origin=ddp').json()
    assert o['status'] == 'offered' and _held(hub) == 1
    assert c.get('/api/offers?origin=ddp').json()['offer_id'] == o['offer_id']   # 같은 사람은 같은 추천
    c2 = TestClient(client.app, cookies={})              # 첫 요청에서 받은 쿠키로 다시 하면 된다(시민 화면 흐름)
    assert c2.get('/api/offers?origin=ddp').status_code == 428
    assert c2.get('/api/offers?origin=ddp').json()['status'] == 'offered'


def test_session_survives_restart(cfg, hub):
    """세션 서명 키는 운영자 토큰(secrets.json에 남음)에서 만들어, 허브를 다시 켜도 손님 세션이 이어진다."""
    from afterlight.api import create_app
    with TestClient(create_app(cfg, hub)) as c:
        c.post('/api/session')
        sid = c.cookies['al_sid']
    with TestClient(create_app(cfg, hub), cookies={'al_sid': sid}) as c:
        r = c.get('/api/me')
        assert r.status_code == 200 and 'al_sid' not in r.cookies


# ---------- 콘솔 '단말 연결'이 단말 토큰을 바꾸지 않는다 ----------
def test_rebind_without_token_keeps_device_token(client, hub):
    (s1, _), (s2, _) = demo_stores(hub, n=2, used=4)
    tok = 'esp32-fixed-token-01'                          # config.h의 DEVICE_TOKEN
    assert client.post('/api/admin/devices', json={'device_id': 'esp32-01', 'store_id': s1, 'token': tok},
                       headers=H).status_code == 200
    r = client.post('/api/admin/devices', json={'device_id': 'esp32-01', 'store_id': s2}, headers=H).json()
    assert r['token'] is None and r['kept'] is True and r['store_id'] == s2
    d = client.post('/api/device/tables', json={'device_id': 'esp32-01', 'delta': 1, 'seq': 1},
                    headers={'X-Device-Token': tok})
    assert d.status_code == 200 and d.json()['store_id'] == s2


def test_new_device_without_token_gets_one(client, hub):
    sid, _ = demo_stores(hub, n=1)[0]
    r = client.post('/api/admin/devices', json={'device_id': 'esp32-09', 'store_id': sid}, headers=H).json()
    assert r['token'] and r['kept'] is False


# ---------- 상황판: 이벤트가 계속 와도 갱신된다 ----------
@pytest.mark.skipif(not shutil.which('node'), reason='node 없음')
def test_board_refreshes_under_constant_events():
    src = open(os.path.join(ROOT, 'afterlight', 'web', 'board.html'), encoding='utf-8').read()
    start = src.index('// <sse-schedule>')
    end = src.index('// </sse-schedule>')
    js = src[start:end] + r"""
let calls = 0;
async function refresh() { calls++; await new Promise(r => setTimeout(r, 300)); }   // 느린 허브(300ms)
const t0 = Date.now();
const iv = setInterval(onEvent, 50);                    // 50ms마다 이벤트(손님이 몰릴 때)
setTimeout(() => { clearInterval(iv); console.log(calls); }, 3000);
"""
    out = subprocess.run(['node', '-e', js], capture_output=True, text=True, timeout=20)
    calls = int(out.stdout.strip())
    # 3초 동안 200ms 묶음 + 300ms 응답이면 대략 5~6번. 예전 방식(이벤트마다 타이머를 다시 맞춤)은 0번
    assert 4 <= calls <= 8, out


# ---------- 재시작: SSE가 열려 있어도 바로 꺼진다 ----------
def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_server_stops_quickly_with_open_stream(tmp_path):
    port = _free_port()
    env = dict(os.environ, AFTERLIGHT_DB_PATH=str(tmp_path / 'h.db'), AFTERLIGHT_ADMIN_TOKEN='x',
               AFTERLIGHT_PARAMS_PATH=str(tmp_path / 'p.json'))
    env.pop('AFTERLIGHT_NO_APP', None)
    srv = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'afterlight.api:app', '--port', str(port)],
                           cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                c = socket.create_connection(('127.0.0.1', port), timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail('서버가 안 켜짐')
        c.sendall(f'GET /api/stream HTTP/1.1\r\nHost: x\r\n\r\n'.encode())
        assert b'200' in c.recv(200)
        t = time.monotonic()
        srv.send_signal(signal.SIGTERM)
        srv.wait(timeout=15)
        assert time.monotonic() - t < 5
        c.close()
    finally:
        if srv.poll() is None:
            srv.kill()


# ---------- 지표: 되찾은 팀은 보상 단가와 무관, 1원당 값은 단가로 정해짐(PRD_CHANGES 22) ----------
def _kpi_at(cfg, clock, k, tmp):
    from afterlight.config import Settings
    from afterlight.hub import Hub
    c = Settings(db_path=str(tmp / f'k{k}.db'), admin_token=ADMIN, data_dir=cfg.data_dir,
                 params_path=str(tmp / f'k{k}.json'))
    h = Hub(c, clock=clock)
    demo_stores(h, n=5, total=10, used=7, dist=900)
    h.set_params({'k': k})
    h.start_wave('ddp', 'ddp', 5000)
    return h.kpis('ddp')


def test_recovered_teams_independent_of_reward_rate(cfg, clock, tmp_path):
    a, b = _kpi_at(cfg, clock, 5.0, tmp_path), _kpi_at(cfg, clock, 2.5, tmp_path)
    assert a['recovered_teams'] > 0
    assert a['recovered_teams'] == pytest.approx(b['recovered_teams'])     # 손님 행동은 단가와 무관(모델 가정)
    assert a['gain'] == pytest.approx(a['recovered_teams'] * 34671)
    assert b['sales_per_won'] == pytest.approx(2 * a['sales_per_won'], rel=0.01)   # 단가 절반 → 1원당 두 배
    lo, hi = a['recovered_range']
    assert lo <= a['recovered_teams'] <= hi and lo < hi            # 다시 고르는 횟수 가정(2·3·5번)에 따른 범위


# ---------- 배정 상한 반올림: 부동소수 오차로 x.5가 내림되지 않는다 ----------
def test_capacity_half_up_float_error():
    import numpy as np
    import afterlight.engine as E
    est = np.array([45, 85, 165])                      # × 0.7 = 31.4999…, 59.4999…, 115.4999…
    avail, _ = E.capacity(est, 0, np.ones(3) / 3, np.ones(3, bool), 0.7, 'nearest')
    assert avail.tolist() == [32, 60, 116]
    assert E.capacity_multi(est, np.array([0]), np.ones((1, 3)) / 3, np.ones(3, bool), 0.7).tolist() == [32, 60, 116]


# ---------- 같은 토큰으로 다시 묶어도 마지막 누름이 두 번 반영되지 않는다 ----------
def test_rebind_same_token_keeps_seq(hub):
    (s1, _), (s2, _) = demo_stores(hub, n=2, used=4)
    tok = 'esp32-fixed-token-01'
    hub.bind_device('d1', s1, tok)
    assert hub.device_tables('d1', tok, 1, 3)['used'] == 5
    hub.bind_device('d1', s1, tok)                        # 같은 토큰으로 다시 묶음(콘솔에서 토큰을 넣고 연결)
    r = hub.device_tables('d1', tok, 1, 3)                # 응답을 못 받은 단말이 seq 3을 다시 보냄
    assert r['duplicate'] is True and r['used'] == 5
    hub.bind_device('d1', s1, 'esp32-other-token-02')     # 다른 토큰이면 새 단말로 보고 번호를 처음부터
    assert hub.device_tables('d1', 'esp32-other-token-02', 1, 3)['duplicate'] is False


# ---------- 부스 모드: 자리 없어 돌려보낸 가게는 배정으로 돌려놓지 않는다 ----------
def _remaining(hub, sid):
    return hub.con.execute('SELECT COALESCE(SUM(remaining),0) FROM alloc WHERE store_id=?', (sid,)).fetchone()[0]


@pytest.mark.parametrize('result,back', [('seated', 1), ('full', 0)])
def test_booth_full_does_not_return_slot(hub, result, back):
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    hub.set_params({'booth': 1})
    hub.start_wave('ddp', 'ddp', 5000)
    o = hub.offers('b1', 'ddp')
    sid = o['stores'][0]['store_id']
    c = hub.choose('b1', o['offer_id'], sid)
    before = _remaining(hub, sid)
    hub.confirm_visit(sid, c['code'], result)
    assert _remaining(hub, sid) - before == back


# ---------- 출구 이름이 바뀐 뒤에도 지난 추천 화면이 열린다 ----------
def test_offer_view_survives_removed_origin(hub):
    demo_stores(hub)
    hub.start_wave('ddp', people=5000)
    o = hub.offers('v1', 'ddp')
    with hub.tx():
        hub.con.execute("UPDATE offers SET origin='gone-exit' WHERE id=?", (o['offer_id'],))
    v = hub.offer_view(o['offer_id'])
    assert v['origin_name'] == 'gone-exit'
