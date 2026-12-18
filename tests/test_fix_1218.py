"""12/18 수정 세 가지의 회귀 테스트(PRD_CHANGES 16·17, 시계 이중 보정)."""
import os
from collections import Counter

import numpy as np
import pytest

from afterlight.hub import Hub, HubError
from conftest import ADMIN, T0, Clock  # noqa: F401
from afterlight.config import Settings
from conftest import ROOT


def _hub(tmp_path, name, clock):
    cfg = Settings(db_path=str(tmp_path / f'{name}.db'), admin_token=ADMIN, data_dir=os.path.join(ROOT, 'data'),
                   params_path=str(tmp_path / name / 'params.json'))
    os.makedirs(tmp_path / name, exist_ok=True)
    return Hub(cfg, clock=clock)


def _near(hub, n=3, dist=900):
    a = hub.areas['ddp']
    return [a.ids[i] for i in np.argsort(np.abs(a.dist['ddp'] - dist))[:n]]


def test_new_wave_counts_guests_on_the_way(tmp_path, clock):
    """회차 2의 배정은, 회차 1에서 코드를 받고 오는 중인 손님이 이미 앉아 있는 경우와 같아야 한다(정의).
    고치기 전에는 오는 중 손님 자리를 다시 배정해 테이블 4개 가게에 4팀까지 보냈다."""
    a_hub = _hub(tmp_path, 'a', clock)
    ids = _near(a_hub)
    for sid in ids:
        a_hub.register_store(sid, total=4, open_from='00:00', open_to='23:59', used=0)
    a_hub.start_wave('ddp', 'ddp', 20000)
    for k in range(20):                                    # 배정이 남는 동안 손님이 1순위를 고른다
        o = a_hub.offers(f's{k}', 'ddp')
        if not o['stores']:
            break
        a_hub.choose(f's{k}', o['offer_id'], o['stores'][0]['store_id'])
    on_way = Counter(r['chosen_store'] for r in a_hub.con.execute("SELECT chosen_store FROM offers WHERE status='chosen'"))
    assert sum(on_way.values()) > 0
    w_a = a_hub.start_wave('ddp', 'ddp', 20000)

    b_hub = _hub(tmp_path, 'b', clock)                     # 같은 손님이 이미 앉아 있는 경우
    for sid in ids:
        b_hub.register_store(sid, total=4, open_from='00:00', open_to='23:59', used=on_way.get(sid, 0))
    w_b = b_hub.start_wave('ddp', 'ddp', 20000)

    plan = lambda w: {x['store_id']: x['planned'] for x in w['alloc']}
    assert plan(w_a) == plan(w_b)
    assert w_a['loss_none'] == pytest.approx(w_b['loss_none'])
    for sid in ids:                                        # 오는 중 + 새 배정이 테이블 수를 넘지 않는다
        assert on_way.get(sid, 0) + plan(w_a).get(sid, 0) <= 4


def test_closed_registered_store_has_no_free_tables(hub):
    """등록한 영업시간 밖이면 빈 테이블 0(T0 = 18:33 KST, 영업 10:00~12:00). 고치기 전에는 등록 값 그대로 10."""
    a = hub.areas['ddp']
    shut, open_ = _near(hub, n=2)
    hub.register_store(shut, total=10, open_from='10:00', open_to='12:00')
    hub.register_store(open_, total=10, open_from='00:00', open_to='23:59')
    size, free, part, _ = hub.capacity(a)
    i, j = a.index[shut], a.index[open_]
    assert (free[i], bool(part[i])) == (0, False)
    assert (free[j], bool(part[j])) == (10, True)          # 열린 가게는 PRD 그대로(방금 입력: 전체 − 사용 중)
    assert size[i] == 10                                   # 가게 크기(자연 선택)는 바꾸지 않는다


def test_clock_offset_dropped_once_ntp_syncs(hub, clock, monkeypatch):
    """보정한 뒤 NTP가 맞으면 보정을 버린다(시작 때만 하던 이중 보정 방지를 늘). 고치기 전에는 3시간이 더 더해졌다."""
    monkeypatch.setattr(hub, '_ntp_synced', lambda: False)
    hub.set_clock(clock.t + 3 * 3600)
    assert hub.now() == pytest.approx(clock.t + 3 * 3600)
    assert os.path.exists(hub._offset_path())
    clock.t += 3 * 3600                                    # NTP가 시스템 시계를 실제 시각으로 맞춤
    monkeypatch.setattr(hub, '_ntp_synced', lambda: True)
    assert hub.now() == pytest.approx(clock.t)
    assert hub.clock_offset == 0 and not os.path.exists(hub._offset_path())
    with pytest.raises(HubError) as e:                     # NTP가 맞은 뒤에는 손 보정을 받지 않는다
        hub.set_clock(clock.t + 600)
    assert e.value.code == 'clock_synced'


def test_sales_per_team_does_not_scale_with_group(hub):
    """팀당 매출은 원자료(결제 1건당 34,671원) 그대로다. 예전에는 g × 34,671/2라 g를 3으로 바꾸면 팀당 52,006.5원이 됐다."""
    from conftest import demo_stores
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    for g in (2.0, 3.0):
        hub.set_params({'group': g})
        w = hub.start_wave('ddp', 'ddp', 5000)
        k = hub.kpis('ddp')
        assert w['planned_cost'] > 0
        assert k['sales_per_won'] == pytest.approx((w['loss_none'] - w['loss_with']) * 34671 / w['planned_cost'])
