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
import time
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


def _binom_pmf_table(n: int, p: np.ndarray, kmax: int) -> np.ndarray:
    """가게별 이항분포 P(X_j = k), X_j ~ Bin(n, p_j), k = 0..kmax. 한 팀씩 p_j로 고르는 1차 시도의 정확한 분포."""
    k = np.arange(kmax + 1)
    lgk = np.array([math.lgamma(x + 1) for x in k])
    lgnk = np.array([math.lgamma(n - x + 1) if x <= n else 0.0 for x in k])
    p = np.clip(np.asarray(p, dtype=float), 0.0, 1.0)
    with np.errstate(divide='ignore', invalid='ignore'):
        lp = np.where(p > 0, np.log(np.where(p > 0, p, 1.0)), -np.inf)
        lq = np.where(p < 1, np.log1p(-np.where(p < 1, p, 0.0)), -np.inf)
        a = k[None, :] * lp[:, None]
        b = (n - k)[None, :] * lq[:, None]
        a = np.where(k[None, :] == 0, 0.0, a)              # 0 × log 0 = 0
        b = np.where((n - k)[None, :] == 0, 0.0, b)
        out = np.exp(math.lgamma(n + 1) - lgk[None, :] - lgnk[None, :] + a + b)
    out[:, k > n] = 0.0
    return np.nan_to_num(out, nan=0.0, posinf=0.0)


def _e_min(pmf: np.ndarray, lam: np.ndarray, c: np.ndarray) -> np.ndarray:
    """E[min(X, c)] = Σ_{k<c} P(X > k)  (X ~ 포아송 λ, 가게마다 c가 다름)."""
    cdf = np.cumsum(pmf, axis=1)
    surv = np.clip(1.0 - cdf, 0.0, 1.0)                   # P(X > k)
    k = np.arange(pmf.shape[1])
    return (surv * (k[None, :] < c[:, None])).sum(1)


def predict_loss_stochastic(demand: float, pU: np.ndarray, est: np.ndarray, parts=None) -> float:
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
    if parts is not None and len(parts) > 1:
        lam = sum(float(n_i) * np.asarray(p_i) for n_i, p_i in parts)
    # 빈 테이블이 0인 가게는 표가 필요 없다: 온 손님은 모두 넘치고(E[min(X, 0)] = 0) 2차에도 남은 자리가 없다
    # (이탈 = 2차 기대 손님 μ_j). 그래서 확률표는 빈 테이블이 있는 가게(S)만 만든다(작은 가게가 많아 계산량이 크게 준다).
    S = est > 0
    lamS, estS = lam[S], est[S]
    cmax = int(estS.max()) if len(estS) else 0
    # 필요한 확률은 k < c_j(빈 테이블 수)까지뿐이다(그 위는 '다 참' 하나로 묶인다). 표를 c_max까지만 만든다:
    # 퇴장 인원이 커도(λ가 커도) 계산량이 늘지 않는다.
    kmax = max(cmax, 1)
    over = lam.copy()                                       # S 밖은 온 만큼 다 넘친다
    if len(estS):
        # 1차: D팀이 각자 p_j로 고른다 → 가게별 손님 수는 이항분포 Bin(D, p_j)(정확). 한 가게에 몰릴 때(p_j가 클 때)
        # 포아송 근사는 이탈을 크게 잡았다(p=0.7: 8.47 vs 실제 8.00, 독립 검토). D가 정수가 아니면 포아송.
        if parts is not None and len(parts) > 1:
            # 출발 지점이 여럿: 가게 j 손님 수 = Σ_i Bin(D_i, p_ij). 평균 확률 하나의 이항분포보다 퍼짐이 작다(독립 검토).
            # 출발 지점별 이항분포를 k_max까지 잘라 합성곱한다(필요한 건 k < c_j뿐).
            pmf = None
            for n_i, p_i in parts:
                n_i = int(round(float(n_i)))
                if n_i <= 0:
                    continue
                t = _binom_pmf_table(n_i, np.asarray(p_i)[S], kmax)
                if pmf is None:
                    pmf = t
                else:
                    out = np.zeros_like(pmf)
                    for m in range(kmax + 1):
                        out[:, m:] += pmf[:, [m]] * t[:, :kmax + 1 - m]
                    pmf = out
            if pmf is None:
                pmf = np.zeros((len(estS), kmax + 1)); pmf[:, 0] = 1.0
        elif abs(D - round(D)) < 1e-6 and D <= 2_000_000:
            pmf = _binom_pmf_table(int(round(D)), pU[S], kmax)
        else:
            pmf = _pois_logpmf_table(lamS, kmax)
        over[S] = lamS - _e_min(pmf, lamS, estS)
    EO = float(over.sum())
    mu = EO * pU
    lost = float(mu[~S].sum())                              # 빈 테이블 0인 가게로 2차에 간 손님은 모두 이탈
    if cmax == 0:
        return max(0.0, lost)
    muS = mu[S]
    # E[min(Y, r)] for r = 0..cmax, 가게마다
    pmfY = _pois_logpmf_table(muS, kmax)
    survY = np.clip(1.0 - np.cumsum(pmfY, axis=1), 0.0, 1.0)[:, :cmax + 1]
    eminY = np.concatenate([np.zeros((len(estS), 1)), np.cumsum(survY, axis=1)[:, :cmax]], axis=1)   # r=0..cmax
    # R_j = c_j − x (x < c_j), 0 (x ≥ c_j). 가게마다 돌지 않고 (가게 × x) 표 한 번으로 계산
    x = np.arange(cmax)[None, :]
    inside = x < estS[:, None]                              # x < c_j 인 칸만
    px = np.where(inside, pmf[:, :cmax], 0.0)               # P(X_j = x)
    r = np.clip(estS[:, None] - x, 0, cmax)                 # 남은 자리 c_j − x
    em = np.take_along_axis(eminY, r, axis=1)               # E[min(Y_j, r)]
    lost += float(((px * (muS[:, None] - em)).sum(1) + np.clip(1.0 - px.sum(1), 0.0, 1.0) * muS).sum())
    return max(0.0, lost)                                   # 자리가 넉넉할 때 생기는 −1e-13 같은 반올림 잔여는 0


