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


def predict_loss(demand: float, pU: np.ndarray, est: np.ndarray) -> float:
    """안내 없이 두면 생길 이탈. sim2.py 전략 D의 loss_hat과 같은 식."""
    x = demand * pU
    s1 = np.minimum(x, est)
    over1 = (x - s1).sum()
    s2 = np.minimum(over1 * pU, est - s1)
    return float(over1 - s2.sum())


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
              order: np.ndarray | None = None, rounding: str = 'sim2') -> WavePlan:
    """한 회차의 결정. est는 가게별 빈 자리(정수), part는 안내 가능 가게(참여·영업 중)."""
    est = np.asarray(est, dtype=int)
    cost = reward_cost(d, p) if cost is None else cost
    order = fill_order(cost, d) if order is None else order
    pU = natural_probs(size, d, p)
    loss_none = predict_loss(demand, pU, est)
    org = demand - comply
    if demand <= 0 or loss_none < p.thr * demand:
        return WavePlan(demand, comply, loss_none, False, np.zeros(len(est), int), comply, cost,
                        loss_with=loss_none, reserve=np.zeros(len(est), int))
    avail, reserve = capacity(est, org, pU, part, p.max_fill, rounding)
    plan, unmet = assign(comply, avail, order)
    loss_with = predict_loss(org + unmet, pU, est - plan)
    return WavePlan(demand, comply, loss_none, True, plan, unmet, cost, loss_with=loss_with, reserve=reserve)
