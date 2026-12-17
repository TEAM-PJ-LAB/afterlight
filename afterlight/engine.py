"""AFTERLIGHT 배분 엔진.

예선 시뮬레이터 sim2.py 전략 D(혼잡 연동)의 '결정' 부분을 순수 함수로 옮겼다.
단위는 가리지 않는다: sim2.py 대조(T1)에서는 좌석·사람, 현장에서는 테이블·팀.

    natural_probs   안내가 없을 때 가게별 자연 선택 확률 p_j ∝ exp(ln cap_j − d_j/λ)
    predict_loss    예측 이탈: 1차 시도에서 넘친 수요가 한 번 더 고르고, 그래도 못 앉은 수요
    capacity        배정 상한: 참여 가게만, (빈 자리 − 안내 없이 올 손님 몫) × φ
    reward_cost     보상 단가 c_j = min(k·max(0, d−d0), cap)
    assign          단가가 낮은 가게부터(같으면 가까운 가게부터) 상한까지 채운다
    plan_wave       위를 묶어 한 회차의 켬/끔과 가게별 배정을 낸다
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np


@dataclass(frozen=True)
class Params:
    lam: float = 250.0      # 자연 선택 거리 감쇠(m)
    k: float = 5.0          # 보상 단가(원/m)
    d0: float = 300.0       # 보상이 붙기 시작하는 거리(m)
    cap: float = 5000.0     # 단위(사람·팀)당 보상 상한(원)
    max_fill: float = 0.7   # φ: 빈 자리 중 AFTERLIGHT가 채울 수 있는 비율
    thr: float = 0.01       # 예측 이탈이 수요의 이 비율 이상이면 보상을 켠다


def reward_cost(d: np.ndarray, p: Params) -> np.ndarray:
    return np.minimum(p.k * np.maximum(0, d - p.d0), p.cap)


def fill_order(cost: np.ndarray, d: np.ndarray) -> np.ndarray:
    """단가 오름차순, 같으면 가까운 순. sim2.py의 ORDER와 같은 호출이어야 결과가 같다."""
    return np.argsort(cost + d * 1e-6)


def utility(size: np.ndarray, d: np.ndarray, p: Params) -> np.ndarray:
    return np.log(size) - d / p.lam


def natural_probs(size: np.ndarray, d: np.ndarray, p: Params) -> np.ndarray:
    u = utility(size, d, p)
    e = np.exp(u - u.max())
    return e / e.sum()


def predict_loss(demand: float, pU: np.ndarray, est: np.ndarray, tries: int = 2) -> float:
    """안내 없이 두면 생길 이탈. tries=2(기본)는 sim2.py 전략 D의 loss_hat과 같은 식(같은 연산 순서).

    tries: 자리가 없을 때 손님이 몇 번까지 다른 가게를 고르고 포기하나(근거 수치 없음).
    기본 2는 예선과 같고, 3·5는 상황판의 범위(낙관 쪽) 계산에만 쓴다. pU가 여러 출발 지점의 합이면
    demand × pU 대신 가게별 기대 수요 벡터를 demand=1, pU=수요 벡터로 넘겨도 1차 시도는 같다."""
    x = demand * pU
    s1 = np.minimum(x, est)
    over1 = (x - s1).sum()
    if tries <= 1:
        return float(over1)
    if tries == 2:
        s2 = np.minimum(over1 * pU, est - s1)
        return float(over1 - s2.sum())
    p = pU / pU.sum() if pU.sum() > 0 else pU
    left = np.asarray(est, dtype=float) - s1
    rem = float(over1)
    for _ in range(tries - 1):
        if rem <= 0:
            break
        y = rem * p
        s = np.minimum(y, left)
        left = left - s
        rem = float((y - s).sum())
    return rem


def _pois_logpmf_table(lam: np.ndarray, kmax: int) -> np.ndarray:
    """가게별 포아송(λ_j) 확률표 P(X_j = k), k = 0..kmax. 로그로 계산해 λ가 커도 넘치지 않는다."""
    k = np.arange(kmax + 1)
    lg = np.array([math.lgamma(x + 1) for x in k])
    lam = np.maximum(np.asarray(lam, dtype=float), 1e-300)
    return np.exp(-lam[:, None] + k[None, :] * np.log(lam)[:, None] - lg[None, :])


def _e_min(pmf: np.ndarray, lam: np.ndarray, c: np.ndarray) -> np.ndarray:
    """E[min(X, c)] = Σ_{k<c} P(X > k)  (X ~ 포아송 λ, 가게마다 c가 다름)."""
    cdf = np.cumsum(pmf, axis=1)
    surv = np.clip(1.0 - cdf, 0.0, 1.0)                   # P(X > k)
    k = np.arange(pmf.shape[1])
    return (surv * (k[None, :] < c[:, None])).sum(1)


def predict_loss_stochastic(demand: float, pU: np.ndarray, est: np.ndarray) -> float:
    """predict_loss(tries=2)와 같은 손님 규칙(같은 확률로 고르고, 자리가 없으면 한 번 더, 그래도 없으면 이탈)의
    '난수까지 반영한' 기대 이탈. predict_loss는 평균 수요 D·p_j로 계산해(min(E[X], c)) 쏠림을 놓치므로
    실제 기대값 E[min(X, c)]보다 이탈을 적게 잡는다(옌센 부등식). 여기서는 가게별 손님 수를 포아송으로 본다
    (가게가 많고 각 p_j가 작으면 다항분포의 주변분포 ≈ 포아송).

      1차: X_j ~ Po(D p_j),  넘침 O = Σ (X_j − c_j)+,  E[O] = Σ (λ_j − E[min(X_j, c_j)])
      2차: Y_j ~ Po(E[O] p_j), 남은 자리 R_j = c_j − min(X_j, c_j),  이탈 = Σ E[(Y_j − R_j)+]
           E[(Y − r)+] = μ − E[min(Y, r)],  R_j의 분포는 X_j의 분포에서 바로 나온다.
    2차에서 O를 기대값으로 두는 근사가 남는다(몬테카를로와 비교해 검증)."""
    est = np.asarray(est, dtype=int)
    D = float(demand)
    if D <= 0:
        return 0.0
    lam = D * pU
    cmax = int(est.max()) if len(est) else 0
    kmax = int(max(cmax, np.max(lam) + 12 * math.sqrt(np.max(lam) + 1) + 12))
    pmf = _pois_logpmf_table(lam, kmax)
    over = lam - _e_min(pmf, lam, est)
    EO = float(over.sum())
    mu = EO * pU
    # E[min(Y, r)] for r = 0..cmax, 가게마다
    pmfY = _pois_logpmf_table(mu, max(cmax, int(np.max(mu) + 12 * math.sqrt(np.max(mu) + 1) + 12)))
    survY = np.clip(1.0 - np.cumsum(pmfY, axis=1), 0.0, 1.0)[:, :cmax + 1]
    eminY = np.concatenate([np.zeros((len(est), 1)), np.cumsum(survY, axis=1)[:, :cmax]], axis=1)   # r=0..cmax
    # R_j = c_j − x (x < c_j), 0 (x ≥ c_j)
    lost = 0.0
    for j in range(len(est)):
        c = int(est[j])
        if c <= 0:
            lost += mu[j]
            continue
        px = pmf[j, :c]                                     # P(X = x), x = 0..c−1  → R = c − x
        r = c - np.arange(c)
        lost += float((px * (mu[j] - eminY[j, r])).sum()) + float(max(0.0, 1.0 - px.sum())) * mu[j]
    return float(lost)


def capacity(est: np.ndarray, org: int, pU: np.ndarray, part: np.ndarray, max_fill: float,
             rounding: str = 'sim2'):
    """(avail, reserve).

    sim2(좌석 단위): reserve_j = min(est_j, ⌈org·p_j⌉), avail_j = ⌊(est_j − reserve_j)·φ⌋.
    nearest(테이블 단위): 둘 다 반올림. 빈 테이블이 1~3개인 가게에서 올림·내림을 겹치면
    배정이 늘 0이 되므로(예: 빈 테이블 2개 → 예약 1, ⌊1×0.7⌋=0) 테이블 단위에서는 반올림한다.
    """
    if rounding == 'sim2':
        reserve = np.minimum(est, np.ceil(org * pU).astype(int))
        cap = np.floor((est - reserve) * max_fill)
    elif rounding == 'nearest':
        reserve = np.minimum(est, np.floor(org * pU + 0.5).astype(int))
        cap = np.floor((est - reserve) * max_fill + 0.5)
    else:
        raise ValueError(rounding)
    avail = np.where(part, cap.astype(int), 0)
    return np.maximum(avail, 0), reserve


def assign(need: int, avail: np.ndarray, order: np.ndarray):
    """정렬 배정. (가게별 배정량, 못 채운 수요)."""
    plan = np.zeros(len(avail), dtype=int)
    for i in order:
        if need == 0:
            break
        take = min(int(avail[i]), need)
        if take <= 0:
            continue
        plan[i] = take
        need -= take
    return plan, need


@dataclass
class WavePlan:
    demand: int                  # 회차 수요(단위 수)
    comply: int                  # 안내를 받아들일 수요
    loss_none: float             # 안내 없이 두면 생길 예측 이탈
    on: bool                     # 보상 켬 여부
    plan: np.ndarray             # 가게별 배정량
    unmet: int                   # 상한이 모자라 못 채운 수요
    cost: np.ndarray             # 가게별 보상 단가
    loss_with: float = 0.0       # 배정 뒤 예측 이탈
    reserve: np.ndarray = field(default_factory=lambda: np.zeros(0, int))


def plan_wave(demand: int, comply: int, size: np.ndarray, est: np.ndarray, d: np.ndarray,
              part: np.ndarray, p: Params, cost: np.ndarray | None = None,
              order: np.ndarray | None = None, rounding: str = 'sim2', loss=None) -> WavePlan:
    """한 회차의 결정. est는 가게별 빈 자리(정수), part는 안내 가능 가게(참여·영업 중)."""
    est = np.asarray(est, dtype=int)
    cost = reward_cost(d, p) if cost is None else cost
    order = fill_order(cost, d) if order is None else order
    pU = natural_probs(size, d, p)
    loss = loss or predict_loss                      # 기본: PRD 식. 허브 'loss_model=stochastic'이면 난수 반영 식
    loss_none = loss(demand, pU, est)
    org = demand - comply
    if demand <= 0 or loss_none < p.thr * demand:
        return WavePlan(demand, comply, loss_none, False, np.zeros(len(est), int), comply, cost,
                        loss_with=loss_none, reserve=np.zeros(len(est), int))
    avail, reserve = capacity(est, org, pU, part, p.max_fill, rounding)
    plan, unmet = assign(comply, avail, order)
    loss_with = loss(org + unmet, pU, est - plan)
    return WavePlan(demand, comply, loss_none, True, plan, unmet, cost, loss_with=loss_with, reserve=reserve)


# ---------- 출발 지점이 여럿일 때(PRD 일반형, P1) ----------
@dataclass
class MultiPlan:
    on: bool
    loss_none: float
    loss_with: float
    plan: np.ndarray            # (출발 지점 수, 가게 수) 배정
    unmet: np.ndarray           # 출발 지점별 못 채운 수요
    cost: np.ndarray            # (출발 지점 수, 가게 수) 보상 단가
    demand: np.ndarray
    comply: np.ndarray


def min_cost_assign(need: np.ndarray, avail: np.ndarray, cost: np.ndarray, d: np.ndarray):
    """최소비용유량(수송 문제, PRD 일반형): min Σ_ij w_ij x_ij,  Σ_j x_ij ≤ need_i,  Σ_i x_ij ≤ avail_j,
    보낼 수 있는 만큼 다 보낸다. w_ij = c_ij + d_ij·10⁻⁶ (단가가 같으면 가까운 가게, fill_order와 같은 동률 처리).

    연속 최단 증가 경로법: 남은 그래프(출발 지점→가게는 비용 +w, 이미 보낸 몫은 가게→출발 지점 비용 −w)에서
    벨만-포드로 가장 싼 경로를 찾아 병목만큼 보낸다. 되돌림 경로 덕분에 '먼저 보낸 출발 지점이 싼 가게를
    차지해서 전체가 비싸지는' 일을 바로잡는다. 출발 지점이 1곳이면 assign(정렬 배정)과 같은 결과."""
    full_avail = np.asarray(avail, dtype=int)
    live = np.flatnonzero(full_avail > 0)
    if len(live) < full_avail.size:
        # 자리가 0인 가게는 해에 영향이 없다: 배정 가능한 가게만으로 풀고 제자리에 돌려놓는다(같은 최적해, 계산량↓)
        sub, left = min_cost_assign(need, full_avail[live], np.asarray(cost)[:, live], np.asarray(d)[:, live])
        out = np.zeros((cost.shape[0], full_avail.size), dtype=int)
        out[:, live] = sub
        return out, left
    n_o, n_s = cost.shape
    w = np.asarray(cost, float) + np.asarray(d, float) * 1e-6
    plan = np.zeros((n_o, n_s), dtype=int)
    need = np.asarray(need, dtype=int).copy()
    cap = np.asarray(avail, dtype=int).copy()
    INF = float('inf')
    for _ in range(4 * (n_o + n_s) + 10):
        if need.sum() <= 0 or cap.sum() <= 0:
            break
        dO = np.where(need > 0, 0.0, INF)
        pO = np.full(n_o, -1)                 # -1: 출발점(남은 수요)에서 바로, j: 가게 j에서 되돌림으로 옴
        dJ = np.full(n_s, INF)
        pJ = np.full(n_s, -1)                 # 이 가게에 온 출발 지점
        for _pass in range(n_o + 2):          # 경로는 출발 지점을 많아야 n_o번 지난다
            changed = False
            for i in range(n_o):
                if dO[i] == INF:
                    continue
                cand = dO[i] + w[i]
                m = cand < dJ - 1e-12
                if m.any():
                    dJ[m] = cand[m]; pJ[m] = i; changed = True
            for i in range(n_o):
                js = np.flatnonzero(plan[i] > 0)
                if len(js) == 0:
                    continue
                cand = dJ[js] - w[i, js]
                k = int(np.argmin(cand))
                if cand[k] < dO[i] - 1e-12:
                    dO[i] = cand[k]; pO[i] = js[k]; changed = True
            if not changed:
                break
        open_j = np.flatnonzero((cap > 0) & (dJ < INF))
        if len(open_j) == 0:
            break
        j = int(open_j[np.argmin(dJ[open_j])])
        end, flow, path = j, int(cap[j]), []
        seen = set()
        while True:
            i = int(pJ[j])
            path.append((i, j, +1))
            if pO[i] == -1:
                flow = min(flow, int(need[i])); root = i
                break
            j2 = int(pO[i])
            path.append((i, j2, -1))
            flow = min(flow, int(plan[i, j2]))
            if (i, j2) in seen:               # 안전장치: 있어서는 안 되는 순환
                raise RuntimeError('min_cost_assign: 경로 순환')
            seen.add((i, j2))
            j = j2
        if flow <= 0:
            break
        for i, jj, sgn in path:
            plan[i, jj] += sgn * flow
        need[root] -= flow
        cap[end] -= flow
    return plan, need


