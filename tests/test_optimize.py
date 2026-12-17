"""최적화·범위 표시 검증.

O1 시도 횟수 범위(predict_loss tries)  O2 출구 여러 곳 최소비용유량  O3 '모든 출구' 회차 운영
O4 예전 DB 이전  O5 범위·실측 수락률 지표  O6 도로망 도보 거리  O7 설정 bool
"""
import json
import os
import random
import sqlite3

import numpy as np
import pytest

from afterlight import collector
from afterlight import db as dbm
from afterlight import engine as E
from afterlight.config import Settings
from afterlight.hub import Hub, HubError
from conftest import demo_stores

P = E.Params()


def case(seed, n_o=1):
    rng = np.random.default_rng(seed)
    n = int(rng.integers(3, 50))
    return rng, n, rng.integers(1, 30, n).astype(float), rng.integers(0, 10, n), rng.uniform(0, 1500, (n_o, n)), \
        rng.random(n) < 0.5


# ---------- O1 ----------
@pytest.mark.parametrize('seed', range(150))
def test_o1_tries(seed):
    rng, n, size, est, d, _ = case(seed)
    p = E.natural_probs(size, d[0], P)
    D = int(rng.integers(0, 500))
    l2, l3, l5, l50 = (E.predict_loss(D, p, est, k) for k in (2, 3, 5, 50))
    # tries=2는 예선 식과 한 글자도 다르지 않은 경로(T1 유지)
    x = D * p; s1 = np.minimum(x, est); o1 = (x - s1).sum(); s2 = np.minimum(o1 * p, est - s1)
    assert l2 == float(o1 - s2.sum())
    assert l2 + 1e-9 >= l3 >= l5 - 1e-9 >= -1e-9, '더 여러 번 고르면 이탈이 늘면 안 된다'
    assert l50 >= max(0, D - est.sum()) - 1e-6, '물리적 최소보다 작으면 안 된다'
    # 독립 구현(가게별로 남은 자리를 따라가는 반복)과 같다
    left, rem = est.astype(float), float(D)
    for _ in range(5):
        y = rem * p; s = np.minimum(y, left); left = left - s; rem = float((y - s).sum())
    assert l5 == pytest.approx(rem, rel=1e-9, abs=1e-9)


# ---------- O2 ----------
@pytest.mark.parametrize('seed', range(150))
def test_o2_single_origin_multi_equals_plan_wave(seed):
    rng, n, size, est, d, part = case(seed)
    D = int(rng.integers(0, 300)); C = int(rng.integers(0, D + 1))
    a = E.plan_wave(D, C, size, est, d[0], part, P, rounding='nearest')
    b = E.plan_wave_multi(np.array([D]), np.array([C]), size, est, d, part, P, rounding='nearest')
    assert a.on == b.on and (a.plan == b.plan[0]).all() and a.unmet == int(b.unmet.sum())
    assert a.loss_none == pytest.approx(b.loss_none) and a.loss_with == pytest.approx(b.loss_with)


@pytest.mark.parametrize('seed', range(200))
def test_o2_min_cost_flow_is_optimal(seed):
    linprog = pytest.importorskip('scipy.optimize').linprog
    rng = np.random.default_rng(5000 + seed)
    n_o, n = int(rng.integers(2, 4)), int(rng.integers(2, 40))
    d = rng.uniform(0, 1500, (n_o, n))
    c = np.vstack([E.reward_cost(d[i], P) for i in range(n_o)])
    avail = rng.integers(0, 5, n)
    need = rng.integers(0, int(avail.sum() / n_o) + 3, n_o)
    plan, unmet = E.min_cost_assign(need, avail, c, d)
    assert (plan >= 0).all() and (plan.sum(0) <= avail).all() and (plan.sum(1) + unmet == need).all()
    flow = min(int(need.sum()), int(avail.sum()))
    assert plan.sum() == flow, '보낼 수 있는 만큼 다 보내야 한다'
    if flow == 0:
        return
    A_ub = [np.kron(np.eye(n_o)[i], np.ones(n)) for i in range(n_o)] + [np.kron(np.ones(n_o), np.eye(n)[j]) for j in range(n)]
    res = linprog(c.ravel(), A_ub=A_ub, b_ub=list(need) + list(avail), A_eq=[np.ones(n_o * n)], b_eq=[flow],
                  bounds=(0, None), method='highs')
    assert res.status == 0 and float((plan * c).sum()) == pytest.approx(res.fun, abs=1e-6)


