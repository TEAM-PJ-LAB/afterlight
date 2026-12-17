"""sim2.py와 같은 시뮬레이션을 afterlight.engine 함수로 다시 돌린다 (검증 T1).

손님의 자연 선택·착석(확률 부분)은 sim2.py 그대로 두고, 전략 C·D의 결정
(빈 자리 추정, 예약 몫, 배정 상한, 예측 이탈, 정렬 배정)만 엔진 함수로 바꿨다.
같은 시드면 sim2.py와 같은 결과가 나와야 한다.

    python tools/sim_parity.py seeds=28 occ=0.8 D=3000
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from afterlight import engine as E  # noqa: E402

P0 = dict(R=1200, seat_per_m2=0.4, seat_min=6, seat_max=120, occ=0.6, D=1500, waves=6, dwell=2,
          lam=250, part=0.2, comply=0.5, k=5.0, d0=300, cap=5000, ticket=34671 / 2, disc=0.10, seeds=200,
          max_fill=0.7, sigma=0.0, bias=1.0, thr=0.01, strategies='ABCD')


def load(P):
    areas = json.load(open(os.path.join(ROOT, 'data', 'areas.json'), encoding='utf-8'))
    stores = json.load(open(os.path.join(ROOT, 'data', 'stores.json'), encoding='utf-8'))
    a = areas['ddp']
    o = a['origins'][0]
    st = [s for s in stores if s['gu'] in a['gu']]
    x = np.array([s['x'] for s in st]); y = np.array([s['y'] for s in st])
    area = np.array([s['area_m2'] for s in st])
    d_all = np.hypot(x - o['x'], y - o['y']) * 1.3
    keep = d_all <= P['R']
    return area[keep], d_all[keep]


def simulate(P, area, d):
    p = E.Params(lam=P['lam'], k=P['k'], d0=P['d0'], cap=P['cap'], max_fill=P['max_fill'], thr=P['thr'])
    seats = np.clip(np.round(area * P['seat_per_m2']), P['seat_min'], P['seat_max'])
    spare0 = np.floor(seats * (1 - P['occ'])).astype(int)
    n = len(d)
    COST = E.reward_cost(d, p)
    ORDER = E.fill_order(COST, d)

    def run(strategy, seed):
        rng = np.random.default_rng(seed)
        f = P['bias'] * np.exp(P['sigma'] * np.random.default_rng(seed + 10**6).standard_normal(n))
        part = rng.random(n) < P['part']
        free = spare0.copy(); hold = []
        st = dict(lost=0, seated=0, far=0, incent=0, disc=0, guided=0, guided_full=0, paid=0, waves_paid=0)
        used = np.zeros(n, bool)
        U = E.utility(seats, d, p)
        pU = E.natural_probs(seats, d, p)

        def organic(m, occ_w, mask=None, tries=2):
            if m <= 0:
                return
            u = U.copy()
            if mask is not None:
                u = np.where(mask, u, -np.inf)
            pp = np.exp(u - u[np.isfinite(u)].max()); pp /= pp.sum()
            rem = m
            for _ in range(tries):
                cnt = rng.multinomial(rem, pp)
                take = np.minimum(cnt, free)
                free[:] = free - take; occ_w[:] = occ_w + take
                used[take > 0] = True; st['seated'] += int(take.sum()); st['far'] += int(take[d > 500].sum())
                rem = int((cnt - take).sum())
                if rem == 0:
                    break
            st['lost'] += rem

        def seat_plan(plan, occ_w):
            """엔진이 낸 배정을 실제 자리만큼 앉힌다. sim2.py assign과 같은 순서로 더한다."""
            overflow = 0
            for i in ORDER:
                take = int(plan[i])
                if take <= 0:
                    continue
                real = min(take, free[i])
                free[i] -= real; occ_w[i] += real
                if real > 0:
                    used[i] = True
                st['seated'] += real; st['far'] += real * (d[i] > 500); st['incent'] += real * COST[i]
                st['guided'] += take; st['guided_full'] += take - real; overflow += take - real
                if COST[i] > 0:
                    st['paid'] += real
            return overflow

        for _w in range(P['waves']):
            if len(hold) >= P['dwell']:
                free += hold[-P['dwell']]
            occ_w = np.zeros(n, int)
            Dn = P['D']
            comp = rng.binomial(Dn, P['comply']) if strategy != 'A' else 0
            org = Dn - comp
            if strategy == 'A':
                organic(org, occ_w)
            elif strategy == 'B':
                organic(org, occ_w)
                before = st['seated']
                organic(comp, occ_w, mask=part)
                st['disc'] += (st['seated'] - before) * P['ticket'] * P['disc']
            else:
                est = np.floor(free * f).astype(int)
                avail, _ = E.capacity(est, org, pU, part, p.max_fill)
                on = strategy == 'C' or E.predict_loss(Dn, pU, est) >= p.thr * Dn
                if on:
                    st['waves_paid'] += strategy == 'D'
                    plan, need = E.assign(comp, avail, ORDER)
                    over = seat_plan(plan, occ_w)
                    organic(org + need, occ_w)
                    organic(over, occ_w, tries=1)
                else:
                    organic(Dn, occ_w)
            hold.append(occ_w)
        total = P['D'] * P['waves']
        g = st['guided']
        return dict(lost=st['lost'], lost_rate=st['lost'] / total, seated=st['seated'], shops=int(used.sum()),
                    far_share=st['far'] / max(st['seated'], 1), far=st['far'], incentive=st['incent'],
                    discount=st['disc'], guided=g, guided_full_rate=(st['guided_full'] / g) if g else 0.0,
                    paid_people=st['paid'], waves_paid=st['waves_paid'])

    res = {s: pd.DataFrame([run(s, sd) for sd in range(P['seeds'])]) for s in P['strategies']}
    return {s: res[s].mean().round(4).to_dict() for s in res}


def main(argv):
    P = dict(P0)
    for a in argv:
        k, v = a.split('=')
        P[k] = type(P[k])(float(v)) if isinstance(P[k], (int, float)) else v
    area, d = load(P)
    print(json.dumps(dict(shops_in_radius=len(d), mean=simulate(P, area, d)), ensure_ascii=False, default=float))


if __name__ == '__main__':
    main(sys.argv[1:])
