"""현장 대비 수정 12건의 검증: 시계 보정, 디스크 진단, 시민 QR, 단말 토큰 고정, 시연 설정 버튼,
'모든 출구' 경고, 요청 한도 헤더 위조, 빈 환경 변수, 이항분포 1차 시도."""
import json
import os

import numpy as np
import pytest

from afterlight import engine as E
from afterlight.config import Settings
from afterlight.hub import Hub, HubError
from conftest import ADMIN, demo_stores

H = {'X-Admin-Token': ADMIN}


# ---------- 1 시계 ----------
def test_clock_sync_moves_hub_time_and_persists(cfg, clock):
    h = Hub(cfg, clock=clock)
    true_now = clock.t + 3 * 3600                     # 허브 시계가 3시간 느리다(전원 끈 시각에서 다시 시작)
    r = h.set_clock(true_now)
    assert abs(h.now() - true_now) < 1e-6 and r['offset'] == pytest.approx(3 * 3600)
    h2 = Hub(cfg, clock=clock)                        # 재시작해도 보정이 남는다(NTP가 없을 때)
    assert abs(h2.now() - true_now) < 1e-6


def test_clock_sync_affects_open_hours(cfg, clock):
    """시계가 틀리면 영업시간 판단이 틀려 배정이 0이 된다 → 맞추면 돌아온다."""
    h = Hub(cfg, clock=clock)                         # 18:33 KST
    sid = h.areas['ddp'].ids[0]
    h.register_store(sid, total=10, open_from='21:00', open_to='23:59', used=5)
    _, _, part, _ = h.capacity(h.areas['ddp'])
    assert not part[0]
    h.set_clock(clock.t + 3 * 3600)                   # 실제는 21:33
    h.set_tables(sid, used=5)
    _, _, part, _ = h.capacity(h.areas['ddp'])
    assert part[0]


def test_clock_sync_rejects_bad(hub):
    for v in (None, 'x', 0, float('nan')):
        with pytest.raises(HubError):
            hub.set_clock(v)


def test_clock_api_and_health(client):
    import time
    r = client.post('/api/admin/clock', json={'now': time.time() + 600}, headers=H)
    assert r.status_code == 200
    h = client.get('/api/health').json()
    assert 'disk_ms' in h and h['clock_offset'] != 0 and h['disk_ms'] >= 0


# ---------- 2 시민 QR ----------
def test_board_qr_no_token_needed(client):
    r = client.get('/api/board/qr?area=ddp')
    assert r.status_code == 200
    j = r.json()
    assert j['origins'][0]['url'].endswith('/c?o=ddp') and j['kind'] in ('fixed', 'tunnel', 'lan')
    assert ADMIN not in json.dumps(j)


def test_board_qr_prefers_fixed_public_url(cfg, hub):
    from fastapi.testclient import TestClient
    from afterlight.api import create_app
    cfg.public_url = 'https://afterlight.example.com/'
    with TestClient(create_app(cfg, hub)) as c:
        j = c.get('/api/board/qr?area=ddp').json()
    assert j['kind'] == 'fixed' and j['origins'][0]['url'] == 'https://afterlight.example.com/c?o=ddp'


# ---------- 3 단말 토큰 고정 ----------
def test_device_token_fixed_survives_rebind(client, hub):
    sid, _ = demo_stores(hub, n=1, used=4)[0]
    tok = 'esp32-fixed-token-01'
    for _ in range(2):                                # 두 번 묶어도 같은 토큰이 통한다
        r = client.post('/api/admin/devices', json={'device_id': 'esp32-01', 'store_id': sid, 'token': tok}, headers=H)
        assert r.status_code == 200 and r.json()['token'] == tok
    r = client.post('/api/device/tables', json={'device_id': 'esp32-01', 'delta': 1, 'seq': 1},
                    headers={'X-Device-Token': tok})
    assert r.status_code == 200


@pytest.mark.parametrize('bad', ['short', 'has space in it!!', 'x' * 65, '한글토큰한글토큰한글토큰'])
def test_device_token_validation(hub, bad):
    sid = hub.areas['ddp'].ids[0]
    with pytest.raises(HubError):
        hub.bind_device('esp32-01', sid, bad)


# ---------- 5 시연 설정 ----------
@pytest.mark.parametrize('name,booth,vp,people', [('s2', 0, 0, 5000), ('booth', 1, 0, 5000), ('s1', 0, 0.2, None)])
def test_presets(hub, name, booth, vp, people):
    hub.set_params({'booth': 1 - booth, 'virtual_part': 0.5, 'loss_model': 'stochastic', 'alloc_mode': 'effective'})
    r = hub.apply_preset(name, 'ddp')
    v = hub.params()['values']
    assert v['booth'] == booth and v['virtual_part'] == vp and v['loss_model'] == 'prd' and v['alloc_mode'] == 'prd'
    assert r['origin'] == 'ddp' and r['people'] == people


def test_preset_unknown(hub):
    with pytest.raises(HubError):
        hub.apply_preset('magic', 'ddp')


def test_all_exits_warning_with_few_stores(hub):
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    w = hub.start_wave('ddp', origin='*', people=5000)
    assert w['extra'].get('warnings')
    w = hub.start_wave('ddp', origin='ddp', people=5000)
    assert not w['extra'].get('warnings')


