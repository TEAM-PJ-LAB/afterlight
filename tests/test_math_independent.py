"""엔진 수학을 '우리 코드가 아닌 방법'으로 다시 검증한다.

sim2.py 대조(T1)는 같은 사람이 짠 두 코드가 같다는 것만 보여 준다. 여기서는 독립된 방법과 비교한다.

  V1 확률:     파이썬 Decimal 50자리 정밀도로 다시 계산한 소프트맥스와 비교
  V2 이탈식:   분수(Fraction, 오차 0) 연산으로 따로 짠 식과 비교
  V3 배정 최적성: 범용 선형계획 풀이기(scipy linprog)와 최소비용유량(networkx)의 최적값과 비교
  V4 상한식:   PRD 문장을 그대로 옮긴 계산과 비교
  V5 성질:     수요가 늘면 이탈이 줄지 않고, 빈 자리가 늘면 이탈이 늘지 않는다(단조성)
  V6 몬테카를로: 손님 한 팀 한 팀을 난수로 움직인 시뮬레이션과 기대값 식의 차이(근사 오차)를 잰다

scipy·networkx는 검증에만 쓰고 허브(라즈베리파이)에는 필요 없다. 없으면 V3는 건너뛴다.
"""
from decimal import Decimal, getcontext
from fractions import Fraction

import numpy as np
import pytest

from afterlight import engine as E

P = E.Params()


def rand_case(seed, n=None):
    rng = np.random.default_rng(seed)
    n = n or int(rng.integers(2, 60))
    return (rng, n, rng.integers(1, 30, n).astype(float), rng.integers(0, 10, n), rng.uniform(0, 1500, n),
            rng.random(n) < 0.5)


# ---------- V1 ----------
@pytest.mark.parametrize('seed', range(100))
def test_v1_softmax_high_precision(seed):
    getcontext().prec = 50
    _, n, size, _, d, _ = rand_case(seed)
    u = [Decimal(float(s)).ln() - Decimal(float(x)) / Decimal(250) for s, x in zip(size, d)]
    e = [x.exp() for x in u]
    tot = sum(e)
    exact = [float(x / tot) for x in e]
    assert np.allclose(E.natural_probs(size, d, P), exact, rtol=1e-12, atol=1e-15)


# ---------- V2 ----------
def loss_fraction(D, p, est):
    """PRD 배분 엔진 명세 4번 문장을 분수로 그대로 옮김(엔진 코드를 보지 않고 작성)."""
    x = [Fraction(D) * pi for pi in p]
    s1 = [min(xi, Fraction(int(e))) for xi, e in zip(x, est)]
    over1 = sum(xi - si for xi, si in zip(x, s1))
    s2 = [min(over1 * pi, Fraction(int(e)) - si) for pi, e, si in zip(p, est, s1)]
    return over1 - sum(s2)


@pytest.mark.parametrize('seed', range(200))
def test_v2_loss_exact_arithmetic(seed):
    rng, n, size, est, d, _ = rand_case(seed)
    p = E.natural_probs(size, d, P)
    pf = [Fraction(float(x)) for x in p]
    D = int(rng.integers(0, 400))
    assert E.predict_loss(D, p, est) == pytest.approx(float(loss_fraction(D, pf, est)), rel=1e-12, abs=1e-9)


# ---------- V3 ----------
@pytest.mark.parametrize('seed', range(150))
def test_v3_assignment_is_optimal_lp(seed):
    linprog = pytest.importorskip('scipy.optimize').linprog
    rng, n, size, est, d, part = rand_case(seed)
    cost = E.reward_cost(d, P)
    avail = np.where(part, rng.integers(0, 6, n), 0)
    need = int(rng.integers(0, avail.sum() + 1)) if avail.sum() else 0
    plan, unmet = E.assign(need, avail, E.fill_order(cost, d))
    assert unmet == 0
    if need == 0:
        return
    # min Σ c_j x_j  s.t.  Σ x_j = need,  0 ≤ x_j ≤ avail_j   (PRD 일반형에서 출발 지점 1곳)
    res = linprog(cost, A_eq=[np.ones(n)], b_eq=[need], bounds=list(zip([0] * n, avail)), method='highs')
    assert res.status == 0
    assert float((plan * cost).sum()) == pytest.approx(res.fun, abs=1e-6)


