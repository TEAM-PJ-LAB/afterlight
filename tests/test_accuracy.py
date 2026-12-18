"""정확도 검증: 계산이 어떤 입력·어떤 순서에서도 정의대로 나오는지 무작위로 수천 번 확인한다.

① 배분 엔진 불변식   ② 퇴장 인원 제안식   ④ 지표(1원당 증분 매출 등)가 PRD 식과 같은지
③ 가게 데이터는 test_intake.py(DDP 1,896곳 그대로)와 tools/check_data.py가 맡는다.
"""
import json
import random

import numpy as np
import pytest

from afterlight import collector
from afterlight import engine as E
from afterlight.hub import HubError
from conftest import demo_stores


# ---------- ① 엔진 ----------
@pytest.mark.parametrize('seed', range(400))
def test_engine_invariants(seed):
    rng = np.random.default_rng(seed)
    n = int(rng.integers(1, 80))
    size = rng.integers(1, 30, n).astype(float)
    est = rng.integers(0, 12, n)
    d = rng.uniform(0, 1600, n)
    part = rng.random(n) < rng.uniform(0, 1)
    demand = int(rng.integers(0, 3000))
    comply = int(rng.integers(0, demand + 1))
    p = E.Params(max_fill=float(rng.uniform(0.1, 1)), thr=float(rng.choice([-1.0, 0.01, 0.2])))
    w = E.plan_wave(demand, comply, size, est, d, part, p, rounding=str(rng.choice(['sim2', 'nearest'])))

    pU = E.natural_probs(size, d, p)
    assert abs(pU.sum() - 1) < 1e-9 and (pU >= 0).all()
    assert 0 <= w.loss_none <= demand + 1e-9
    assert (w.plan >= 0).all()
    assert not w.plan[~part].any(), '참여하지 않는 가게에 배정'
    assert (w.plan <= est).all(), '빈 자리보다 많이 배정'
    assert (w.plan + w.reserve <= np.maximum(est, w.reserve)).all()
    assert w.plan.sum() + w.unmet == comply, '배정 + 못 채움 ≠ 안내 수요'
    assert 0 <= w.loss_with <= demand + 1e-9
    c = E.reward_cost(d, p)
    assert ((c >= 0) & (c <= p.cap)).all()
    if not w.on:
        assert not w.plan.any()


@pytest.mark.parametrize('seed', range(200))
def test_engine_fills_cheapest_first(seed):
    rng = np.random.default_rng(1000 + seed)
    n = int(rng.integers(2, 40))
    avail = rng.integers(0, 5, n)
    d = rng.uniform(0, 1500, n)
    cost = E.reward_cost(d, E.Params())
    need = int(rng.integers(0, avail.sum() + 5))
    plan, unmet = E.assign(need, avail, E.fill_order(cost, d))
    assert plan.sum() + unmet == need and (plan <= avail).all()
    # 덜 찬 가게보다 단가가 엄격히 낮은데 남은 자리가 있는 가게가 있으면 안 된다
    for i in np.flatnonzero(plan):
        assert not ((cost < cost[i] - 1e-9) & (plan < avail)).any()


# ---------- ② 퇴장 인원 제안 ----------
def _rec(t, lo, hi, fc):
    return {'SeoulRtd.citydata_ppltn': [{
        'AREA_NM': 'DDP(동대문디자인플라자)', 'AREA_CONGEST_LVL': '붐빔', 'PPLTN_TIME': t,
        'AREA_PPLTN_MIN': str(lo), 'AREA_PPLTN_MAX': str(hi),
        'FCST_PPLTN': [{'FCST_TIME': ft, 'FCST_PPLTN_MIN': str(a), 'FCST_PPLTN_MAX': str(b)} for ft, a, b in fc]}]}


@pytest.mark.parametrize('seed', range(100))
def test_suggest_formula(hub, seed):
    r = random.Random(seed)
    lo = r.randint(0, 60000); hi = lo + r.randint(0, 5000)
    fc = []
    for t in ('2026-12-17 22:00', '2026-12-17 23:00', '2026-12-18 00:00'):
        a = r.randint(0, 60000)
        fc.append((t, a, a + r.randint(0, 5000)))
    collector.save(hub.con, collector.parse(_rec('2026-12-17 21:55', lo, hi, fc)), 0)
    s = hub.suggest_people('ddp')
    want = max(0.0, (lo + hi) / 2 - (fc[1][1] + fc[1][2]) / 2) * hub.cfg.alpha   # 22:55에 가장 가까운 23:00
    assert s['people'] == int(want + 0.5) and s['people'] >= 0           # PRD 반올림(0.5는 올림)


def test_suggest_flags_forecast_far_from_1h(hub):
    collector.save(hub.con, collector.parse(_rec('2026-12-17 21:55', 30000, 32000,
                                                 [('2026-12-17 22:00', 20000, 22000)])), 0)
    s = hub.suggest_view('ddp')
    assert s['fcst_off_min'] == -55 and s['fcst_far']