def _half_up(v):
    """PRD의 '반올림'(0.5는 올림). 45 × 0.7 = 31.4999…96 같은 부동소수 오차를 0.5로 본다(허브 _r와 같은 1e-9).
    예전에는 이 오차로 31.5가 31이 됐다(테이블 1개, 빈 − 예약이 45·85·165… 같은 값에서만)."""
    return np.floor(np.asarray(v, dtype=float) + 0.5 + 1e-9)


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
        reserve = np.minimum(est, _half_up(org * pU).astype(int))
        cap = _half_up((est - reserve) * max_fill)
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
    # 정수 비용: 단가(0.01원 단위) × 10⁶ + 거리(0.1m 단위). 실수로 계산하면 단가가 클 때(예: 1m당 100원)
    # 10⁻¹¹ 크기의 반올림 오차가 쌓여 가짜 음의 순환이 생기고 경로가 꼬였다(퍼징으로 발견). 정수면 정확하다.
    w = (np.round(np.asarray(cost, float) * 100).astype(np.int64) * 1_000_000
         + np.round(np.asarray(d, float) * 10).astype(np.int64))
    plan = np.zeros((n_o, n_s), dtype=int)
    need = np.asarray(need, dtype=int).copy()
    cap = np.asarray(avail, dtype=int).copy()
    INF = np.int64(2 ** 62)
    for _ in range(4 * (n_o + n_s) + 10):
        if need.sum() <= 0 or cap.sum() <= 0:
            break
        dO = np.where(need > 0, np.int64(0), INF).astype(np.int64)
        pO = np.full(n_o, -1)                 # -1: 출발점(남은 수요)에서 바로, j: 가게 j에서 되돌림으로 옴
        dJ = np.full(n_s, INF, dtype=np.int64)
        pJ = np.full(n_s, -1)                 # 이 가게에 온 출발 지점
        for _pass in range(n_o + 2):          # 경로는 출발 지점을 많아야 n_o번 지난다
            changed = False
            for i in range(n_o):
                if dO[i] == INF:
                    continue
                cand = dO[i] + w[i]
                m = cand < dJ
                if m.any():
                    dJ[m] = cand[m]; pJ[m] = i; changed = True
            for i in range(n_o):
                js = np.flatnonzero(plan[i] > 0)
                if len(js) == 0:
                    continue
                cand = np.where(dJ[js] >= INF, INF, dJ[js] - w[i, js])
                k = int(np.argmin(cand))
                if cand[k] < dO[i]:
                    dO[i] = cand[k]; pO[i] = js[k]; changed = True
            if not changed:
                break
        open_j = np.flatnonzero((cap > 0) & (dJ < INF))
        if len(open_j) == 0:
            break
        # 묶어 보내기(결과는 한 번씩 다시 계산할 때와 같다): 남은 수요가 있는 출발 지점에서 가게로 '바로' 가는
        # 경로는 보내도 다른 거리를 바꾸지 않는다(새로 생기는 되돌림은 그 출발 지점으로만 가고, 그 지점의 거리는
        # 여전히 0). 그래서 거리 순서대로 바로 가는 경로를 연달아 보내고, 되돌림이 필요한 경로를 만나거나 어떤
        # 출발 지점의 수요가 0이 되면 그때만 거리를 다시 계산한다.
        order = open_j[np.argsort(dJ[open_j], kind='stable')]
        sent = False
        for j in order:
            j = int(j)
            i = int(pJ[j])
            if pO[i] != -1:
                break                          # 되돌림이 필요한 경로: 아래 일반 처리(처음이면) 또는 다시 계산
            if need[i] <= 0:
                break
            f = min(int(cap[j]), int(need[i]))
            plan[i, j] += f; need[i] -= f; cap[j] -= f
            sent = True
            if need[i] == 0:
                break
        if sent:
            continue
        j = int(order[0])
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