@pytest.mark.parametrize('seed', range(50))
def test_v3_assignment_is_optimal_min_cost_flow(seed):
    nx = pytest.importorskip('networkx')
    rng, n, size, est, d, part = rand_case(seed)
    cost = np.round(E.reward_cost(d, P)).astype(int)        # networkx는 정수 비용
    avail = np.where(part, rng.integers(0, 6, n), 0)
    need = int(rng.integers(0, avail.sum() + 1)) if avail.sum() else 0
    if need == 0:
        return
    g = nx.DiGraph()
    g.add_node('o', demand=-need)
    g.add_node('t', demand=need)
    for j in range(n):
        if avail[j]:
            g.add_edge('o', j, capacity=int(avail[j]), weight=int(cost[j]))
            g.add_edge(j, 't', capacity=int(avail[j]), weight=0)
    best = nx.min_cost_flow_cost(g)
    plan, _ = E.assign(need, avail, E.fill_order(cost.astype(float), d))
    assert int((plan * cost).sum()) == best


# ---------- V4 ----------
@pytest.mark.parametrize('seed', range(100))
def test_v4_capacity_matches_prd_sentence(seed):
    rng, n, size, est, d, part = rand_case(seed)
    p = E.natural_probs(size, d, P)
    org = int(rng.integers(0, 300))
    avail, reserve = E.capacity(est, org, p, part, 0.7, 'nearest')
    for j in range(n):
        r = min(int(est[j]), int(np.floor(org * p[j] + 0.5)))              # 예약 = min(빈 테이블, 반올림(비수락 × p))
        a = int(np.floor((est[j] - r) * 0.7 + 0.5)) if part[j] else 0      # 상한 = 반올림((빈 − 예약) × φ), 참여만
        assert (reserve[j], avail[j]) == (r, max(a, 0))


# ---------- V5 ----------
@pytest.mark.parametrize('seed', range(100))
def test_v5_monotonic(seed):
    rng, n, size, est, d, _ = rand_case(seed)
    p = E.natural_probs(size, d, P)
    Ds = np.sort(rng.integers(0, 500, 6))
    losses = [E.predict_loss(int(x), p, est) for x in Ds]
    assert all(b >= a - 1e-9 for a, b in zip(losses, losses[1:])), '수요가 늘었는데 이탈이 줄었다'
    more = est + rng.integers(0, 3, n)
    D = int(Ds[-1])
    assert E.predict_loss(D, p, more) <= E.predict_loss(D, p, est) + 1e-9, '자리가 늘었는데 이탈이 늘었다'
    # 이탈은 물리적 최소(수요 − 전체 빈 자리) 이상이고 수요 이하
    assert max(0, D - est.sum()) - 1e-9 <= E.predict_loss(D, p, est) <= D + 1e-9


# ---------- V6 ----------
def simulate_loss(D, p, est, rng, runs=4000):
    """손님 한 팀씩: p대로 고르고, 자리가 없으면 p대로 한 번 더, 그래도 없으면 이탈(예선 sim2 손님 규칙)."""
    out = np.empty(runs)
    for r in range(runs):
        free = est.astype(int).copy()
        first = rng.multinomial(D, p)
        take = np.minimum(first, free); free -= take
        rem = int((first - take).sum())
        second = rng.multinomial(rem, p)
        take2 = np.minimum(second, free)
        out[r] = rem - take2.sum()
    return out.mean()


def test_v6_expected_value_formula_vs_simulation():
    """predict_loss는 '기대 수요'로 계산한다(min(E[X], c)). 실제 기대 이탈은 E[min(X, c)] 기준이라
    난수 흔들림만큼 차이가 난다(옌센 부등식). 그 차이가 얼마인지 잰다. 회귀 방지용 기준: 수요의 10% 이내."""
    rng = np.random.default_rng(7)
    gaps = []
    for seed in range(12):
        _, n, size, est, d, _ = rand_case(100 + seed, n=40)
        p = E.natural_probs(size, d, P)
        D = int(est.sum() * rng.uniform(0.5, 1.5))
        sim = simulate_loss(D, p, est, rng, runs=800)
        gaps.append((E.predict_loss(D, p, est) - sim) / max(D, 1))
    gaps = np.array(gaps)
    assert np.abs(gaps).max() < 0.10
    assert gaps.mean() <= 0.0 + 1e-9 or abs(gaps.mean()) < 0.02