def test_o2_multi_beats_greedy_per_origin():
    """출구별로 따로 정렬 배정하면 먼저 배정한 출구가 싼 가게를 차지해 전체가 비싸지는 경우: 최소비용유량이 바로잡는다."""
    d = np.array([[400.0, 500.0], [400.0, 1300.0]])          # 가게 0은 둘 다 가깝고, 가게 1은 출구 1에서 멀다
    c = np.vstack([E.reward_cost(d[i], P) for i in range(2)])
    plan, _ = E.min_cost_assign(np.array([1, 1]), np.array([1, 1]), c, d)
    assert plan[1, 0] == 1 and plan[0, 1] == 1                # 출구 1이 가게 0, 출구 0이 가게 1
    assert (plan * c).sum() == 500 + 1000


# ---------- O3 ----------
def test_o3_all_exits_wave(hub, clock):
    a = hub.areas['ddp']
    assert len(a.origins) >= 2
    demo_stores(hub, n=8, total=10, used=6, dist=650)
    w = hub.start_wave('ddp', origin='*', people=3000)
    split = w['extra']['split']
    assert sum(split.values()) == w['teams'] and set(split) == set(a.origins)
    assert w['reward_on'] and w['alloc']
    planned = {}
    for x in w['alloc']:
        planned[(x['store_id'], x['origin'])] = x['planned']
    # 출구마다 자기 몫만 꺼내 쓴다
    for o in a.origins:
        mine = sum(v for (s, oo), v in planned.items() if oo == o)
        got = 0
        for i in range(mine + 3):
            r = hub.offers(f'{o}-{i}', o)
            if r['reward_on'] and r['status'] == 'offered':
                got += 1
        assert got == mine, (o, got, mine)
    # 2분 지나면 출구별 남은 배정이 처음으로 돌아온다
    clock.t += hub.cfg.hold_s + 1
    hub.expire()
    rem = {(r['store_id'], r['origin']): r['remaining'] for r in hub.con.execute('SELECT * FROM alloc WHERE wave_id=?', (w['id'],))}
    assert rem == planned


def test_o3_single_exit_wave_shared_by_all_qr(hub):
    """출구 하나로 연 회차(기본)는 예전처럼 어느 출구 QR로 들어와도 같은 배정을 쓴다."""
    demo_stores(hub, n=5, total=10, used=8, dist=650)
    w = hub.start_wave('ddp', people=3000)
    assert w['origin'] == 'ddp'
    o = hub.offers('x1', 'dongdaemun1')
    assert o['status'] == 'offered' and o['reward_on']


@pytest.mark.parametrize('seed', range(10))
def test_o3_random_usage_multi_books(hub, clock, seed):
    r = random.Random(seed)
    demo_stores(hub, n=r.randint(4, 9), total=12, used=r.randint(3, 7), dist=650)
    w = hub.start_wave('ddp', origin='*', people=r.choice([2000, 3000, 5000]))
    planned = {(x['store_id'], x['origin']): x['planned'] for x in w['alloc']}
    oids = list(hub.areas['ddp'].origins)
    live = []
    for step in range(250):
        try:
            x = r.random()
            if x < 0.4:
                o = r.choice(oids); s = f'm{seed}-{step}'
                res = hub.offers(s, o)
                if res['status'] == 'offered':
                    live.append((s, res['offer_id']))
            elif x < 0.65 and live:
                s, oid = r.choice(live); v = hub.offer_view(oid)
                if v['stores']:
                    hub.choose(s, oid, r.choice(v['stores'])['store_id'])
            elif x < 0.85 and live:
                s, oid = r.choice(live); v = hub.offer_view(oid)
                if v['code']:
                    hub.confirm_visit(v['chosen_store'], v['code'])
            elif x < 0.92 and live:
                hub.cancel(*r.choice(live))
            else:
                clock.t += r.choice([5, 60, 200]); hub.expire()
        except HubError:
            pass
        rem = {(q['store_id'], q['origin']): q['remaining'] for q in hub.con.execute('SELECT * FROM alloc WHERE wave_id=?', (w['id'],))}
        held = {}
        for q in hub.con.execute("SELECT held_store, origin FROM offers WHERE wave_id=? AND reward_on=1 AND held_store IS NOT NULL "
                                 "AND status IN ('offered','chosen','visited','full')", (w['id'],)):
            held[(q['held_store'], q['origin'])] = held.get((q['held_store'], q['origin']), 0) + 1
        for k, p in planned.items():
            assert rem[k] >= 0 and rem[k] + held.get(k, 0) == p, (k, rem[k], held.get(k, 0), p)


