"""현장에서 생길 수 있는 변수 10가지와 그 처리. 라운드마다 한 묶음.

R1 반올림        R2 숫자 입력 형식     R3 영업시간 형식     R4 회차 중 가게 만석·마감
R5 단말 번호 초기화  R6 운영자 입력 실수   R7 회차 뒤 파라미터 변경  R8 인구 데이터 이상
R9 회차 교체 때 지난 추천  R10 밤샘 운영(백업·접속 기록)
"""
import os

import pytest

from afterlight import collector
from afterlight import db as dbm
from afterlight.api import _int
from afterlight.hub import HubError, _hhmm, _open_now, _r
from conftest import ADMIN, T0, demo_stores

H = {'X-Admin-Token': ADMIN}


# ---------- R1 반올림: PRD '반올림'은 0.5를 올린다 ----------
@pytest.mark.parametrize('x,want', [(0.5, 1), (1.5, 2), (2.5, 3), (2.4999, 2), (0, 0), (1500.5, 1501)])
def test_r1_half_up(x, want):
    assert _r(x) == want


def test_r1_wave_teams_round_half_up(hub):
    demo_stores(hub)
    w = hub.start_wave('ddp', people=5)              # 5 ÷ 2 = 2.5팀 → 3팀(파이썬 round면 2)
    assert w['teams'] == 3 and w['comply'] == 2      # 3 × 0.5 = 1.5 → 2


# ---------- R2 숫자 입력 형식 ----------
@pytest.mark.parametrize('v,want', [('3,000', 3000), ('3000명', 3000), (' 3000 ', 3000), (3000.0, 3000),
                                    ('3000.0', 3000), ('10개', 10), (7, 7), ('', None), (None, None), ('2 팀', 2)])
def test_r2_numbers_people_type(v, want):
    assert _int(v) == want


@pytest.mark.parametrize('v', ['abc', 2.5, '2.5', True, 'nan', 'inf', [1]])
def test_r2_bad_numbers_rejected(v):
    with pytest.raises(HubError) as e:
        _int(v)
    assert e.value.status == 422


def test_r2_console_accepts_comma(client, hub):
    demo_stores(hub)
    r = client.post('/api/admin/waves', json={'area': 'ddp', 'people': '3,000'}, headers=H)
    assert r.status_code == 200 and r.json()['people'] == 3000


# ---------- R3 영업시간 형식 ----------
@pytest.mark.parametrize('v,want', [('9', '09:00'), ('9:0', '09:00'), ('09:00', '09:00'), ('21시', '21:00'),
                                    ('21시 30분', '21:30'), ('2130', '21:30'), ('930', '09:30'), ('24:00', '24:00'),
                                    ('25:00', None), ('12:60', None), ('저녁', None), ('', None)])
def test_r3_hours_parse(v, want):
    assert _hhmm(v) == want


def test_r3_open_now_variants():
    t = 1797517800.0                                    # 2026-12-17 23:30 KST
    assert _open_now('9:00', '24:00', t)                # 예전에는 '9:00' > '18:00'(글자 비교)라 틀렸다
    assert _open_now('18', '2', t)                      # 자정 넘김
    assert _open_now('00:00', '00:00', t)               # 시작 = 끝 → 24시간
    assert not _open_now('11:00', '22:00', t)
    assert not _open_now('저녁', '22:00', t)


def test_r3_register_rejects_unreadable_hours(client, hub):
    sid = hub.areas['ddp'].ids[0]
    r = client.post(f'/api/admin/stores/{sid}/register', json={'total': 10, 'open_from': '저녁', 'open_to': '새벽'},
                    headers=H)
    assert r.status_code == 422 and r.json()['error'] == 'bad_hours'
    r = client.post(f'/api/admin/stores/{sid}/register', json={'total': 10, 'open_from': '17시', 'open_to': '2'},
                    headers=H)
    assert r.status_code == 200
    row = hub.con.execute('SELECT open_from, open_to FROM stores WHERE id=?', (sid,)).fetchone()
    assert (row['open_from'], row['open_to']) == ('17:00', '02:00')


def test_r3_total_tables_upper_bound(hub):
    sid = hub.areas['ddp'].ids[0]
    with pytest.raises(HubError):
        hub.register_store(sid, total=5000, open_from='00:00', open_to='23:59')