def capacity_multi(est, org, P, part, max_fill, rounding='nearest') -> np.ndarray:
    """출발 지점 여럿의 배정 상한: 예약 = min(빈, R(Σ_i 비수락_i × p_ij)), 상한 = R((빈 − 예약) × φ), 참여만."""
    est = np.asarray(est, dtype=int)
    r_x = (np.asarray(org)[:, None] * P).sum(0)
    R = _half_up if rounding == 'nearest' else np.ceil
    reserve = np.minimum(est, R(r_x).astype(int))
    capf = (est - reserve) * max_fill
    return np.maximum(np.where(part, (_half_up(capf) if rounding == 'nearest' else np.floor(capf)).astype(int), 0), 0)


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
    if lf is predict_loss_stochastic and n_o > 1:
        loss_none = predict_loss_stochastic(D, pmix, est, parts=list(zip(demand, P))) if D else 0.0
    else:
        loss_none = lf(D, pmix, est) if D else 0.0
    org = demand - comply
    if D <= 0 or loss_none < p.thr * D:
        return MultiPlan(False, loss_none, loss_none, np.zeros((n_o, len(est)), int), comply.copy(), cost, demand, comply)
    avail = capacity_multi(est, org, P, part, p.max_fill, rounding)
    plan, unmet = fair_min_cost_assign(comply, avail, cost, d)
    rest = (org + unmet)
    xr = (rest[:, None] * P).sum(0)
    Dr = float(rest.sum())
    loss_with = _loss_after(lf, plan, unmet, org, P, est) if Dr > 0 else 0.0
    return MultiPlan(True, loss_none, loss_with, plan, unmet, cost, demand, comply)


# ---------- 효과를 따지는 배정(선택, 허브 alloc_mode='effective') ----------
def _loss_after(lf, plan: np.ndarray, unmet: np.ndarray, org: np.ndarray, P: np.ndarray, est: np.ndarray) -> float:
    """배정 뒤 예측 이탈. 안내를 안 따른 팀(org)과 못 채운 팀(unmet)이 출발 지점별 확률(P)로 남은 자리를 고른다.
    출발 지점 1곳이면 plan_wave의 loss_with와 같은 값."""
    rest = org + unmet
    Dr = float(rest.sum())
    if Dr <= 0:
        return 0.0
    x = rest @ P
    if lf is predict_loss_stochastic and P.shape[0] > 1:
        return lf(Dr, x / Dr, est - plan.sum(0), parts=list(zip(rest, P)))
    return lf(Dr, x / Dr, est - plan.sum(0))


def _prd_loss_batch(X: np.ndarray, cap: np.ndarray) -> np.ndarray:
    """PRD 이탈식을 후보 여러 개에 한 번에(행 = 후보). X: 가게별 수요(k×n), cap: 가게별 자리(k×n).
    predict_loss(D, x/D, cap)와 같은 값: 1차 min(x, c), 넘친 수요가 '전체 수요 비율'로 한 번 더."""
    s1 = np.minimum(X, cap)
    over = (X - s1).sum(1)
    tot = X.sum(1)
    pm = np.divide(X, tot[:, None], out=np.zeros_like(X), where=tot[:, None] > 0)
    s2 = np.minimum(over[:, None] * pm, cap - s1)
    return over - s2.sum(1)


