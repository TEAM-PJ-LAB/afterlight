"""효과 기준 배분(alloc_mode='effective') 검증.

E1 빠른 순위 계산 = 행렬 계산    E2 PRD 배정보다 순이익이 나빠지지 않음·제약 지킴(무작위, 출구 1~3곳)
E3 작은 문제는 전수 탐색 최적과 같음   E4 허브 회차·추천·지표   E5 시간 제한
"""
import itertools

import numpy as np
import pytest

from afterlight import engine as E
from conftest import demo_stores

P_ = E.Params()
GT = 34671.0


def mk(seed, n_o=None, n=None):
    rng = np.random.default_rng(seed)
    n_o = n_o or int(rng.integers(1, 4)); n = n or int(rng.integers(5, 300))
    d = rng.uniform(0, 1500, (n_o, n))
    size = rng.integers(1, 20, n).astype(float)
    P = np.vstack([E.natural_probs(size, d[i], P_) for i in range(n_o)])
    est = rng.integers(0, 6, n)
    cost = np.vstack([E.reward_cost(d[i], P_) for i in range(n_o)])
    mk.size = size
    return rng, n_o, n, d, P, est, cost


@pytest.mark.parametrize('seed', range(80))
def test_e1_fast_rank_equals_dense(seed):
    rng, n_o, n, d, P, est, cost = mk(seed)
    plan = np.zeros((n_o, n), int); m = min(n, 40)
    plan[:, :m] = rng.integers(0, 3, (n_o, m)); plan = np.minimum(plan, est[None, :] // n_o)
    unmet, org = rng.integers(0, 20, n_o), rng.integers(0, 300, n_o)
    rem = list(zip(*np.nonzero(plan)))
    add = [(i, j) for i in range(n_o) for j in range(n) if est[j] - plan.sum(0)[j] > 0][:200]
    for cells, sg in ((rem, -1), (add, 1)):
        if cells:
            assert np.allclose(E._rank(plan, unmet, org, P, est, cells, sg),
                               E._rank_dense(plan, unmet, org, P, est, cells, sg), atol=1e-9)


@pytest.mark.parametrize('seed', range(60))
@pytest.mark.parametrize('lname', ['prd', 'stochastic'])
def test_e2_never_worse_and_feasible(seed, lname):
    lf = E.predict_loss if lname == 'prd' else E.predict_loss_stochastic
    rng, n_o, n, d, P, est, cost = mk(1000 + seed)
    dem = rng.integers(20, 400, n_o); com = (dem * 0.5).astype(int); org = dem - com
    m = E.plan_wave_multi(dem, com, mk.size, est, d, np.ones(n, bool), E.Params(thr=-1.0), loss=lf)
    avail = E.capacity_multi(est, org, P, np.ones(n, bool), 0.7)
    pl, um, info = E.improve_plan(m.plan, m.unmet, org, P, est, avail, cost, GT, 1.1, lf)
    assert (pl >= 0).all() and (pl.sum(0) <= avail).all() and ((pl.sum(1) + um) == com).all()
    assert info['net_end'] >= info['net_start'] - 1e-6
    v = -E._loss_after(lf, pl, um, org, P, est) * GT - 1.1 * float((pl * cost).sum())
    assert v == pytest.approx(info['net_end'], abs=1e-6)


@pytest.mark.parametrize('seed', range(150))
def test_e3_small_problems_reach_exhaustive_optimum(seed):
    rng = np.random.default_rng(7000 + seed)
    n = int(rng.integers(2, 6))
    size = rng.integers(2, 15, n).astype(float); est = rng.integers(0, 4, n); d = rng.uniform(100, 1400, n)
    D = int(rng.integers(2, 14)); C = int(rng.integers(1, D + 1))
    w = E.plan_wave(D, C, size, est, d, np.ones(n, bool), E.Params(thr=-1.0), rounding='nearest')
    p = E.natural_probs(size, d, P_); cost = E.reward_cost(d, P_)
    avail, _ = E.capacity(est, D - C, p, np.ones(n, bool), 0.7, 'nearest')
    org, Pm = np.array([D - C]), p[None, :]
    net = lambda pl: -E._loss_after(E.predict_loss, pl[None, :], np.array([C - pl.sum()]), org, Pm, est) * GT \
        - 1.1 * float((pl * cost).sum())
    best = max(net(np.array(c)) for c in itertools.product(*[range(a + 1) for a in avail]) if sum(c) <= C)
    pl, um, info = E.improve_plan(w.plan[None, :], np.array([w.unmet]), org, Pm, est, avail, cost[None, :], GT, 1.1)
    assert info['net_end'] == pytest.approx(best, abs=1e-6)


def test_e3_drops_harmful_allocation():
    """배정이 원래 그 가게에 올 손님을 밀어내 이탈을 늘리면, 보상이 0원이어도 뺀다."""
    p = np.array([0.9, 0.1]); est = np.array([2, 0]); cost = np.zeros((1, 2))
    plan = np.array([[2, 0]]); org = np.array([3])
    pl, um, info = E.improve_plan(plan, np.array([0]), org, p[None, :], est, np.array([2, 0]), cost, GT, 1.1)
    assert info['net_end'] >= info['net_start']


def test_e4_hub_effective_wave(hub, clock):
    demo_stores(hub, n=5, total=10, used=8, dist=650)
    hub.set_params({'virtual_part': 0.2, 'alloc_mode': 'effective'})
    w = hub.start_wave('ddp', people=3000)
    imp = w['extra']['improve']
    assert w['extra']['alloc_mode'] == 'effective' and imp['net_end'] >= imp['net_start'] - 1e-6
    assert w['planned_cost'] == pytest.approx(sum(x['planned'] * x['reward'] for x in w['alloc']))
    hub.set_params({'alloc_mode': 'prd'})
    w0 = hub.start_wave('ddp', people=3000)
    net = lambda x: (x['loss_none'] - x['loss_with']) * hub.cfg.group * hub.cfg.ticket - 1.1 * x['planned_cost']
    assert net(w) >= net(w0) - 1e-6
    # 효과 기준 회차도 추천·선택·방문이 그대로 돈다
    hub.set_params({'alloc_mode': 'effective'})
    w = hub.start_wave('ddp', people=3000)
    o = hub.offers('e4', 'ddp')
    if w['alloc']:
        assert o['status'] == 'offered'
        c = hub.choose('e4', o['offer_id'], o['stores'][0]['store_id'])
        assert hub.confirm_visit(c['chosen_store'], c['code'])['result'] == 'seated'


def test_e4_hub_effective_multi_and_stochastic(hub):
    demo_stores(hub, n=8, total=10, used=6, dist=650)
    hub.set_params({'virtual_part': 0.2, 'alloc_mode': 'effective', 'loss_model': 'stochastic'})
    w = hub.start_wave('ddp', origin='*', people=6000)
    imp = w['extra']['improve']
    assert imp['net_end'] >= imp['net_start'] - 1e-6


def test_e5_time_budget(hub):
    demo_stores(hub, n=5, total=10, used=8, dist=650)
    hub.set_params({'virtual_part': 0.2, 'alloc_mode': 'effective'})
    hub.cfg.opt_time_s = 1e-6                       # 허브는 최소 0.05초를 준다(회차 전체 시간 기준)
    w = hub.start_wave('ddp', people=3000)
    imp = w['extra']['improve']
    assert imp['net_end'] >= imp['net_start'] - 1e-6
    # 엔진에 아주 작은 시간을 주면 상한에 걸리고, 그래도 시작 배정보다 나빠지지 않는다
    rng, n_o, n, d, P, est, cost = mk(77, n_o=2, n=300)
    dem = np.array([300, 200]); com = dem // 2; org = dem - com
    m = E.plan_wave_multi(dem, com, mk.size, est, d, np.ones(n, bool), E.Params(thr=-1.0))
    avail = E.capacity_multi(est, org, P, np.ones(n, bool), 0.7)
    pl, um, info = E.improve_plan(m.plan, m.unmet, org, P, est, avail, cost, GT, 1.1, time_budget=1e-9)
    assert info['timed_out'] and info['net_end'] >= info['net_start'] - 1e-6


def test_e5_bad_param(hub):
    from afterlight.hub import HubError
    with pytest.raises(HubError):
        hub.set_params({'alloc_mode': 'greedy'})
    with pytest.raises(HubError):
        hub.set_params({'min_return': -1})
