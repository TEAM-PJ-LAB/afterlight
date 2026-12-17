"""S2 심사위원 5명 시연 조건(12/18 다시 맞춤)이 실제 데이터·도보 거리에서 늘 되는지.

tools/demo_seed.py와 같은 방법(도보 거리 900m에 가까운 순, 서로 30m 이상 떨어진 다른 가게 5곳)으로 고르고
전체 10·사용 중 7로 등록, 퇴장 5,000명. 이탈 계산·배분 방식 네 가지 × 퇴장 ±15% × 사장님 입력 ±1.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
from demo_seed import spread_pick  # noqa: E402

MODES = [('prd', 'prd'), ('prd', 'effective'), ('stochastic', 'prd'), ('stochastic', 'effective')]


def seed_s2(hub, used=7):
    stores = hub.board_stores('ddp')['stores']
    pick = spread_pick(stores, 900, 5, 30)
    for s in pick:
        hub.register_store(s['id'], total=10, open_from='00:00', open_to='23:59', used=used)
    return [s['id'] for s in pick]


def test_s2_picks_distinct_places(hub):
    stores = {s['id']: s for s in hub.board_stores('ddp')['stores']}
    ids = seed_s2(hub)
    assert len(set(ids)) == 5
    import math
    for a in ids:
        for b in ids:
            if a < b:
                sa, sb = stores[a], stores[b]
                assert math.hypot((sa['lon'] - sb['lon']) * 88200, (sa['lat'] - sb['lat']) * 110540) >= 30
    assert all(abs(stores[i]['dist'] - 900) <= 60 for i in ids)


@pytest.mark.parametrize('lm,am', MODES)
def test_s2_full_flow(hub, lm, am):
    seed_s2(hub)
    hub.set_params({'loss_model': lm, 'alloc_mode': am})
    w = hub.start_wave('ddp', people=5000)
    assert w['reward_on'] and len({x['store_id'] for x in w['alloc'] if x['planned']}) == 5
    offs = [hub.offers(f'judge{k}', 'ddp') for k in range(5)]
    firsts = [o['stores'][0]['store_id'] for o in offs]
    assert len(set(firsts)) == 5, '심사위원 5명의 1순위가 겹쳤다'
    for k, o in enumerate(offs):
        c = hub.choose(f'judge{k}', o['offer_id'], o['stores'][0]['store_id'])
        assert c['reward'] > 0
        hub.confirm_visit(c['chosen_store'], c['code'])
    k = hub.kpis('ddp')
    assert k['visits'] == 5 and k['reward_paid'] > 0
    assert k['sales_per_won'] >= 2.0, k['sales_per_won']
    assert min(k['sales_per_won_range']) >= 2.0, '가장 비관적인 가정에서도 2원 이상이어야 한다'


@pytest.mark.parametrize('people', [4250, 5750])
@pytest.mark.parametrize('used', [6, 7, 8])
@pytest.mark.parametrize('lm,am', MODES)
def test_s2_robust(hub, people, used, lm, am):
    seed_s2(hub, used=used)
    hub.set_params({'loss_model': lm, 'alloc_mode': am})
    w = hub.start_wave('ddp', people=people)
    assert w['reward_on'] and len({x['store_id'] for x in w['alloc'] if x['planned']}) == 5
    assert w['loss_with'] < w['loss_none']
    assert hub.kpis('ddp')['sales_per_won'] >= 2.0
