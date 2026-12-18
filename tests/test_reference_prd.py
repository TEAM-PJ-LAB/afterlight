"""회차 계산 전체를 PRD 문장만 보고 다시 짠 '참조 구현'과 허브 결과를 비교한다.

엔진·허브 코드를 쓰지 않는다(numpy도 안 쓰고 파이썬 math·리스트로만). 허브에는 무작위로 가게를 등록하고
(전체·사용 중 테이블, 영업시간, 참여 여부, 입력이 15분 안/밖), 파라미터를 바꾸고, 회차를 연다. 참조 구현은
data/stores.json·areas.json·walk.json과 DB의 가게 행만 읽어 PRD '배분 엔진 명세' 1~11번과 '지표 정의'대로 계산한다.

PRD와 다르게 둔 것 하나: 거리. 지시(12/18)에 따라 도로망 도보 거리(data/walk.json)가 있으면 그것을, 없으면 직선 × 1.3.
후보 가게(반경)는 PRD대로 직선 × 1.3.
"""
import json
import math
import os
import random
from datetime import datetime, timedelta, timezone

import pytest

from conftest import ROOT

DATA = os.path.join(ROOT, 'data')
KST = timezone(timedelta(hours=9))


def _load():
    areas = json.load(open(os.path.join(DATA, 'areas.json'), encoding='utf-8'))
    stores = json.load(open(os.path.join(DATA, 'stores.json'), encoding='utf-8'))
    wp = os.path.join(DATA, 'walk.json')
    walk = json.load(open(wp, encoding='utf-8')) if os.path.exists(wp) else {}
    return areas, stores, walk


AREAS, STORES, WALK = _load()


def half_up(x):                                     # PRD '반올림'
    return math.floor(x + 0.5)


def hhmm_open(f, t, ts):
    """PRD: 영업시간 안. 자정 넘김 가능. 시작 = 끝이면 24시간."""
    if not f or not t:
        return False
    if f == t or (f, t) == ('00:00', '24:00'):
        return True
    now = datetime.fromtimestamp(ts, KST).strftime('%H:%M')
    return f <= now < t if f <= t else (now >= f or now < t)


def reference_wave(area_key, origin, people, prm, rows, now):
    """PRD 배분 엔진 명세 1~11 + 지표 정의. 반환: 가게별 배정, 이탈 두 값, 켬 여부, 못 채운 팀, 계획 보상비, 1원당 증분."""
    a = AREAS[area_key]
    o = next(x for x in a['origins'] if x['id'] == origin)
    cand = [s for s in STORES if s['gu'] in a['gu']
            and math.hypot(s['x'] - a['cx'], s['y'] - a['cy']) * 1.3 <= a['radius_m']]
    net = WALK.get(area_key, {}).get(origin, {})
    ids = [s['id'] for s in cand]
    dist = [net.get(s['id'], math.hypot(s['x'] - o['x'], s['y'] - o['y']) * 1.3) for s in cand]

    # 1. 수요
    D = half_up(people / prm['group'])
    C = half_up(D * prm['comply'])
    org = D - C
    # 2. 크기·빈 테이블  (추정: 면적×0.4석 → 6~120석, ÷4석 올림. 좌석 반올림은 sim2와 같은 '짝수 반올림'(np.round))
    size, free, part = [], [], []
    for s in cand:
        seats = min(max(round(s['area_m2'] * 0.4), 6), 120)          # 파이썬 round = np.round(짝수 반올림)
        est_tables = math.ceil(seats / 4)
        r = rows.get(s['id'])
        if r and r['total_tables']:
            sz = r['total_tables']
            if r['used_at'] is not None and now - r['used_at'] <= 900:
                fr = max(0, sz - (r['used_tables'] or 0))
            else:
                fr = math.floor(sz * (1 - 0.6))
            pt = bool(r['participating']) and hhmm_open(r['open_from'], r['open_to'], now)
            if not hhmm_open(r['open_from'], r['open_to'], now):
                fr = 0                                 # PRD_CHANGES 16: 등록한 영업시간 밖이면 빈 테이블 0
        else:
            sz, fr, pt = est_tables, math.floor(est_tables * (1 - 0.6) + 1e-9), False
        size.append(sz); free.append(fr); part.append(pt)
    # 3. 자연 선택 확률 p_j ∝ exp(ln 크기 − 거리/250)
    u = [math.log(sz) - d / 250.0 for sz, d in zip(size, dist)]
    m = max(u)
    e = [math.exp(x - m) for x in u]
    tot = sum(e)
    p = [x / tot for x in e]

    # 4. 이탈 예측(두 번 고르고 포기)
    def loss(Dm, cap):
        x = [Dm * pj for pj in p]
        s1 = [min(xj, cj) for xj, cj in zip(x, cap)]
        over = sum(xj - sj for xj, sj in zip(x, s1))
        s2 = [min(over * pj, cj - sj) for pj, cj, sj in zip(p, cap, s1)]
        return over - sum(s2)

    loss_none = loss(D, free)
    # 5. 혼잡 연동
    on = prm['reward_mode'] == 'always' or (D > 0 and loss_none >= prm['thr'] * D)
    if D <= 0:
        on = prm['reward_mode'] == 'always' and False
    plan = [0] * len(cand)
    unmet = C
    cost = [min(prm['k'] * max(0.0, d - prm['d0']), prm['cap']) for d in dist]      # 9. 보상 단가
    if on:
        # 6·7·8. 예약·상한(반올림)
        reserve = [min(fr, half_up(org * pj)) for fr, pj in zip(free, p)]
        avail = [max(0, half_up((fr - rv) * prm['max_fill'])) if pt else 0
                 for fr, rv, pt in zip(free, reserve, part)]
        # 10. 단가 낮은 순, 같으면 가까운 순
        need = C
        for j in sorted(range(len(cand)), key=lambda j: (cost[j], dist[j])):
            if need == 0:
                break
            take = min(avail[j], need)
            if take > 0:
                plan[j] = take
                need -= take
        unmet = need
        # 11. 배정 반영 이탈
        loss_with = loss(org + unmet, [fr - pl for fr, pl in zip(free, plan)])
    else:
        loss_with = loss_none
    planned_cost = sum(pl * c for pl, c in zip(plan, cost))
    # PRD 원문은 g × 34,671/2. 원자료가 결제 1건당이라 팀당 34,671원으로 쓴다(PRD_CHANGES 19, g = 2이면 같은 값)
    spw = ((loss_none - loss_with) * 34671 / planned_cost) if planned_cost else None
    return {'ids': ids, 'plan': plan, 'cost': cost, 'dist': dist, 'loss_none': loss_none, 'loss_with': loss_with,
            'on': on, 'unmet': unmet, 'planned_cost': planned_cost, 'spw': spw, 'D': D, 'C': C}