# ---------- O4 ----------
def test_o4_old_db_migrates(tmp_path):
    path = str(tmp_path / 'old.db')
    con = sqlite3.connect(path)
    con.executescript('''
      CREATE TABLE waves(id INTEGER PRIMARY KEY AUTOINCREMENT, area TEXT NOT NULL, origin TEXT NOT NULL, started_at REAL,
        people INTEGER, teams INTEGER, comply INTEGER, reward_on INTEGER, loss_none REAL, loss_with REAL,
        unmet INTEGER, planned_cost REAL, params TEXT, closed_at REAL);
      CREATE TABLE alloc(wave_id INTEGER NOT NULL, store_id TEXT NOT NULL, planned INTEGER NOT NULL, remaining INTEGER NOT NULL,
        cost REAL NOT NULL, dist REAL NOT NULL, PRIMARY KEY(wave_id, store_id));
      INSERT INTO waves(area, origin) VALUES('ddp', 'ddp');
      INSERT INTO alloc VALUES(1, 's1', 2, 1, 1000, 500);''')
    con.commit(); con.close()
    c = dbm.connect(path)
    row = dict(c.execute('SELECT * FROM alloc').fetchone())
    assert row == {'wave_id': 1, 'store_id': 's1', 'origin': 'ddp', 'planned': 2, 'remaining': 1, 'cost': 1000.0, 'dist': 500.0}
    assert 'extra' in {r[1] for r in c.execute('PRAGMA table_info(waves)')}


# ---------- O5 ----------
def test_o5_kpi_range_and_measured_accept(hub, clock):
    demo_stores(hub, n=5, total=10, used=6, dist=650)
    hub.start_wave('ddp', people=3000)
    for i in range(6):
        o = hub.offers(f'k{i}', 'ddp')
        if i % 2 == 0 and o['stores']:
            hub.choose(f'k{i}', o['offer_id'], o['stores'][0]['store_id'])
    clock.t += hub.cfg.hold_s + 1
    hub.expire()
    k = hub.kpis('ddp')
    assert set(k['range']) == {'2', '2s', '3', '5'}
    assert r_ok(k)
    assert k['range']['2']['sales_per_won'] == pytest.approx(k['sales_per_won'])      # 2번 = 기준값
    lo, hi = k['sales_per_won_range']
    assert lo <= k['sales_per_won'] <= hi
    r = k['range']
    assert r['2']['loss_rate_none'] >= r['3']['loss_rate_none'] >= r['5']['loss_rate_none']
    assert k['accept_n'] == 6 and k['accept_measured'] == pytest.approx(3 / 6) and k['accept_assumed'] == 0.5


def test_o5_suggest_people_range(hub):
    collector.save(hub.con, collector.parse({'SeoulRtd.citydata_ppltn': [{
        'AREA_NM': 'DDP(동대문디자인플라자)', 'PPLTN_TIME': '2026-12-17 22:00', 'AREA_PPLTN_MIN': '30000',
        'AREA_PPLTN_MAX': '30000', 'FCST_PPLTN': [{'FCST_TIME': '2026-12-17 23:00', 'FCST_PPLTN_MIN': '20000',
                                                    'FCST_PPLTN_MAX': '20000'}]}]}), 0)
    s = hub.suggest_people('ddp')
    assert s['people'] == 3000 and s['people_range'] == [2000, 4000]


# ---------- O6 ----------
def test_o6_hub_uses_network_walk(hub):
    assert all(v.startswith('network') for k, v in hub.walk_src.items() if k[0] == 'ddp')
    w = json.load(open(os.path.join(hub.cfg.data_dir, 'walk.json'), encoding='utf-8'))['ddp']
    a = hub.areas['ddp']
    for o in a.origins:
        sid = a.ids[0]
        assert a.dist[o][0] == pytest.approx(w[o][sid])


def test_o6_fallback_to_straight(cfg, clock):
    cfg.use_walk_net = False
    h = Hub(cfg, clock=clock)
    assert all(v == 'straight' for v in h.walk_src.values())