# ---------- ④ 지표와 원장: 무작위 사용 순서에서도 정의대로 ----------
@pytest.mark.parametrize('booth', [0, 1])
@pytest.mark.parametrize('seed', range(25))
def test_random_usage_keeps_books_exact(hub, clock, seed, booth):
    r = random.Random(seed)
    hub.set_params({'booth': booth})
    stores = dict(demo_stores(hub, n=r.randint(3, 8), total=r.randint(6, 14), used=r.randint(2, 6)))
    w = hub.start_wave('ddp', people=r.choice([2000, 3000, 5000]))
    planned = {x['store_id']: x['planned'] for x in w['alloc']}
    live = []          # (session, offer_id)
    for step in range(300):
        act = r.random()
        try:
            if act < 0.40:
                s = f's{seed}-{step}'
                o = hub.offers(s, 'ddp')
                if o['status'] == 'offered':
                    live.append((s, o['offer_id']))
            elif act < 0.65 and live:
                s, oid = r.choice(live)
                o = hub.offer_view(oid)
                if o['stores']:
                    hub.choose(s, oid, r.choice(o['stores'])['store_id'])
            elif act < 0.85 and live:
                s, oid = r.choice(live)
                o = hub.offer_view(oid)
                if o['code']:
                    hub.confirm_visit(o['chosen_store'], o['code'], r.choice(['seated', 'seated', 'full']))
            elif act < 0.92 and live:
                s, oid = r.choice(live)
                hub.cancel(s, oid)
            else:
                clock.t += r.choice([5, 30, 90, 200])
                hub.expire()
        except HubError:
            pass
        _check_books(hub, w['id'], planned)
    _check_kpis(hub, w['id'])


def _check_books(hub, wid, planned):
    con = hub.con
    rem = {x['store_id']: x['remaining'] for x in con.execute('SELECT * FROM alloc WHERE wave_id=?', (wid,))}
    held = {}
    # 부스 모드에서는 앉은(visited) 자리만 배정으로 돌아온다. 자리 없어 돌려보낸(full) 가게는 그대로(PRD_CHANGES 8)
    keep = "('offered','chosen','full')" if hub.booth else "('offered','chosen','visited','full')"
    for o in con.execute("SELECT held_store FROM offers WHERE wave_id=? AND reward_on=1 AND held_store IS NOT NULL "
                         f"AND status IN {keep}", (wid,)):
        held[o[0]] = held.get(o[0], 0) + 1
    for sid, p in planned.items():
        assert rem[sid] >= 0, '남은 배정이 음수'
        assert rem[sid] + held.get(sid, 0) == p, f'{sid}: 남은 {rem[sid]} + 잡힘 {held.get(sid, 0)} ≠ 배정 {p}'
    # 원장: 자리 안내 완료(visited)마다 정확히 한 줄, 금액은 고른 카드의 보상
    paid = {x['offer_id']: x['amount'] for x in con.execute('SELECT * FROM ledger WHERE wave_id=?', (wid,))}
    visited = {x['id']: x['reward'] for x in con.execute(
        "SELECT * FROM offers WHERE wave_id=? AND status='visited'", (wid,)) if x['reward']}
    assert paid == visited
    assert con.execute('SELECT COUNT(*) FROM ledger').fetchone()[0] == len(paid), '같은 추천에 두 번 지급'
    # 살아 있는 코드는 겹치지 않는다
    codes = [x[0] for x in con.execute("SELECT code FROM offers WHERE status='chosen'")]
    assert len(codes) == len(set(codes))


def _check_kpis(hub, wid):
    k = hub.kpis('ddp')
    w = hub.con.execute('SELECT * FROM waves WHERE id=?', (wid,)).fetchone()
    ticket = hub.cfg.ticket_team
    # 지표 정의: (이탈팀_안내없음 − 이탈팀_AFTERLIGHT) × 팀(결제 1건)당 매출 ÷ 계획 보상비 (PRD_CHANGES 19)
    want = (w['loss_none'] - w['loss_with']) * ticket / w['planned_cost'] if w['planned_cost'] else None
    assert ticket == 34671              # DDP 21~24시 외식 건당 34,671원(g = 2이면 PRD의 g × 17,335.5와 같은 값)
    assert k['sales_per_won'] == pytest.approx(want) if want is not None else k['sales_per_won'] is None
    rows = hub.con.execute("SELECT * FROM offers WHERE wave_id=? AND status!='empty'", (wid,)).fetchall()
    vis = sum(1 for o in rows if o['status'] == 'visited')
    full = sum(1 for o in rows if o['status'] == 'full')
    assert k['visits'] == vis
    assert k['full_rate'] == (full / (vis + full) if vis + full else None)
    assert k['reward_paid'] == sum(x['amount'] for x in hub.con.execute('SELECT amount FROM ledger WHERE wave_id=?', (wid,)))
    chose = [o for o in rows if o['status'] in ('chosen', 'visited', 'full')]
    far = sum(1 for o in chose for c in json.loads(o['stores'])
              if c['store_id'] == o['chosen_store'] and c['dist'] > hub.cfg.far_m)
    assert k['far_share'] == (far / len(chose) if chose else None)
    assert k['loss_rate_none'] == pytest.approx(w['loss_none'] / max(w['teams'], 1))


