"""검증 T3(API 계약)·T4(코드 경합)·T5(끝에서 끝, S2)."""
import threading

from fastapi.testclient import TestClient

from conftest import ADMIN, demo_stores

H = {'X-Admin-Token': ADMIN}


def start(client, people=6000):
    r = client.post('/api/admin/waves', json={'area': 'ddp', 'people': people}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def new_citizen(client):
    """시민 화면처럼: 허브가 준 세션 쿠키를 받은 뒤 추천을 요청한다(쿠키 없는 추천은 428)."""
    c = TestClient(client.app, cookies={})
    assert c.post('/api/session').status_code == 200
    return c


# ---------- T3 ----------
def test_t3_health_and_auth(client, hub):
    assert client.get('/api/health').json()['ok']
    assert client.post('/api/admin/waves', json={'area': 'ddp', 'people': 10}).status_code == 401
    assert client.post('/api/admin/waves', json={'area': 'ddp', 'people': 10},
                       headers={'X-Admin-Token': 'x'}).status_code == 401
    assert client.get('/api/store/me').status_code == 401
    assert client.get('/api/store/me', headers={'X-Store-Token': 'nope'}).status_code == 401
    assert client.get('/api/device/state', params={'device_id': 'esp32-01'},
                      headers={'X-Device-Token': 'nope'}).status_code == 401


def test_t3_tables_rules(client, hub):
    a = hub.areas['ddp']
    sid = a.ids[0]
    r = client.post(f'/api/admin/stores/{sid}/tables', json={'delta': 1}, headers=H)
    assert r.status_code == 409 and r.json()['error'] == 'not_registered'
    tok = client.post(f'/api/admin/stores/{sid}/register', json={'total': 10, 'used': 3}, headers=H).json()['token']
    S = {'X-Store-Token': tok}
    assert client.post('/api/store/tables', json={'used': 11}, headers=S).status_code == 422
    assert client.post('/api/store/tables', json={'used': 'x'}, headers=S).status_code == 422
    assert client.post('/api/store/tables', json={'delta': -5}, headers=S).json()['used'] == 0
    assert client.post('/api/store/tables', json={'used': 10}, headers=S).json()['free'] == 0
    me = client.get('/api/store/me', headers=S).json()
    assert me['total'] == 10 and me['used'] == 10


def test_t3_device_seq_dedup(client, hub):
    sid, _ = demo_stores(hub, n=1, used=4)[0]
    tok = client.post('/api/admin/devices', json={'device_id': 'esp32-01', 'store_id': sid}, headers=H).json()['token']
    D = {'X-Device-Token': tok}
    r1 = client.post('/api/device/tables', json={'device_id': 'esp32-01', 'delta': 1, 'seq': 1}, headers=D).json()
    r2 = client.post('/api/device/tables', json={'device_id': 'esp32-01', 'delta': 1, 'seq': 1}, headers=D).json()
    r3 = client.post('/api/device/tables', json={'device_id': 'esp32-01', 'delta': -1, 'seq': 2}, headers=D).json()
    assert (r1['used'], r1['duplicate']) == (5, False)
    assert (r2['used'], r2['duplicate']) == (5, True)
    assert r3['used'] == 4
    assert client.post('/api/device/tables', json={'device_id': 'esp32-01', 'delta': 3, 'seq': 3},
                       headers=D).status_code == 422
    st = client.get('/api/device/state', params={'device_id': 'esp32-01'}, headers=D).json()
    assert st['total'] == 10 and st['used'] == 4


def test_t3_offer_codes(client, hub, clock):
    stores = demo_stores(hub)
    start(client)
    c = new_citizen(client)
    assert c.get('/api/offers', params={'origin': 'nowhere'}).status_code == 404
    o = c.get('/api/offers', params={'origin': 'ddp'}).json()
    assert o['status'] == 'offered' and o['reward_on'] and 1 <= len(o['stores']) <= 3
    assert c.post(f"/api/offers/{o['offer_id']}/choose", json={'store_id': 'zzz'}).status_code == 422
    pick = o['stores'][0]['store_id']
    ch = c.post(f"/api/offers/{o['offer_id']}/choose", json={'store_id': pick}).json()
    assert ch['status'] == 'chosen' and len(ch['code']) == 6
    tok = dict(stores)[pick]
    other = next(t for s, t in stores if s != pick)
    S = {'X-Store-Token': tok}
    assert client.post('/api/store/visits', json={'code': ch['code']},
                       headers={'X-Store-Token': other}).json()['error'] == 'wrong_store'
    v = client.post('/api/store/visits', json={'code': ch['code']}, headers=S)
    assert v.status_code == 200 and v.json()['reward'] == ch['reward'] > 0
    again = client.post('/api/store/visits', json={'code': ch['code']}, headers=S)
    assert again.status_code == 409 and again.json()['error'] == 'already_used'
    assert c.get('/api/me').json()['wallet']['balance'] == ch['reward']
    # 만료
    c2 = new_citizen(client)
    o2 = c2.get('/api/offers', params={'origin': 'ddp'}).json()
    ch2 = c2.post(f"/api/offers/{o2['offer_id']}/choose", json={'store_id': o2['stores'][0]['store_id']}).json()
    clock.t += hub.cfg.code_ttl_s + 1
    r = client.post('/api/store/visits', json={'code': ch2['code']},
                    headers={'X-Store-Token': dict(stores)[o2['stores'][0]['store_id']]})
    assert r.status_code == 409 and r.json()['error'] == 'expired'


def test_t3_holds_never_exceed_plan(client, hub, clock):
    demo_stores(hub, n=5, used=7)
    w = start(client)
    planned = {x['store_id']: x['planned'] for x in w['alloc']}
    assert planned, '배정이 비었다'
    firsts = {}
    for _ in range(sum(planned.values()) + 3):
        o = new_citizen(client).get('/api/offers', params={'origin': 'ddp'}).json()
        if o['status'] == 'offered':
            f = o['stores'][0]['store_id']
            firsts[f] = firsts.get(f, 0) + 1
    assert all(firsts[s] <= planned[s] for s in firsts)
    assert sum(firsts.values()) == sum(planned.values())
    # 2분 지나면 잡아 둔 자리가 풀린다
    clock.t += hub.cfg.hold_s + 1
    hub.expire()
    rem = {r['store_id']: r['remaining'] for r in hub.con.execute('SELECT * FROM alloc')}
    assert rem == planned


# ---------- T4 ----------
def test_t4_code_race_pays_once(client, hub):
    stores = demo_stores(hub)
    start(client)
    c = new_citizen(client)
    o = c.get('/api/offers', params={'origin': 'ddp'}).json()
    pick = o['stores'][0]['store_id']
    code = c.post(f"/api/offers/{o['offer_id']}/choose", json={'store_id': pick}).json()['code']
    S = {'X-Store-Token': dict(stores)[pick]}
    res = []

    def hit():
        res.append(client.post('/api/store/visits', json={'code': code}, headers=S).status_code)
    th = [threading.Thread(target=hit) for _ in range(8)]
    [t.start() for t in th]
    [t.join() for t in th]
    assert sorted(res) == [200] + [409] * 7
    assert hub.con.execute('SELECT COUNT(*) FROM ledger').fetchone()[0] == 1


# ---------- T5 ----------
def test_t5_end_to_end_s2(client, hub):
    """PRD S2: 시연 가게 5곳(전체 10, 사용 중 8) → 퇴장 3,000명 → 심사위원 5명의 1순위가 모두 다르다."""
    stores = dict(demo_stores(hub, n=5, used=8, dist=650))
    w = start(client, people=3000)
    assert w['reward_on'] and sorted(a['planned'] for a in w['alloc']) == [1] * 5
    judges = [new_citizen(client) for _ in range(5)]
    firsts, paid = [], 0
    for j in judges:
        o = j.get('/api/offers', params={'origin': 'ddp'}).json()
        assert o['status'] == 'offered'
        firsts.append(o['stores'][0]['store_id'])
    assert len(set(firsts)) == 5
    for j, pick in zip(judges, firsts):
        oid = j.get('/api/me').json()['offer']['offer_id']
        ch = j.post(f"/api/offers/{oid}/choose", json={'store_id': pick}).json()
        v = client.post('/api/store/visits', json={'code': ch['code'], 'result': 'seated'},
                        headers={'X-Store-Token': stores[pick]}).json()
        assert v['reward'] > 0 and j.get('/api/me').json()['wallet']['balance'] == v['reward']
        paid += v['reward']
    st = client.get('/api/board/state', params={'area': 'ddp'}).json()
    k = st['kpi']
    assert k['visits'] == 5 and k['reward_paid'] == paid and k['far_share'] == 1.0
    assert len(st['moves']) == 5 and all(m['status'] == 'visited' for m in st['moves'])
    assert k['sales_per_won'] is not None and k['sales_per_won'] > 0
    assert client.get('/api/board/stores', params={'area': 'ddp'}).json()['stores']
    assert client.get('/c').status_code == client.get('/board').status_code == 200
    assert client.get('/api/qr.svg', params={'d': 'https://example.org/c?o=ddp'}).text.startswith('<?xml')


def test_t3_params(client, hub):
    assert client.get('/api/admin/params').status_code == 401
    r = client.patch('/api/admin/params', json={'max_fill': 1.5}, headers=H)
    assert r.status_code == 422 and r.json()['error'] == 'bad_param'
    assert client.patch('/api/admin/params', json={'nope': 1}, headers=H).status_code == 422
    assert client.patch('/api/admin/params', json={'reward_mode': 'x'}, headers=H).status_code == 422
    v = client.patch('/api/admin/params', json={'alpha': 0.25, 'reward_mode': 'always'}, headers=H).json()['values']
    assert v['alpha'] == 0.25 and v['reward_mode'] == 'always' and hub.cfg.alpha == 0.25
    demo_stores(hub, used=2)
    w = start(client, people=20)            # 한산해도 분산 모드면 보상을 켠다
    assert w['reward_on']
    assert client.patch('/api/admin/params', json={'reset': True}, headers=H).json()['values']['reward_mode'] == 'auto'


def test_quiet_wave_recommends_without_reward(client, hub):
    demo_stores(hub, used=2)
    w = start(client, people=20)
    assert not w['reward_on'] and not w['alloc']
    o = new_citizen(client).get('/api/offers', params={'origin': 'ddp'}).json()
    assert o['status'] == 'offered' and not o['reward_on'] and all(s['reward'] == 0 for s in o['stores'])


def test_reset_demo(client, hub):
    stores = demo_stores(hub, used=7)
    start(client)
    client.post('/api/store/tables', json={'used': 10}, headers={'X-Store-Token': stores[0][1]})
    assert client.post('/api/admin/reset', headers=H).json()['ok']
    assert hub.con.execute('SELECT COUNT(*) FROM waves').fetchone()[0] == 0
    assert hub.con.execute('SELECT used_tables FROM stores WHERE id=?', (stores[0][0],)).fetchone()[0] == 7


def test_device_sets_used_then_total(client, hub):
    """ESP8266 단말: 처음엔 사용 중 수, 나중에 전체 테이블 수를 숫자로 보낸다."""
    sid, _ = demo_stores(hub, n=1, used=4)[0]                       # 등록 시 전체 10
    tok = client.post('/api/admin/devices', json={'device_id': 'esp8266-01', 'store_id': sid}, headers=H).json()['token']
    D = {'X-Device-Token': tok}
    post = lambda b: client.post('/api/device/tables', json={'device_id': 'esp8266-01', **b}, headers=D)
    r = post({'used': 7}).json()
    assert (r['total'], r['used'], r['free']) == (10, 7, 3)
    r = post({'used': 7}).json()                                    # 같은 값 다시: 그대로
    assert r['used'] == 7
    r = post({'used': 12}).json()                                   # 전체보다 많음: 전체를 맞춰 빈자리 0
    assert (r['total'], r['used'], r['free']) == (12, 12, 0)
    r = post({'total': 15}).json()                                  # 나중에 진짜 전체 수
    assert (r['total'], r['used'], r['free']) == (15, 12, 3)
    r = post({'total': 8}).json()                                   # 전체가 줄면 사용 중은 잘린다
    assert (r['total'], r['used']) == (8, 8)
    r = post({'used': 2, 'total': 6}).json()
    assert (r['total'], r['used'], r['free']) == (6, 2, 4)
    assert post({'used': 9, 'total': 6}).status_code == 422
    assert post({'total': 0}).status_code == 422
    assert post({'used': -1}).status_code == 422
    assert client.post('/api/device/tables', json={'device_id': 'esp8266-01', 'used': 3},
                       headers={'X-Device-Token': 'wrong-token-xxxx'}).status_code == 401
    assert post({'delta': 1, 'seq': 1}).json()['used'] == 3        # 예전 +1 방식도 그대로


def test_only_one_origin(tmp_path):
    """AFTERLIGHT_ORIGINS=ddp: 출발 지점이 DDP 하나, 지역도 DDP 하나, 시민 화면은 그 장소를 기준으로."""
    from fastapi.testclient import TestClient
    from afterlight.api import create_app
    from afterlight.config import Settings
    from afterlight.hub import Hub
    import os
    cfg = Settings(db_path=str(tmp_path / 'h.db'), admin_token='x' * 16,
                   data_dir=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data'),
                   origins='ddp')
    h = Hub(cfg)
    assert list(h.areas) == ['ddp'] and list(h.areas['ddp'].origins) == ['ddp']
    c = TestClient(create_app(cfg, h))
    r = c.get('/', follow_redirects=False)
    assert r.headers['location'].endswith('/c?o=ddp')
    assert [o['id'] for o in c.get('/api/board/qr', params={'area': 'ddp'}).json()['origins']] == ['ddp']


def test_replay_start_on_boot(tmp_path):
    """AFTERLIGHT_REPLAY_START: 켜자마자 녹화의 그 시각(행사 끝난 직후)으로 돈다."""
    import os
    from afterlight.config import Settings
    from afterlight.hub import Hub
    cfg = Settings(db_path=str(tmp_path / 'r.db'), admin_token='x' * 16, origins='ddp',
                   data_dir=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data'),
                   replay_start='2026-12-18 19:00')
    h = Hub(cfg)
    assert h.replay_info()['on'] and h.replay_info()['time'] == '2026-12-18 19:00'