# ---------- 9 요청 한도 ----------
def test_rate_limit_ignores_spoofed_header_from_lan(cfg, hub):
    """같은 망의 다른 기기는 헤더를 바꿔도 같은 IP로 센다(터널이 붙인 헤더만 믿음)."""
    from fastapi.testclient import TestClient
    from afterlight.api import create_app
    cfg.rate_per_10s = 5
    app = create_app(cfg, hub)
    with TestClient(app, client=('192.168.0.50', 5555)) as c:
        codes = [c.get('/api/offers?origin=ddp', headers={'cf-connecting-ip': f'10.0.0.{i}'}).status_code for i in range(8)]
    assert codes.count(429) >= 3
    with TestClient(app, client=('127.0.0.1', 5555)) as c:          # 터널(같은 기기)이 붙인 헤더는 사람마다 따로
        codes = [c.get('/api/offers?origin=ddp', headers={'cf-connecting-ip': f'10.1.0.{i}'}).status_code for i in range(8)]
    assert 429 not in codes


# ---------- 7 빈 환경 변수 ----------
def test_empty_env_keeps_default(monkeypatch):
    monkeypatch.setenv('AFTERLIGHT_DB_PATH', '')
    monkeypatch.setenv('AFTERLIGHT_BACKUP_DIR', '')
    s = Settings()
    assert s.db_path.endswith(os.path.join('data', 'afterlight.db')) and s.backup_dir == ''


# ---------- 10 이항분포 ----------
@pytest.mark.parametrize('p,est,D', [([0.7, 0.2, 0.1], [5, 4, 3], 20), ([0.9, 0.1], [3, 8], 10),
                                     ([0.5, 0.5], [2, 2], 6), ([0.34, 0.33, 0.33], [1, 1, 1], 9)])
def test_binomial_first_round_close_to_simulation(p, est, D):
    p, est = np.array(p), np.array(est)
    rng = np.random.default_rng(3)
    runs = 20000
    out = np.empty(runs)
    for r in range(runs):
        f = est.copy(); x = rng.multinomial(D, p); t = np.minimum(x, f); f -= t; rem = int((x - t).sum())
        y = rng.multinomial(rem, p); out[r] = rem - np.minimum(y, f).sum()
    v = E.predict_loss_stochastic(D, p, est)
    assert abs(v - out.mean()) <= 0.02 * D, (v, out.mean())


def test_binomial_table_sums_and_edges():
    t = E._binom_pmf_table(10, np.array([0.0, 1.0, 0.3]), 10)
    assert t[0, 0] == pytest.approx(1) and t[1, 10] == pytest.approx(1)
    assert t[2].sum() == pytest.approx(1)


def test_clock_file_never_in_real_data_dir(cfg, clock):
    from conftest import ROOT
    h = Hub(cfg, clock=clock)
    h.set_clock(clock.t + 100)
    assert not os.path.exists(os.path.join(ROOT, 'data', 'clock_offset.json'))
    assert os.path.exists(os.path.join(os.path.dirname(cfg.params_path), 'clock_offset.json'))


# ---------- 확정 기록(지급) / 보통 기록(잡기) ----------
def test_durable_only_for_money_and_waves(hub):
    raw = hub.con.raw
    assert raw.execute('PRAGMA synchronous').fetchone()[0] == 1          # NORMAL
    seen = []
    orig = hub.con.execute

    def spy(sql, params=()):
        if sql.startswith('PRAGMA synchronous'):
            seen.append(sql)
        return orig(sql, params)
    hub.con.execute = spy
    stores = demo_stores(hub, n=5, total=10, used=7, dist=900)
    n_reg = len(seen)
    assert n_reg == 2 * 5                                                  # 가게 등록 5번: FULL → NORMAL
    hub.start_wave('ddp', people=5000)
    assert seen[-2:] == ['PRAGMA synchronous=FULL', 'PRAGMA synchronous=NORMAL']
    k = len(seen)
    o = hub.offers('d1', 'ddp')
    c = hub.choose('d1', o['offer_id'], o['stores'][0]['store_id'])
    assert len(seen) == k                                                  # 추천·선택은 보통 기록
    hub.confirm_visit(c['chosen_store'], c['code'])
    assert seen[-2:] == ['PRAGMA synchronous=FULL', 'PRAGMA synchronous=NORMAL']   # 지급은 확정 기록
    assert raw.execute('PRAGMA synchronous').fetchone()[0] == 1


def test_citizen_fast_path_sets_cookie_once(client, hub):
    demo_stores(hub)
    hub.start_wave('ddp', people=5000)
    from fastapi.testclient import TestClient
    r0 = client.get('/api/offers?origin=ddp')                          # 처음: 세션 쿠키만 받고 428(추천은 안 만듦)
    assert r0.status_code == 428 and 'al_sid' in r0.cookies
    r = client.get('/api/offers?origin=ddp')
    assert r.status_code == 200 and 'al_sid' not in r.cookies
    r2 = client.get('/api/me')
    assert r2.status_code == 200 and r2.json()['offer']['offer_id'] == r.json()['offer_id']
    assert 'al_sid' not in r2.cookies                                     # 이미 있으면 다시 안 만든다