# ---------- ② 백테스트 도구가 스스로 맞게 재는지: 답을 아는 녹화로 ----------
def test_backtest_measures_known_error(hub):
    import os, sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
    import backtest
    from datetime import datetime, timedelta
    t = datetime(2026, 12, 17, 20, 0)
    actual = lambda m: 40000 - 100 * m                      # 20시부터 1분에 100명씩 준다
    for m in range(0, 240, 5):
        now = t + timedelta(minutes=m)
        ft = now + timedelta(hours=1)
        f = actual(m + 60) * 1.10                           # 서울시 예측은 늘 실제보다 10% 많다
        collector.save(hub.con, collector.parse(_rec(now.strftime('%Y-%m-%d %H:%M'), actual(m), actual(m),
                                                     [(ft.strftime('%Y-%m-%d %H:%M'), f, f)])), m)
    ps = backtest.pairs(hub.con, 'DDP(동대문디자인플라자)')
    assert len(ps) == 36                                    # 20:00~22:55 관측만 1시간 뒤 실측이 있다
    sc = backtest.score(ps, 0.3)
    assert sc['fcst_mape'] == pytest.approx(0.10)
    assert sc['fcst_bias'] > 0
    # 실제 감소 6,000명, 쓴 감소 = 현재 − 1.1×(현재 − 6,000) → 오차 = −0.1×(현재 − 6,000)
    want = sum(abs(max(0, p['now'] - p['fcst']) - 6000) for p in ps) / len(ps)
    assert sc['drop_mae'] == pytest.approx(want)
    assert sc['people_mae'] == pytest.approx(want * 0.3)
    assert sc['drop_bias'] < 0                              # 예측이 많게 나오면 퇴장을 적게 본다
    assert len(backtest.pairs(hub.con, 'DDP(동대문디자인플라자)', (21, 22))) == 12


# ---------- 체험 부스 모드: 참가자 수십 명이 한 회차에서 끝까지 체험 ----------
def test_booth_mode_serves_many_visitors(hub, clock):
    hub.set_params({'booth': 1})
    demo_stores(hub, n=5, total=10, used=8, dist=650)
    w = hub.start_wave('ddp', people=3000)
    planned = {x['store_id']: x['planned'] for x in w['alloc']}
    assert sum(planned.values()) == 5
    for i in range(84):
        o = hub.offers(f'p{i}', 'ddp')
        assert o['status'] == 'offered' and len(o['stores']) == 3, f'{i}번째 참가자 화면이 비었다'
        sid = o['stores'][0]['store_id']
        c = hub.choose(f'p{i}', o['offer_id'], sid)
        assert c['reward'] > 0
        hub.confirm_visit(sid, c['code'])
        clock.t += 20
    k = hub.kpis('ddp')
    assert k['visits'] == 84 and k['reward_paid'] > 0
    rem = {x['store_id']: x['remaining'] for x in hub.con.execute('SELECT * FROM alloc WHERE wave_id=?', (w['id'],))}
    assert rem == planned                                     # 자리가 모두 돌아왔다


def test_booth_mode_never_blank_when_crowded(hub, clock):
    hub.set_params({'booth': 1})
    demo_stores(hub, n=5, total=10, used=8, dist=650)
    w = hub.start_wave('ddp', people=3000)
    outs = [hub.offers(f'q{i}', 'ddp') for i in range(8)]   # 8명이 동시에 찍음, 배정은 5개
    assert all(o['status'] == 'offered' for o in outs)
    held = [o for o in outs if o['reward_on']]
    extra = [o for o in outs if not o['reward_on']]
    assert len(held) == 5 and len(extra) == 3 and all(c['reward'] == 0 for o in extra for c in o['stores'])
    # 보상 없는 대체 추천을 골라도 회차 배정은 건드리지 않는다
    before = {x['store_id']: x['remaining'] for x in hub.con.execute('SELECT * FROM alloc')}
    c = hub.choose('q7', extra[-1]['offer_id'], extra[-1]['stores'][0]['store_id'])
    assert c['reward'] == 0
    hub.confirm_visit(c['chosen_store'], c['code'])
    assert {x['store_id']: x['remaining'] for x in hub.con.execute('SELECT * FROM alloc')} == before
    # 고르지 않고 떠난 사람의 코드는 3분 뒤 풀린다
    o = held[0]
    c = hub.choose(f"q{outs.index(o)}", o['offer_id'], o['stores'][0]['store_id'])
    assert c['code_until'] - hub.now() == hub.cfg.booth_code_ttl_s


def test_booth_off_keeps_prd_behavior(hub):
    demo_stores(hub, n=5, total=10, used=8, dist=650)
    hub.start_wave('ddp', people=3000)
    outs = [hub.offers(f'r{i}', 'ddp') for i in range(6)]
    assert [o['status'] for o in outs] == ['offered'] * 5 + ['empty']