def _rank_dense(plan, unmet, org, P, est, cells, sign):
    """_rank의 단순한(느린) 판. 테스트에서 _rank와 같은지 확인하는 기준."""
    rest = (org + unmet).astype(float)
    x0 = rest @ P
    cap0 = (est - plan.sum(0)).astype(float)
    ii = np.array([c[0] for c in cells]); jj = np.array([c[1] for c in cells])
    X = np.repeat(x0[None, :], len(cells), 0) - sign * P[ii]
    cap = np.repeat(cap0[None, :], len(cells), 0)
    cap[np.arange(len(cells)), jj] -= sign
    return _prd_loss_batch(X, cap)


def _rank(plan, unmet, org, P, est, cells, sign):
    """한 칸 바꿀 때의 PRD 이탈(후보별), 정확히 _rank_dense와 같은 값을 빠르게.
    sign=−1: 출발 지점 i의 배정 한 팀을 빼서 자연 선택으로(수요 += P_i, 가게 j 자리 +1),
    sign=+1: 더하기(수요 −= P_i, 가게 j 자리 −1).
    출발 지점별로 수요 벡터 X_i는 하나뿐이고 후보마다 다른 건 가게 j 한 칸이다. 2차 시도 합
    S(o) = Σ_k min(o·pm_k, r_k)는 o에 대해 조각 선형이라, 꺾이는 점 r_k/pm_k를 정렬해 두면
    후보마다 이분 탐색 한 번(O(log n))으로 구하고 가게 j 항만 고친다."""
    rest = (org + unmet).astype(float)
    x0 = rest @ P
    cap0 = (est - plan.sum(0)).astype(float)
    ii = np.array([c[0] for c in cells], dtype=int); jj = np.array([c[1] for c in cells], dtype=int)
    out = np.empty(len(cells))
    for i in np.unique(ii):
        sel = np.flatnonzero(ii == i)
        j = jj[sel]
        X = x0 - sign * P[i]
        tot = X.sum()
        if tot <= 0:
            out[sel] = 0.0
            continue
        pm = X / tot
        s1 = np.minimum(X, cap0)
        r = cap0 - s1
        over0 = float((X - s1).sum())
        # S(o) = Σ min(o·pm_k, r_k): t_k = r_k / pm_k 이하면 r_k, 넘으면 o·pm_k
        with np.errstate(divide='ignore', invalid='ignore'):
            t = np.where(pm > 0, r / pm, np.inf)
        order = np.argsort(t, kind='stable')
        ts, rs, ps = t[order], r[order], pm[order]
        r_cum = np.concatenate([[0.0], np.cumsum(rs)])                  # t ≤ o 인 것들의 r 합
        p_suf = np.concatenate([np.cumsum(ps[::-1])[::-1], [0.0]])      # t > o 인 것들의 pm 합
        capj = cap0[j] - sign
        s1j = np.minimum(X[j], capj)
        rj = capj - s1j
        over = over0 + (s1[j] - s1j)
        idx = np.searchsorted(ts, over, side='right')
        S = r_cum[idx] + over * p_suf[idx]
        S = S - np.minimum(over * pm[j], r[j]) + np.minimum(over * pm[j], rj)
        out[sel] = over - S
    return out