def _largest_remainder(total: int, weights: np.ndarray) -> np.ndarray:
    w = np.asarray(weights, dtype=float)
    if total <= 0 or w.sum() <= 0:
        return np.zeros(len(w), dtype=int)
    raw = total * w / w.sum()
    out = np.floor(raw).astype(int)
    for k in np.argsort(-(raw - out), kind='stable')[:total - int(out.sum())]:
        out[k] += 1
    return out


def fair_min_cost_assign(need: np.ndarray, avail: np.ndarray, cost: np.ndarray, d: np.ndarray):
    """자리가 모자랄 때 비용만 보면 가까운(싼) 출구가 자리를 다 가져가 어떤 출구 손님은 추천을 하나도 못 받는다.
    그래서 ① 전체 자리를 출구별 수요 비율로 먼저 나눈 몫(quota) 안에서 최소비용유량, ② 남은 자리와 남은 수요로
    한 번 더 최소비용유량. 자리가 충분하면(①에서 다 채움) min_cost_assign과 같은 결과."""
    need = np.asarray(need, dtype=int)
    total = int(np.asarray(avail).sum())
    if need.sum() <= total:
        return min_cost_assign(need, avail, cost, d)
    quota = np.minimum(need, _largest_remainder(total, need))
    p1, _ = min_cost_assign(quota, avail, cost, d)
    p2, _ = min_cost_assign(need - p1.sum(1), np.asarray(avail) - p1.sum(0), cost, d)
    plan = p1 + p2
    return plan, need - plan.sum(1)