def test_o6_walk_never_shorter_than_straight(hub):
    st = {s['id']: s for s in json.load(open(os.path.join(hub.cfg.data_dir, 'stores.json'), encoding='utf-8'))}
    areas = json.load(open(os.path.join(hub.cfg.data_dir, 'areas.json'), encoding='utf-8'))
    a = hub.areas['ddp']
    for o in areas['ddp']['origins']:
        sx = np.array([st[s]['x'] for s in a.ids]); sy = np.array([st[s]['y'] for s in a.ids])
        straight = np.hypot(sx - o['x'], sy - o['y'])
        assert (a.dist[o['id']] >= straight - 1e-6).all()


# ---------- O7 ----------
@pytest.mark.parametrize('v,want', [('False', False), ('0', False), ('true', True), ('1', True)])
def test_o7_env_bool(monkeypatch, v, want):
    monkeypatch.setenv('AFTERLIGHT_USE_WALK_NET', v)
    assert Settings().use_walk_net is want


@pytest.mark.parametrize('seed', range(100))
def test_o2_fair_split_when_scarce(seed):
    rng = np.random.default_rng(9000 + seed)
    n_o, n = int(rng.integers(2, 4)), int(rng.integers(3, 40))
    d = rng.uniform(0, 1500, (n_o, n))
    c = np.vstack([E.reward_cost(d[i], P) for i in range(n_o)])
    avail = rng.integers(0, 4, n)
    need = rng.integers(1, 200, n_o)
    plan, unmet = E.fair_min_cost_assign(need, avail, c, d)
    assert (plan.sum(0) <= avail).all() and (plan.sum(1) + unmet == need).all()
    assert plan.sum() == min(need.sum(), avail.sum())
    if need.sum() > avail.sum():
        share = avail.sum() * need / need.sum()
        assert (plan.sum(1) >= np.floor(share) - 0).all(), '모자랄 때 어떤 출구가 수요 비율 몫보다 적게 받았다'
    else:
        p0, _ = E.min_cost_assign(need, avail, c, d)
        assert float((plan * c).sum()) == pytest.approx(float((p0 * c).sum()))


def test_o3_every_exit_gets_recommendations_when_scarce(hub):
    demo_stores(hub, n=8, total=10, used=6, dist=650)
    hub.start_wave('ddp', origin='*', people=3000)
    for o in hub.areas['ddp'].origins:
        r = hub.offers(f'fair-{o}', o)
        assert r['status'] == 'offered' and r['reward_on'], f'{o} 출구 손님이 추천을 못 받았다'


# ---------- O8 밤 영업 비율(추정매출 시간대) ----------
def test_o8_night_open_estimate_and_hub(cfg, clock, tmp_path):
    import shutil, sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
    import night_open
    csvp = tmp_path / 's.csv'
    rows = ['기준_년분기_코드,상권_코드_명,서비스_업종_코드_명,시간대_17~21_매출_건수,시간대_21~24_매출_건수',
            '20253,동대문 중구,한식음식점,400,150', '20253,동대문 중구,호프-간이주점,100,150',
            '20253,강남 강남구,한식음식점,999,0']
    csvp.write_bytes('\n'.join(rows).encode('cp949'))
    res = night_open.estimate(night_open._read(str(csvp)), ['중구'])
    assert res['by_service']['한식음식점'] == pytest.approx((150 / 3) / (400 / 4))      # 0.5
    assert res['by_service']['호프-간이주점'] == 1.0                                      # 밤이 더 많으면 1로 자름
    assert res['by_type']['한식'] == 0.5 and res['by_type']['호프/통닭'] == 1.0
    # 허브: 데이터 폴더를 복사해 night_open.json을 넣으면 입력 없는 한식 가게의 빈 테이블이 줄어든다
    d = tmp_path / 'data'
    shutil.copytree(cfg.data_dir, d, ignore=shutil.ignore_patterns('raw', 'osm', 'rec', '*.db*'))
    base = Hub(Settings(db_path=str(tmp_path / 'a.db'), data_dir=str(d), admin_token='x',
                        params_path=str(tmp_path / 'p.json')), clock=clock)
    json.dump(res, open(d / 'night_open.json', 'w', encoding='utf-8'), ensure_ascii=False)
    h = Hub(Settings(db_path=str(tmp_path / 'b.db'), data_dir=str(d), admin_token='x',
                     params_path=str(tmp_path / 'p2.json')), clock=clock)
    a0, a1 = base.areas['ddp'], h.areas['ddp']
    _, f0, _, _ = base.capacity(a0)
    _, f1, _, _ = h.capacity(a1)
    st = {s['id']: s for s in json.load(open(d / 'stores.json', encoding='utf-8'))}
    kor = [i for i, sid in enumerate(a1.ids) if st[sid]['type'] == '한식']
    hof = [i for i, sid in enumerate(a1.ids) if st[sid]['type'] == '호프/통닭']
    assert all(f1[i] == int(np.floor(f0[i] * 0.5 + 1e-9)) or f1[i] <= f0[i] for i in kor)
    assert sum(f1[kor]) < sum(f0[kor]) and all(f1[i] == f0[i] for i in hof)


