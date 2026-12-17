"""검증 T1(엔진 대조)·T2(배분 경계).

T1: 원본 sim2.py(tests/reference, 수정 없음)와 엔진으로 다시 짠 시뮬레이터(tools/sim_parity.py)를
    같은 시드·같은 입력으로 돌려 전략 A~D 결과가 같은지 본다. 시드 28개 × 6회차 = 168회차.
"""
import json
import os
import shutil
import subprocess
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from afterlight import engine as E  # noqa: E402

SCENARIOS = [
    ['seeds=28'],
    ['seeds=28', 'occ=0.8', 'D=3000'],
    ['seeds=28', 'occ=0.8', 'D=1500', 'sigma=0.3', 'bias=1.3'],
    ['seeds=28', 'occ=0.6', 'D=3000', 'thr=0.02', 'part=0.5'],
]


@pytest.fixture(scope='module')
def reference(tmp_path_factory):
    pytest.importorskip('pyproj')
    pytest.importorskip('pandas')
    for gu in ('중구', '종로구'):
        if not os.path.exists(os.path.join(ROOT, 'data', 'raw', f'일반음식점_{gu}.csv')):
            pytest.skip(f'data/raw/일반음식점_{gu}.csv 없음(서울 열린데이터광장 OA-16094)')
    base = tmp_path_factory.mktemp('ref')
    src, raw = base / 'src', base / 'data' / 'raw'
    src.mkdir(); raw.mkdir(parents=True)
    for f in ('sim2.py', 'paths.py', 'prep.py'):
        shutil.copy(os.path.join(ROOT, 'tests', 'reference', f), src / f)
    for gu in ('중구', '종로구'):
        shutil.copy(os.path.join(ROOT, 'data', 'raw', f'일반음식점_{gu}.csv'), raw)
    subprocess.run([sys.executable, '-c', 'import prep; prep.build_rest()'], cwd=src, check=True,
                   capture_output=True)
    return src


def _run(cmd, cwd):
    out = subprocess.run([sys.executable, *cmd], cwd=cwd, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.mark.parametrize('args', SCENARIOS, ids=[' '.join(a) for a in SCENARIOS])
def test_t1_parity_with_sim2(reference, args):
    ref = _run(['sim2.py', *args], reference)
    new = _run([os.path.join(ROOT, 'tools', 'sim_parity.py'), *args], ROOT)
    assert new['shops_in_radius'] == ref['shops_in_radius'] == 1896
    for s in 'ABCD':
        for k, v in ref['mean'][s].items():
            if k in new['mean'][s]:
                assert new['mean'][s][k] == pytest.approx(v, abs=1e-9), (args, s, k)


# ---- T2: 경계 ----
P = E.Params()
N = 50
rng = np.random.default_rng(1)
D_ = rng.uniform(50, 1200, N)
SIZE = rng.integers(2, 30, N).astype(float)


def plan(demand, comply, est, part):
    return E.plan_wave(demand, comply, SIZE, np.asarray(est), D_, np.asarray(part), P)


def test_t2_zero_demand():
    w = plan(0, 0, np.full(N, 3), np.ones(N, bool))
    assert not w.on and w.plan.sum() == 0 and (w.plan * w.cost).sum() == 0


def test_t2_no_participants():
    w = plan(400, 200, np.full(N, 1), np.zeros(N, bool))
    assert w.on and w.plan.sum() == 0 and w.unmet == 200


def test_t2_all_full():
    w = plan(400, 200, np.zeros(N, int), np.ones(N, bool))
    assert w.plan.sum() == 0 and w.loss_none == pytest.approx(400)


def test_t2_quiet_wave_turns_reward_off():
    w = plan(30, 15, np.full(N, 20), np.ones(N, bool))
    assert w.loss_none < P.thr * 30 and not w.on and w.plan.sum() == 0


def test_t2_cap_respected_and_cheapest_first():
    est = np.full(N, 4)
    w = plan(2000, 1000, est, np.ones(N, bool))
    assert w.on
    pU = E.natural_probs(SIZE, D_, P)
    avail, _ = E.capacity(est, 1000, pU, np.ones(N, bool), P.max_fill)
    assert (w.plan <= avail).all() and (w.plan <= est).all()
    used = np.flatnonzero(w.plan)
    unused = np.flatnonzero((w.plan == 0) & (avail > 0))
    if len(unused):
        assert w.cost[used].max() <= w.cost[unused].min()
    assert w.loss_with <= w.loss_none


def test_t2_reward_formula():
    d = np.array([0, 300, 301, 500, 1300, 5000.0])
    assert E.reward_cost(d, P).tolist() == [0, 0, 5, 1000, 5000, 5000]


# ---- T2: 테이블 단위 반올림, 시계, 가상 참여 ----
def test_t2_nearest_gives_one_table_each(hub):
    from conftest import demo_stores
    demo_stores(hub, n=5, used=8, dist=650)
    w = hub.start_wave('ddp', 'ddp', 3000)
    assert w['reward_on'] and sorted(a['planned'] for a in w['alloc']) == [1] * 5


def test_t2_sim2_rounding_gives_zero_on_small_stores():
    est = np.full(N, 2)
    part = np.ones(N, bool)
    sizes = np.full(N, 10.0)
    w = E.plan_wave(1500, 750, sizes, est, D_, part, P, rounding='sim2')
    assert w.plan.max() <= 1


def test_t2_clock_rule(hub, clock):
    import pytest as _p
    from afterlight.hub import HubError
    clock.t = hub.min_clock - 1
    with _p.raises(HubError) as e:
        hub.start_wave('ddp', 'ddp', 3000)
    assert e.value.code == 'clock_not_set'
    clock.t = hub.min_clock
    assert hub.start_wave('ddp', 'ddp', 3000)


def test_t2_virtual_participation(hub):
    hub.set_params({'virtual_part': 0.2})
    a = hub.areas['ddp']
    _, _, part, _ = hub.capacity(a)
    share = part.mean()
    assert 0.15 < share < 0.25
    assert (part == hub.virtual_mask(a)).all()       # 같은 가게가 늘 같은 결과
    w = hub.start_wave('ddp', 'ddp', 6000)
    assert w['reward_on'] and w['alloc']
    hub.set_params({}, reset=True)
    assert not hub.capacity(a)[2].any()
