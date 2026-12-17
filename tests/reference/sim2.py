"""sim.py 확장 실험 (v15). sim.py와 같은 가정·같은 난수열을 쓰고, 두 가지를 더한다.

1) 여유석 추정 오차 (sigma, bias)
   AFTERLIGHT는 가게별 여유석을 '추정'만 한다. 추정치 = 실제 여유석 × bias × exp(sigma·z_i),
   z_i ~ N(0,1)은 가게마다 고정(좌석 수 추정이 가게별로 틀리는 상황). 배분은 추정치로 하고,
   손님은 실제 자리만큼만 앉는다. 배정받은 가게가 실제로 만석이면 자연 선택으로 1번 더 시도한 뒤 이탈.
   보상은 결제(착석)한 손님에게만 지급. sigma=0, bias=1이면 sim.py의 C와 결과가 같다(테스트로 확인).

2) 전략 D: 혼잡 연동 (보상 자동 켜기·끄기)
   회차마다 '안내 없이 두면 생길 이탈 인원'을 추정 여유석으로 예측한다
   (자연 선택 기대 수요로 1차 시도 → 넘친 인원 재시도, A7과 같은 규칙).
   예측 이탈이 회차 수요의 thr(기본 1%) 이상이면 C와 똑같이 안내·보상하고, 아니면 그 회차는 안내·보상을 끈다.
"""
import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paths import DER
import pandas as pd, numpy as np, json
from pyproj import Transformer
op = pd.read_pickle(DER+'rest.pkl')
for c in ['시설총규모','좌표정보(X)','좌표정보(Y)']: op[c] = pd.to_numeric(op[c], errors='coerce')
op = op.dropna(subset=['좌표정보(X)','좌표정보(Y)','시설총규모'])
dx, dy = Transformer.from_crs('EPSG:4326','EPSG:5174',always_xy=True).transform(127.0094, 37.5667)  # DDP
op['d'] = np.hypot(op['좌표정보(X)']-dx, op['좌표정보(Y)']-dy) * 1.3
P = dict(R=1200, seat_per_m2=0.4, seat_min=6, seat_max=120, occ=0.6, D=1500, waves=6, dwell=2,
         lam=250, part=0.2, comply=0.5, k=5.0, d0=300, cap=5000, ticket=34671/2, disc=0.10, seeds=200, max_fill=0.7,
         sigma=0.0, bias=1.0, thr=0.01, strategies='ABCD')
for a in sys.argv[1:]:
    k_, v_ = a.split('='); P[k_] = type(P[k_])(float(v_)) if isinstance(P[k_], (int, float)) else v_
S = op[op.d <= P['R']].copy().reset_index(drop=True)
seats = np.clip(np.round(S['시설총규모'].values * P['seat_per_m2']), P['seat_min'], P['seat_max'])
spare0 = np.floor(seats * (1 - P['occ'])).astype(int)
d = S.d.values; n = len(S)
COST = np.minimum(P['k'] * np.maximum(0, d - P['d0']), P['cap'])
ORDER = np.argsort(COST + d * 1e-6)