def _group_key(ref, j):
    return (round(ref['cost'][j], 6), round(ref['dist'][j], 6))


@pytest.mark.parametrize('seed', range(40))
def test_hub_wave_equals_prd_reference(hub, clock, seed):
    r = random.Random(seed)
    a = hub.areas['ddp']
    # 무작위 파라미터
    prm = {'group': r.choice([1.5, 2, 2.5, 3]), 'comply': r.choice([0.3, 0.5, 0.7]),
           'max_fill': r.choice([0.5, 0.7, 0.9]), 'k': r.choice([3.0, 5.0, 8.0]), 'd0': r.choice([200.0, 300.0, 500.0]),
           'cap': r.choice([3000.0, 5000.0]), 'thr': r.choice([0.0, 0.01, 0.05]),
           'reward_mode': r.choice(['auto', 'auto', 'always'])}
    hub.set_params(prm)
    # 무작위 가게 등록: 일부는 입력이 오래돼(15분 밖) 추정으로 돌아가고, 일부는 영업시간 밖·비참여
    pick = r.sample(range(len(a.ids)), r.randint(5, 60))
    stale = pick[: len(pick) // 3]
    hours = [('00:00', '23:59'), ('17:00', '02:00'), ('11:00', '15:00'), ('18:00', '18:00'), ('09:00', '24:00')]
    for i in stale:
        f, t = r.choice(hours)
        tot = r.randint(1, 30)
        hub.register_store(a.ids[i], total=tot, open_from=f, open_to=t, participating=r.random() < 0.8,
                           used=r.randint(0, tot))
    clock.t += 1000                                              # 위 가게들은 입력이 16분 전이 된다
    for i in pick[len(pick) // 3:]:
        f, t = r.choice(hours)
        tot = r.randint(1, 30)
        hub.register_store(a.ids[i], total=tot, open_from=f, open_to=t, participating=r.random() < 0.8,
                           used=r.randint(0, tot))
    origin = r.choice(list(a.origins))
    people = r.choice([0, 1, 5, 300, 1000, 3000, 6000, 12000])
    w = hub.start_wave('ddp', origin=origin, people=people)

    rows = {x['id']: dict(x) for x in hub.con.execute('SELECT * FROM stores WHERE area=?', ('ddp',))}
    ref = reference_wave('ddp', origin, people, prm, rows, hub.now())

    assert (w['teams'], w['comply']) == (ref['D'], ref['C'])
    assert w['reward_on'] == ref['on']
    assert w['loss_none'] == pytest.approx(ref['loss_none'], rel=1e-9, abs=1e-7)
    assert w['loss_with'] == pytest.approx(ref['loss_with'], rel=1e-9, abs=1e-7)
    assert w['unmet'] == ref['unmet']
    assert w['planned_cost'] == pytest.approx(ref['planned_cost'], rel=1e-9, abs=1e-6)
    # 가게별 배정: 단가·거리가 완전히 같은 가게끼리는(같은 건물 등) PRD가 순서를 정하지 않으므로 묶음 합으로 비교
    hub_plan = {x['store_id']: x['planned'] for x in w['alloc']}
    idx = {sid: j for j, sid in enumerate(ref['ids'])}
    got, want = {}, {}
    for sid, n in hub_plan.items():
        k_ = _group_key(ref, idx[sid]); got[k_] = got.get(k_, 0) + n
    for j, n in enumerate(ref['plan']):
        if n:
            k_ = _group_key(ref, j); want[k_] = want.get(k_, 0) + n
    assert got == want
    # 배정 줄의 보상·거리
    for x in w['alloc']:
        j = idx[x['store_id']]
        assert x['reward'] == pytest.approx(ref['cost'][j]) and x['dist'] == math.floor(ref['dist'][j] + 0.5)
    # 지표: 1원당 증분 매출
    k = hub.kpis('ddp')
    if ref['spw'] is None:
        assert k['sales_per_won'] is None
    else:
        assert k['sales_per_won'] == pytest.approx(ref['spw'], rel=1e-9)