def test_o8_without_file_unchanged(hub):
    a = hub.areas['ddp']
    assert (a.night_q == 1.0).all() and hub.night_src is None



def r_ok(k):
    """난수 반영(2s)은 같은 규칙(2번)의 PRD 식보다 이탈이 적지 않다(옌센)."""
    return k['range']['2s']['loss_rate_none'] >= k['range']['2']['loss_rate_none'] - 1e-9


# ---------- O9 난수 반영 기대 이탈 ----------
def _mc(D, p, est, rng, runs):
    out = np.empty(runs)
    for r in range(runs):
        f = est.astype(int).copy()
        x = rng.multinomial(D, p); t = np.minimum(x, f); f -= t; rem = int((x - t).sum())
        y = rng.multinomial(rem, p); out[r] = rem - np.minimum(y, f).sum()
    return out.mean(), out.std() / np.sqrt(runs)


@pytest.mark.parametrize('seed', range(12))
def test_o9_stochastic_matches_simulation(seed):
    """가게가 많은(각 p_j가 작은) 현실 규모에서 몬테카를로와 수요의 0.5%p 안. PRD 식보다 늘 가깝다."""
    rng = np.random.default_rng(100 + seed)
    n = 400
    size = rng.integers(2, 30, n).astype(float); est = rng.integers(0, 8, n); d = rng.uniform(0, 1500, n)
    p = E.natural_probs(size, d, P)
    D = int(est.sum() * rng.uniform(0.4, 1.4))
    m, se = _mc(D, p, est, rng, 1500)
    st = E.predict_loss_stochastic(D, p, est)
    prd = E.predict_loss(D, p, est)
    assert abs(st - m) <= max(0.005 * D, 4 * se), (st, m, se)
    assert abs(st - m) <= abs(prd - m) + 4 * se
    assert st >= prd - 1e-9                                  # 쏠림을 반영하면 이탈은 늘면 늘지 줄지 않는다


def test_o9_stochastic_edge_cases():
    p = np.array([0.5, 0.5]); 
    assert E.predict_loss_stochastic(0, p, np.array([1, 1])) == 0.0
    assert E.predict_loss_stochastic(10, p, np.array([0, 0])) == pytest.approx(10.0)      # 자리가 없으면 전부 이탈
    assert E.predict_loss_stochastic(3, p, np.array([500, 500])) == pytest.approx(0.0, abs=1e-9)
    big = E.predict_loss_stochastic(50000, np.full(10, 0.1), np.full(10, 30))           # λ가 커도 넘치지 않음
    assert np.isfinite(big) and big == pytest.approx(50000 - 300, rel=1e-3)


def test_o9_loss_model_switch(hub):
    demo_stores(hub, n=5, total=10, used=6, dist=650)
    a = hub.start_wave('ddp', people=3000)
    hub.set_params({'loss_model': 'stochastic'})
    b = hub.start_wave('ddp', people=3000)
    assert b['loss_none'] > a['loss_none']
    assert b['loss_none'] == pytest.approx(b['extra']['tries']['2s']['loss_none'])
    with pytest.raises(HubError):
        hub.set_params({'loss_model': 'magic'})