def run(strategy, seed):
    rng = np.random.default_rng(seed)
    f = P['bias'] * np.exp(P['sigma'] * np.random.default_rng(seed + 10**6).standard_normal(n))  # 가게별 고정 추정 오차
    part = rng.random(n) < P['part']
    free = spare0.copy(); hold = []
    lost = seated = far = incent = disc = 0; used = np.zeros(n, bool)
    guided = guided_full = paid_people = 0; waves_paid = 0
    U = np.log(seats) - d / P['lam']
    pU = np.exp(U - U.max()); pU /= pU.sum()

    def organic(m, occ_w, mask=None, tries=2):
        nonlocal lost, seated, far
        if m <= 0: return
        u = U.copy()
        if mask is not None: u = np.where(mask, u, -np.inf)
        p = np.exp(u - u[np.isfinite(u)].max()); p /= p.sum()
        rem = m
        for _try in range(tries):
            cnt = rng.multinomial(rem, p)
            take = np.minimum(cnt, free)
            free[:] = free - take; occ_w[:] = occ_w + take
            used[take > 0] = True; seated += int(take.sum()); far += int(take[d > 500].sum())
            rem = int((cnt - take).sum())
            if rem == 0: break
        lost += rem

    def assign(need, avail, occ_w):
        """비용 순으로 추정 여유석(avail)에 배정. 실제 자리(free)만큼만 앉고 넘친 인원은 반환."""
        nonlocal seated, far, incent, guided, guided_full, paid_people
        overflow = 0
        for i in ORDER:
            if need == 0: break
            take = min(avail[i], need)
            if take <= 0: continue
            real = min(take, free[i])
            free[i] -= real; occ_w[i] += real
            if real > 0: used[i] = True
            seated += real; far += real * (d[i] > 500); incent += real * COST[i]
            guided += take; guided_full += take - real; overflow += take - real
            if COST[i] > 0: paid_people += real
            need -= take
        return need, overflow

    for w in range(P['waves']):
        if len(hold) >= P['dwell']: free += hold[-P['dwell']]
        occ_w = np.zeros(n, int)
        Dn = P['D']
        comp = rng.binomial(Dn, P['comply']) if strategy != 'A' else 0
        org = Dn - comp
        if strategy == 'A':
            organic(org, occ_w)
        elif strategy == 'B':
            organic(org, occ_w)
            before = seated
            organic(comp, occ_w, mask=part)
            disc += (seated - before) * P['ticket'] * P['disc']
        else:
            est = np.floor(free * f).astype(int)                                   # 추정 여유석
            reserve = np.minimum(est, np.ceil(org * pU).astype(int))
            avail = np.where(part, np.floor((est - reserve) * P['max_fill']).astype(int), 0)
            avail = np.maximum(avail, 0)
            if strategy == 'C':
                need, over = assign(comp, avail, occ_w)
                organic(org + need, occ_w)
                organic(over, occ_w, tries=1)                                     # 배정 가게 만석 → 1번 더 시도
            else:                                                                 # D: 혼잡 연동 (예측 이탈이 기준 이상인 회차만 안내·보상)
                x = Dn * pU                                                       # 안내 없을 때 기대 수요 (자연 선택)
                s1 = np.minimum(x, est); over1 = (x - s1).sum()                  # 1차 시도 초과
                s2 = np.minimum(over1 * pU, est - s1)                             # 재시도 (A7과 같은 규칙)
                loss_hat = over1 - s2.sum()                                       # 예측 이탈 인원
                if loss_hat >= P['thr'] * Dn:
                    waves_paid += 1
                    need, over = assign(comp, avail, occ_w)
                    organic(org + need, occ_w)
                    organic(over, occ_w, tries=1)
                else:
                    organic(Dn, occ_w)                                           # 한산한 회차: 안내·보상 끔
        hold.append(occ_w)
    total = P['D'] * P['waves']
    return dict(lost=lost, lost_rate=lost/total, seated=seated, shops=int(used.sum()), far_share=far/max(seated, 1),
                far=far, incentive=incent, discount=disc, guided=guided,
                guided_full_rate=(guided_full/guided) if guided else 0.0, paid_people=paid_people, waves_paid=waves_paid)


res = {s: pd.DataFrame([run(s, sd) for sd in range(P['seeds'])]) for s in P['strategies']}
summ = {s: res[s].mean().round(4).to_dict() for s in res}
sd_ = {s: res[s].std().round(4).to_dict() for s in res}
base = summ['A']
for s in summ:
    if s == 'A': continue
    rec = base['lost'] - summ[s]['lost']; cost = summ[s]['incentive'] + summ[s]['discount']
    summ[s]['recovered_vs_A'] = rec; summ[s]['added_sales_won'] = rec * P['ticket']
    summ[s]['cost_won'] = cost; summ[s]['sales_per_1won'] = (rec * P['ticket'] / cost) if cost > 0 else None
    summ[s]['far_added_vs_A'] = summ[s]['far'] - base['far']
out = dict(params=P, shops_in_radius=int(n), spare_seats=int(spare0.sum()), seats=int(seats.sum()), mean=summ, sd=sd_)
print(json.dumps(out, ensure_ascii=False, indent=1, default=float))