# ---------- R4 회차 중 가게가 만석·마감 ----------
def test_r4_full_store_not_recommended(hub):
    stores = demo_stores(hub, n=5, total=10, used=6, dist=650)   # 빈 테이블 4 → 배정 여러 개
    w = hub.start_wave('ddp', people=3000)
    full = w['alloc'][0]['store_id']
    hub.set_tables(full, used=10)                                 # 회차 뒤 사장님이 만석 입력
    for i in range(30):
        o = hub.offers(f'f{i}', 'ddp')
        assert all(c['store_id'] != full for c in o['stores']), '만석 가게를 추천했다'


def test_r4_enroute_guests_count_against_free(hub):
    sid, _ = demo_stores(hub, n=1, total=10, used=8, dist=650)[0]   # 빈 테이블 2
    hub.set_params({'reward_mode': 'always'})
    hub.start_wave('ddp', people=3000)
    got = [hub.offers(f'e{i}', 'ddp') for i in range(4)]
    to_sid = sum(1 for o in got for c in o['stores'][:1] if c['store_id'] == sid and o['reward_on'])
    assert to_sid <= 2, '빈 테이블 2개 가게에 3팀 이상 보냈다'


def test_r4_store_closed_mid_wave(hub, clock):
    stores = demo_stores(hub, n=3, total=10, used=6, dist=650)
    w = hub.start_wave('ddp', people=3000)
    sid = w['alloc'][0]['store_id']
    hub.register_store(sid, total=10, open_from='00:00', open_to='00:01')   # 영업 종료로 바꿈
    o = hub.offers('c1', 'ddp')
    assert all(c['store_id'] != sid for c in o['stores'])


def test_r4_choose_second_choice_that_just_filled(hub):
    demo_stores(hub, n=3, total=10, used=6, dist=650)
    hub.start_wave('ddp', people=3000)
    o = hub.offers('s1', 'ddp')
    second = o['stores'][1]['store_id']
    hub.set_tables(second, used=10)
    with pytest.raises(HubError) as e:
        hub.choose('s1', o['offer_id'], second)
    assert e.value.code == 'taken'
    first = o['stores'][0]['store_id']
    assert hub.choose('s1', o['offer_id'], first)['status'] == 'chosen'   # 1순위는 그대로 고를 수 있다


# ---------- R5 단말 번호가 처음부터 다시 시작 ----------
def test_r5_device_seq_restart(client, hub):
    sid, _ = demo_stores(hub, n=1, used=4)[0]
    tok = client.post('/api/admin/devices', json={'device_id': 'esp32-01', 'store_id': sid}, headers=H).json()['token']
    D = {'X-Device-Token': tok}
    post = lambda d, q: client.post('/api/device/tables', json={'device_id': 'esp32-01', 'delta': d, 'seq': q},
                                    headers=D).json()
    assert post(1, 50)['used'] == 5
    assert post(1, 50)['duplicate'] is True                  # 같은 번호 재전송 → 한 번만
    r = post(1, 1)                                            # 펌웨어를 다시 올려 1부터
    assert r['duplicate'] is False and r['used'] == 6
    assert post(-1, 2)['used'] == 5


# ---------- R6 운영자 입력 실수 ----------
def test_r6_people_typo_guard(hub):
    demo_stores(hub)
    with pytest.raises(HubError) as e:
        hub.start_wave('ddp', people=3_000_000)
    assert e.value.code == 'bad_people'


def test_r6_unknown_area_is_404(client):
    for url in ('/api/board/state?area=nope', '/api/board/stores?area=nope'):
        assert client.get(url).status_code == 404
    assert client.get('/api/admin/stores?area=nope', headers=H).status_code == 404
    assert client.get('/api/admin/suggest?area=nope', headers=H).status_code == 404


@pytest.mark.parametrize('body,code', [({'start': '어제'}, 'bad_time'), ({'start': '2026-12-18 22:50', 'speed': 0}, 'bad_speed'),
                                       ({'start': '2026-12-18 22:50', 'speed': 'x'}, 'bad_speed'), ({}, 'bad_time')])
def test_r6_replay_input(client, body, code):
    r = client.post('/api/admin/replay', json=body, headers=H)
    assert r.status_code == 422 and r.json()['error'] == code


def test_r6_replay_accepts_other_time_formats(client):
    r = client.post('/api/admin/replay', json={'start': '202612182250', 'speed': '2'}, headers=H)
    assert r.status_code == 200 and r.json()['time'] == '2026-12-18 22:50'