def _improve_from(plan, unmet, org, P, est, avail, cost, GT, tau, lf, max_iter, budget, deadline=None):
    """지역 탐색. 후보는 PRD 식(행렬 한 번)으로 고르고, 받아들일지는 lf로 전체 순이익을 계산해 정한다.
    lf 호출 수를 budget으로 제한한다(난수 반영 식은 무겁다)."""
    plan = plan.copy(); unmet = unmet.copy()
    calls = [0]

    def net(pl, um):
        calls[0] += 1
        return -_loss_after(lf, pl, um, org, P, est) * GT - tau * float((pl * cost).sum())

    cur = net(plan, unmet)
    moved = 0
    late = (lambda: deadline is not None and time.perf_counter() > deadline)
    for _ in range(max_iter):
        if calls[0] >= budget or late():
            break
        changed = False
        base = _loss_after(predict_loss, plan, unmet, org, P, est)
        # 1) 빼기
        rem = list(zip(*np.nonzero(plan)))
        rv = []
        if rem:
            lv = _rank(plan, unmet, org, P, est, rem, -1)
            keep = (lv - base) * GT - tau * np.array([cost[i, j] for i, j in rem])
            order = np.argsort(keep)
            rv = [(keep[t], rem[t][0], rem[t][1]) for t in order]
            cand = [x for x in rv if x[0] < 0]
            k = len(cand)
            while k >= 1 and calls[0] < budget and not late():
                pl = plan.copy(); um = unmet.copy()
                for _, i, j in cand[:k]:
                    pl[i, j] -= 1; um[i] += 1
                v = net(pl, um)
                if v > cur + 1e-9:
                    plan, unmet, cur = pl, um, v
                    changed = True
                    break
                k //= 2
        # 2) 더하기
        av = []
        room = avail - plan.sum(0)
        if unmet.sum() > 0 and (room > 0).any() and calls[0] < budget and not late():
            base = _loss_after(predict_loss, plan, unmet, org, P, est)
            js = np.flatnonzero(room > 0)
            add = []
            for i in np.flatnonzero(unmet > 0):
                ci = cost[i, js]
                top = js if len(js) <= 400 else js[np.argpartition(ci, 399)[:400]]   # 싼 400곳만(전부 정렬하지 않음)
                add += [(i, j) for j in top[np.argsort(cost[i, top], kind='stable')]]
            lv = _rank(plan, unmet, org, P, est, add, +1)
            gain = (base - lv) * GT - tau * np.array([cost[i, j] for i, j in add])
            order = np.argsort(-gain)
            av = [(gain[t], add[t][0], add[t][1]) for t in order]
            cand = [x for x in av if x[0] > 0]
            k = len(cand)
            while k >= 1 and calls[0] < budget and not late():
                pl = plan.copy(); um = unmet.copy()
                for _, i, j in cand[:k]:
                    if um[i] <= 0 or pl[:, j].sum() >= avail[j]:
                        continue
                    pl[i, j] += 1; um[i] -= 1
                if (pl != plan).any():
                    v = net(pl, um)
                    if v > cur + 1e-9:
                        plan, unmet, cur = pl, um, v
                        changed = True
                        break
                k //= 2
        # 3) 옮기기: 빼기 하위 8 × 더하기 상위 8, PRD 식으로 먼저 거르고 lf로 확인
        if not changed and rv and av and calls[0] < budget and not late():
            best = None
            for _, i, j in rv[:8]:
                for _, i2, j2 in av[:8]:
                    if (i, j) == (i2, j2) or calls[0] >= budget or late():
                        continue
                    pl = plan.copy(); um = unmet.copy()
                    pl[i, j] -= 1; um[i] += 1
                    if um[i2] <= 0 or pl[:, j2].sum() >= avail[j2]:
                        continue
                    pl[i2, j2] += 1; um[i2] -= 1
                    v = net(pl, um)
                    if v > cur + 1e-9 and (best is None or v > best[0]):
                        best = (v, pl, um)
            if best:
                cur, plan, unmet = best
                moved += 1; changed = True
        if not changed:
            break
    return plan, unmet, cur, moved, calls[0]