# ---------- 퍼징으로 찾은 것 ----------
@pytest.mark.parametrize('seed', range(60))
def test_fuzz_min_cost_flow_large_costs_no_cycle(seed):
    """단가가 클 때(1m당 100원, 시작 0m, 상한 10만 원) 실수 반올림 오차로 경로가 꼬이던 문제(정수 비용으로 수정)."""
    linprog = pytest.importorskip('scipy.optimize').linprog
    rng = np.random.default_rng(31000 + seed)
    n_o, n = int(rng.integers(2, 4)), int(rng.integers(20, 300))
    d = rng.uniform(0, 1700, (n_o, n))
    p = E.Params(k=100.0, d0=0.0, cap=100000.0)
    c = np.vstack([E.reward_cost(d[i], p) for i in range(n_o)])
    avail = rng.integers(0, 4, n)
    need = rng.integers(0, int(avail.sum()), n_o)
    plan, unmet = E.min_cost_assign(need, avail, c, d)
    flow = min(int(need.sum()), int(avail.sum()))
    assert plan.sum() == flow and (plan.sum(0) <= avail).all()
    if flow:
        A_ub = [np.kron(np.eye(n_o)[i], np.ones(n)) for i in range(n_o)] + [np.kron(np.ones(n_o), np.eye(n)[j]) for j in range(n)]
        res = linprog(c.ravel(), A_ub=A_ub, b_ub=list(need) + list(avail), A_eq=[np.ones(n_o * n)], b_eq=[flow],
                      bounds=(0, None), method='highs')
        assert float((plan * c).sum()) == pytest.approx(res.fun, rel=1e-6, abs=1.0)   # 0.01원 정수화 오차 안


def test_fuzz_stochastic_huge_demand_fast_and_same():
    """퇴장 인원이 아주 커도 확률표를 빈 테이블 수까지만 만든다(값은 같고 빠르다)."""
    import time
    rng = np.random.default_rng(5)
    n = 1896
    p = E.natural_probs(rng.integers(2, 30, n).astype(float), rng.uniform(0, 1700, n), P)
    est = rng.integers(0, 12, n)
    t = time.perf_counter()
    v = E.predict_loss_stochastic(100000, p, est)
    assert time.perf_counter() - t < 0.2
    # 먼 가게는 수요가 아주 커도 고르는 손님이 적어 자리가 남으므로 이탈 ≥ 수요 − 전체 자리. PRD 식 이상, 수요 이하
    assert 100000 - est.sum() - 1e-6 <= v <= 100000
    assert v >= E.predict_loss(100000, p, est) - 1e-6


@pytest.mark.parametrize('seed', range(80))
def test_batched_flow_is_optimal_with_ties(seed):
    """묶어 보내기(바로 가는 경로를 연달아) 뒤에도 최적: 단가 동률이 많은 경우 포함, scipy 선형계획과 같은 최적값."""
    linprog = pytest.importorskip('scipy.optimize').linprog
    rng = np.random.default_rng(77000 + seed)
    n_o, n = int(rng.integers(2, 5)), int(rng.integers(5, 250))
    d = rng.uniform(0, 1700, (n_o, n))
    c = np.round(np.vstack([E.reward_cost(d[i], P) for i in range(n_o)]) / 500) * 500     # 동률 많게
    avail = rng.integers(0, 4, n)
    need = rng.integers(0, int(avail.sum() / n_o) + 20, n_o)
    plan, unmet = E.min_cost_assign(need, avail, c, d)
    flow = min(int(need.sum()), int(avail.sum()))
    assert plan.sum() == flow and (plan.sum(0) <= avail).all() and (plan.sum(1) + unmet == need).all()
    if flow:
        A_ub = [np.kron(np.eye(n_o)[i], np.ones(n)) for i in range(n_o)] + [np.kron(np.ones(n_o), np.eye(n)[j]) for j in range(n)]
        res = linprog(c.ravel(), A_ub=A_ub, b_ub=list(need) + list(avail), A_eq=[np.ones(n_o * n)], b_eq=[flow],
                      bounds=(0, None), method='highs')
        assert float((plan * c).sum()) == pytest.approx(res.fun, abs=1e-6)


def test_wave_event_payload_is_small(hub):
    seen = []
    hub.sinks.append(lambda t, a, p: seen.append((t, p)))
    hub.apply_preset('s1', 'ddp')
    hub.start_wave('ddp', people=6000)
    ev = [p for t, p in seen if t == 'wave'][-1]
    assert set(ev) == {'id', 'reward_on', 'people', 'origin', 'stores', 'planned'} and len(json.dumps(ev)) < 300