def test_r6_device_id_required(client, hub):
    sid = hub.areas['ddp'].ids[0]
    assert client.post('/api/admin/devices', json={'store_id': sid}, headers=H).status_code == 422


# ---------- R7 회차 뒤 파라미터를 바꿔도 지난 계산은 그대로 ----------
def test_r7_kpi_uses_wave_params(hub):
    demo_stores(hub)
    hub.start_wave('ddp', people=3000)
    before = hub.kpis('ddp')['sales_per_won']
    hub.set_params({'group': 4})
    assert hub.kpis('ddp')['sales_per_won'] == pytest.approx(before)


# ---------- R8 인구 데이터 이상 ----------
def _rec(t, lo, hi, fc):
    return {'SeoulRtd.citydata_ppltn': [{
        'AREA_NM': 'DDP(동대문디자인플라자)', 'PPLTN_TIME': t, 'AREA_PPLTN_MIN': str(lo), 'AREA_PPLTN_MAX': str(hi),
        'FCST_PPLTN': [{'FCST_TIME': ft, 'FCST_PPLTN_MIN': str(a), 'FCST_PPLTN_MAX': str(b)} for ft, a, b in fc]}]}


def test_r8_past_forecast_ignored(hub):
    collector.save(hub.con, collector.parse(_rec('2026-12-17 22:00', 30000, 30000,
                                                 [('2026-12-17 21:00', 1000, 1000),      # 과거 '예측'
                                                  ('2026-12-17 23:00', 20000, 20000)])), 0)
    s = hub.suggest_people('ddp')
    assert s['fcst_1h'] == 20000


def test_r8_only_past_forecast_gives_no_suggestion(hub):
    collector.save(hub.con, collector.parse(_rec('2026-12-17 22:00', 30000, 30000, [('2026-12-17 21:00', 1, 1)])), 0)
    s = hub.suggest_people('ddp')
    assert s['people'] is None and s['reason'] == 'no_forecast'


def test_r8_jump_flag(hub):
    collector.save(hub.con, collector.parse(_rec('2026-12-17 21:55', 30000, 32000, [('2026-12-17 22:55', 1, 1)])), 0)
    collector.save(hub.con, collector.parse(_rec('2026-12-17 22:00', 300000, 320000, [('2026-12-17 23:00', 1, 1)])), 1)
    s = hub.suggest_view('ddp')
    assert s['jump'] and s['prev'] == 31000
    collector.save(hub.con, collector.parse(_rec('2026-12-17 22:05', 300000, 320000, [('2026-12-17 23:05', 1, 1)])), 2)
    assert not hub.suggest_view('ddp').get('jump')            # 그 뒤로 이어지면 급변이 아니다


# ---------- R9 새 회차를 열면 지난 회차의 잡기만 풀린다 ----------
def test_r9_new_wave_releases_unchosen(hub):
    demo_stores(hub, n=5, total=10, used=6, dist=650)
    hub.start_wave('ddp', people=3000)
    a = hub.offers('u1', 'ddp')                                    # 잡기만
    b = hub.offers('u2', 'ddp')
    c = hub.choose('u2', b['offer_id'], b['stores'][0]['store_id'])   # 코드 받음
    w2 = hub.start_wave('ddp', people=3000)
    assert hub.offer_view(a['offer_id'])['status'] == 'expired'
    assert hub.offer_view(b['offer_id'])['status'] == 'chosen'       # 이미 고른 손님은 그대로
    again = hub.offers('u1', 'ddp')
    assert again['offer_id'] != a['offer_id'] and again['status'] == 'offered'
    assert hub.con.execute('SELECT wave_id FROM offers WHERE id=?', (again['offer_id'],)).fetchone()[0] == w2['id']
    hub.confirm_visit(c['chosen_store'], c['code'])                   # 지난 회차 코드도 방문 확인된다


# ---------- R10 밤샘 운영 ----------
def test_r10_backup_retention(tmp_path, hub):
    d = tmp_path / 'bk'
    for i in range(60):
        dbm.backup(hub.con, str(d), f'afterlight_wave{i}.db')
        os.utime(d / f'afterlight_wave{i}.db', (T0 + i, T0 + i))
    left = sorted(os.listdir(d))
    assert len(left) == 40 and 'afterlight_wave59.db' in left and 'afterlight_wave0.db' not in left