def plan_wave_multi(demand: np.ndarray, comply: np.ndarray, size: np.ndarray, est: np.ndarray, d: np.ndarray,
                    part: np.ndarray, p: Params, rounding: str = 'nearest', tries: int = 2, loss=None) -> MultiPlan:
    """출발 지점이 여럿인 한 회차. d는 (출발 지점 수, 가게 수) 도보 거리.

    자연 선택은 출발 지점마다 따로(p_ij ∝ exp(ln size_j − d_ij/λ)), 가게별 기대 수요는 그 합.
    예약 = min(빈 테이블, 반올림(Σ_i 비수락_i × p_ij)), 상한 = 반올림((빈 − 예약) × φ), 참여 가게만.
    배정은 min_cost_assign(PRD 일반형). 출발 지점이 1곳이면 plan_wave와 같은 결과."""
    demand = np.asarray(demand, dtype=int); comply = np.asarray(comply, dtype=int)
    est = np.asarray(est, dtype=int)
    n_o = len(demand)
    P = np.vstack([natural_probs(size, d[i], p) for i in range(n_o)])
    cost = np.vstack([reward_cost(d[i], p) for i in range(n_o)])
    D = int(demand.sum())
    x = (demand[:, None] * P).sum(0)                        # 가게별 기대 수요
    pmix = x / D if D else P[0]
    lf = loss or (lambda dd, pp, ee: predict_loss(dd, pp, ee, tries))
    loss_none = lf(D, pmix, est) if D else 0.0
    org = demand - comply
    if D <= 0 or loss_none < p.thr * D:
        return MultiPlan(False, loss_none, loss_none, np.zeros((n_o, len(est)), int), comply.copy(), cost, demand, comply)
    r_x = (org[:, None] * P).sum(0)
    R = (lambda v: np.floor(v + 0.5)) if rounding == 'nearest' else np.ceil
    reserve = np.minimum(est, R(r_x).astype(int))
    capf = (est - reserve) * p.max_fill
    avail = np.maximum(np.where(part, (np.floor(capf + 0.5) if rounding == 'nearest' else np.floor(capf)).astype(int), 0), 0)
    plan, unmet = fair_min_cost_assign(comply, avail, cost, d)
    rest = (org + unmet)
    xr = (rest[:, None] * P).sum(0)
    Dr = float(rest.sum())
    loss_with = lf(Dr, xr / Dr, est - plan.sum(0)) if Dr > 0 else 0.0
    return MultiPlan(True, loss_none, loss_with, plan, unmet, cost, demand, comply)
