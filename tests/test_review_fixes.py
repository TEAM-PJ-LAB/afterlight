"""독립 검토·위험 점검에서 찾은 문제의 회귀 테스트."""
import json
import os
import sys

import pytest

from afterlight.hub import _r

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
from demo_seed import spread_pick  # noqa: E402


def s2(hub):
    for s in spread_pick(hub.board_stores('ddp')['stores'], 900, 5, 30):
        hub.register_store(s['id'], total=10, open_from='00:00', open_to='23:59', used=7)


@pytest.mark.parametrize('lm', ['prd', 'stochastic'])
@pytest.mark.parametrize('people', [500, 1000, 2500])
def test_effective_all_removed_turns_reward_off(hub, lm, people):
    """효과 기준이 배정을 다 빼면 보상 끈 회차로 저장하고 손님은 보상 0원 3곳을 받는다(빈 추천 금지)."""
    s2(hub)
    hub.set_params({'alloc_mode': 'effective', 'loss_model': lm})
    w = hub.start_wave('ddp', people=people)
    o = hub.offers(f'x{people}', 'ddp')
    if not w['alloc']:
        assert not w['reward_on'] and w['loss_with'] == w['loss_none']
        assert o['status'] == 'offered' and len(o['stores']) == 3 and all(c['reward'] == 0 for c in o['stores'])
        assert hub.kpis('ddp')['sales_per_won'] is None
    else:
        assert w['reward_on'] and o['status'] == 'offered'


def test_nohold_offer_expires(hub, clock):
    s2(hub)
    hub.start_wave('ddp', people=100)                       # 보상 끔
    o = hub.offers('n1', 'ddp')
    assert o['hold_until'] is None
    clock.t += hub.cfg.nohold_ttl_s - 1
    assert hub.expire() == 0
    clock.t += 2
    assert hub.expire() == 1
    assert hub.offers('n1', 'ddp')['offer_id'] != o['offer_id']


def test_round_half_up_float_noise():
    assert _r(50 * 0.29) == 15 and _r(0.1 + 0.2 + 0.2) == 1 and _r(2.4999) == 2


def test_effective_deterministic_across_time_caps(hub):
    """평소 규모(가상 참여 20%)에서는 탐색이 시간 상한 전에 끝나 기기 속도와 상관없이 같은 배정."""
    s2(hub)
    hub.set_params({'virtual_part': 0.2, 'alloc_mode': 'effective'})
    out = []
    for cap in (0.8, 100):
        hub.cfg.opt_time_s = cap
        w = hub.start_wave('ddp', origin='*', people=6000)
        out.append(sorted((x['store_id'], x['origin'], x['planned']) for x in w['alloc']))
        assert not w['extra']['improve']['timed_out']
    assert out[0] == out[1]


def test_check_data_does_not_touch_live_settings(tmp_path, monkeypatch):
    """시험 회차가 실제 설정 파일·백업 폴더를 바꾸지 않는다(예전에 data/params.json을 덮어썼다)."""
    from conftest import ROOT
    params = tmp_path / 'params.json'
    params.write_text(json.dumps({'alpha': 0.25}), encoding='utf-8')
    bk = tmp_path / 'bk'
    monkeypatch.setenv('AFTERLIGHT_DB_PATH', str(tmp_path / 'hub.db'))
    monkeypatch.setenv('AFTERLIGHT_PARAMS_PATH', str(params))
    monkeypatch.setenv('AFTERLIGHT_BACKUP_DIR', str(bk))
    monkeypatch.setenv('AFTERLIGHT_DATA_DIR', os.path.join(ROOT, 'data'))
    from afterlight.config import Settings
    from afterlight.hub import Hub
    h = Hub(Settings())
    s2(h)
    h.con.raw.close() if hasattr(h.con, 'raw') else None
    import check_data
    check_data.main(['--area', 'ddp', '--people', '5000'])
    assert json.loads(params.read_text(encoding='utf-8')) == {'alpha': 0.25}
    assert not bk.exists() or not os.listdir(bk)


def test_collector_schedule_under_daily_limit(monkeypatch):
    """행사장 장소는 5분마다, 나머지는 15분마다: 하루 호출 수가 1,000회 아래."""
    from afterlight import collector
    calls = []
    monkeypatch.setenv('SEOUL_API_KEY', 'x')
    monkeypatch.setattr(collector, 'collect_once', lambda cfg, con, only=None: calls.append(list(only)) or {})

    class Stop(Exception):
        pass
    n = {'t': 0}

    def fake_sleep(_):
        n['t'] += 1
        if n['t'] >= 288:                   # 하루(5분 × 288)
            raise Stop
    monkeypatch.setattr(collector.time, 'sleep', fake_sleep)
    monkeypatch.setattr(collector.dbm, 'connect', lambda p: None)
    with pytest.raises(Stop):
        collector.main([])
    total = sum(len(c) for c in calls)
    ev = collector.event_places()
    assert 'DDP(동대문디자인플라자)' in ev and '성수카페거리' in ev
    assert all(set(ev) & set(c) == set(ev) & set(collector.places(collector.Settings())) for c in calls)
    assert total < 1000, total


# ---------- 두 번째 독립 검토 ----------
def test_preset_resets_other_params(hub):
    """리허설 중 만진 값(수락률·혼잡 기준)이 남아 S2가 빈 추천이 되던 문제."""
    s2(hub)
    hub.set_params({'comply': 0.02, 'thr': 0.9, 'k': 50.0})
    hub.apply_preset('s2', 'ddp')
    v = hub.params()['values']
    assert v['comply'] == hub.defaults['comply'] and v['thr'] == hub.defaults['thr'] and v['k'] == hub.defaults['k']
    w = hub.start_wave('ddp', people=5000)
    assert w['reward_on'] and sum(x['planned'] for x in w['alloc']) == 10


def test_stochastic_near_integer_and_nonnegative():
    import numpy as np
    from afterlight import engine as E
    p = np.array([0.5, 0.5])
    assert E.predict_loss_stochastic(2.999999999, p, np.array([1, 1])) == pytest.approx(E.predict_loss_stochastic(3, p, np.array([1, 1])))
    assert E.predict_loss_stochastic(10, p, np.array([500, 500])) >= 0.0


def test_stochastic_multi_origin_exact_split():
    import numpy as np
    from afterlight import engine as E
    P = np.array([[1.0, 0.0], [0.0, 1.0]])
    v = E._loss_after(E.predict_loss_stochastic, np.zeros((2, 2), int), np.zeros(2, int), np.array([5, 5]), P, np.array([5, 5]))
    assert v == pytest.approx(0.0, abs=1e-9)


def test_sink_failure_does_not_roll_back_payment(hub):
    s2(hub)
    hub.start_wave('ddp', people=5000)
    o = hub.offers('pay', 'ddp')
    c = hub.choose('pay', o['offer_id'], o['stores'][0]['store_id'])

    def boom(*a):
        raise RuntimeError('화면 알림 실패')
    hub.sinks.append(boom)
    hub.confirm_visit(c['chosen_store'], c['code'])
    assert hub.con.execute('SELECT COUNT(*) FROM ledger').fetchone()[0] == 1