def improve_plan(plan: np.ndarray, unmet: np.ndarray, org: np.ndarray, P: np.ndarray, est: np.ndarray,
                 avail: np.ndarray, cost: np.ndarray, value_per_team: float, min_return: float = 1.1,
                 lf=None, max_iter: int = 40, time_budget: float | None = None):
    """PRD 배정(싼 가게부터 상한까지)을 출발점으로, 보상 1원이 매출 min_return원 이상을 되찾지 못하는 배정은 빼고,
    남은 상한 안에서 그 기준을 넘는 배정은 더하고, 따로는 안 되지만 같이는 되는 '옮기기'도 본다.

    목적: 순이익 = −(배정 뒤 이탈 팀 × 1팀 매출) − min_return × 보상비 를 최대로
      (안내 없음 이탈은 상수라 '되찾은 팀 × 1팀 매출 − τ × 보상비' 최대와 같다).
      value_per_team = 팀(결제 1건)당 매출 34,671원, min_return 1.1 = 보상 1원 + 수수료 10%(고객이 실제 내는 돈).
    후보는 PRD 식(빠름)으로, 문제가 작으면 선택한 식(lf)으로 한계 효과를 재서 고르고, 실제로 바꿀지는 늘 lf로
    전체 순이익이 늘 때만 받아들인다. PRD 배정과 빈 배정 두 출발점에서 각각 돌려 나은 쪽을 쓴다.
    그래서 결과는 PRD 배정보다 순이익이 나빠지지 않는다. 지역 탐색이라 전역 최적은 보장하지 않는다
    (작은 문제는 전수 탐색과 비교해 테스트). 반환: (plan, unmet, info)"""
    lf = lf or predict_loss
    deadline = time.perf_counter() + time_budget if time_budget else None
    late = (lambda: deadline is not None and time.perf_counter() > deadline)
    GT_, tau_ = float(value_per_team), float(min_return)
    live = np.flatnonzero(np.asarray(avail) > 0)
    limit = 5000 if lf is predict_loss else 40              # 전수 탐색 한도: 파이에서도 0.3초 안(PRD 식 0.005ms, 난수 반영 약 3ms)
    combos = 1
    for a_ in np.asarray(avail)[live]:
        combos *= int(a_) + 1
        if combos > limit:
            break
    if plan.shape[0] == 1 and combos <= limit:
        # 작은 문제(시연 규모): 가능한 배정을 전부 대 본다 → 전역 최적
        import itertools
        C = int(plan.sum() + unmet.sum())
        start = -_loss_after(lf, plan, unmet, org, P, est) * GT_ - tau_ * float((plan * cost).sum())
        best_v, best_pl = start, plan.copy()
        timed_out = False
        for combo in itertools.product(*[range(int(avail[j]) + 1) for j in live]):
            if late():
                timed_out = True
                break
            tot = sum(combo)
            if tot > C:
                continue
            pl = np.zeros_like(plan); pl[0, live] = combo
            v = -_loss_after(lf, pl, np.array([C - tot]), org, P, est) * GT_ - tau_ * float((pl * cost).sum())
            if v > best_v + 1e-9:
                best_v, best_pl = v, pl
        um = np.array([C - int(best_pl.sum())])
        return best_pl, um, {'net_start': start, 'net_end': best_v, 'removed': int((plan - best_pl).clip(0).sum()),
                             'added': int((best_pl - plan).clip(0).sum()), 'moved': 0,
                             'start_point': 'exhaustive', 'timed_out': timed_out}
    GT, tau = GT_, tau_
    start = -_loss_after(lf, plan, unmet, org, P, est) * GT - tau * float((plan * cost).sum())
    zero = np.zeros_like(plan)
    if lf is predict_loss:
        a = _improve_from(plan, unmet, org, P, est, avail, cost, GT, tau, lf, max_iter, 400, deadline)
        b = _improve_from(zero, unmet + plan.sum(1), org, P, est, avail, cost, GT, tau, lf, max_iter, 400, deadline)
        best = a if a[2] >= b[2] - 1e-9 else b
        if best[2] < start - 1e-9:                            # 시간이 모자라 빈 출발점이 덜 자랐으면 PRD 배정 그대로
            best = (plan, unmet, start, 0, 0)
        sp = 'prd' if best is a else ('empty' if best is b else 'prd-kept')
    else:
        # 무거운 식(난수 반영): 빠른 PRD 식으로 두 출발점을 탐색해 후보를 만들고, lf로 비교한 뒤 lf로 짧게 다듬는다
        a = _improve_from(plan, unmet, org, P, est, avail, cost, GT, tau, predict_loss, max_iter, 400, deadline)
        b = _improve_from(zero, unmet + plan.sum(1), org, P, est, avail, cost, GT, tau, predict_loss, max_iter, 400, deadline)
        cands = [('prd-search', a[0], a[1]), ('empty-search', b[0], b[1])]
        scored = [(start, 'prd', plan, unmet)]
        for name, pl, um in cands:
            if late():                                     # 마감: 남은 후보는 무거운 식으로 다시 재지 않는다
                break
            if (pl == plan).all():
                continue
            scored.append((-_loss_after(lf, pl, um, org, P, est) * GT - tau * float((pl * cost).sum()), name, pl, um))
        v0, sp, pl0, um0 = max(scored, key=lambda t: t[0])
        # 무거운 식으로 다듬기는 짧게(반복 2번, 식 호출 4번): 실측에서 순이익 차이 0~0.5%, 시간 25~40% 줄어듦
        c = _improve_from(pl0, um0, org, P, est, avail, cost, GT, tau, lf, 2, 4, deadline) if not late() else None
        best = c if c is not None and c[2] >= v0 - 1e-9 else (pl0, um0, v0, 0, 0)
    plan2, unmet2, cur, moved = best[0], best[1], best[2], best[3]
    return plan2, unmet2, {'net_start': start, 'net_end': cur, 'removed': int((plan - plan2).clip(0).sum()),
                           'added': int((plan2 - plan).clip(0).sum()), 'moved': moved, 'start_point': sp,
                           'timed_out': late()}
