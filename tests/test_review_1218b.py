"""12/18 두 번째 검증: 데이터 반입 도구가 틀린 값을 조용히 넣지 않게, 쿠키 500, 서명 키 분리, 시연 준비 문구."""
import json
import os
import sqlite3
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN, ROOT

from afterlight import collector
from afterlight.config import Settings

PY = sys.executable


# ---------- 시각 읽기 ----------
@pytest.mark.parametrize('v,want', [
    ('2026121723', '2026-12-17 23:00'),          # 예전: 유닉스 초로 읽혀 2034-03-16 20:35
    ('20261201 0', '2026-12-01 00:00'),
    ('20261201 21', '2026-12-01 21:00'),
    ('12/01/2026 20:05', '2026-12-01 20:05'),     # 엑셀로 다시 저장한 월/일/년
    ('2026-12-01 오후 8:05', '2026-12-01 20:05'),
    ('2026-12-01 오전 12:30', '2026-12-01 00:30'),
    ('2026-12-01 23:00', '2026-12-01 23:00'),
    ('202612012300', '2026-12-01 23:00'),
    ('1765000000', '2025-12-06 14:46'),           # 유닉스 초는 그대로(17억대)
    (1765000000, '2025-12-06 14:46'),
    ('20261301 10', None), ('2026-13-01 10:00', None),
])
def test_norm_time_formats(v, want):
    assert collector.norm_time(v) == want


def test_parse_counts_skipped_rows():
    sk = {}
    rows = collector.parse([{'AREA_NM': 'x', 'PPLTN_TIME': '2026-12-01 20:00', 'AREA_PPLTN_MIN': '*'},
                            {'AREA_NM': 'x', 'PPLTN_TIME': '모름', 'AREA_PPLTN_MIN': '10'},
                            {'AREA_NM': 'x', 'PPLTN_TIME': '2026-12-01 20:05', 'AREA_PPLTN_MIN': '1,000'}], skipped=sk)
    assert [r['pmin'] for r in rows] == [1000]
    assert sum(v[0] for v in sk.values()) == 2 and len(sk) == 2


def test_csv_lowercase_header_is_read():
    objs = collector.load_bytes('a.csv', 'area_nm,ppltn_time,area_ppltn_min\nx,2026-12-01 20:00,5\n'.encode())
    assert len(collector.parse(objs[0])) == 1


def _import(tmp_path, name, val, *extra):
    d = tmp_path / name
    d.mkdir()
    (d / 'p.csv').write_text(f'AREA_NM,PPLTN_TIME,AREA_PPLTN_MIN,AREA_PPLTN_MAX\nDDP(동대문디자인플라자),2026-12-01 21:00,{val},{val}\n',
                             encoding='utf-8')
    env = os.environ | {'AFTERLIGHT_DB_PATH': str(tmp_path / 'p.db'), 'AFTERLIGHT_DATA_DIR': str(tmp_path / 'data')}
    return subprocess.run([PY, '-m', 'afterlight.collector', 'import', str(d), *extra], cwd=ROOT, env=env,
                          capture_output=True, text=True).stdout


def test_reimport_reports_conflict_and_replace_fixes_it(tmp_path):
    _import(tmp_path, 'a', 3000)
    out = _import(tmp_path, 'b', 30000)
    assert '값이 다른 것 1건' in out and '--replace' in out
    db = sqlite3.connect(tmp_path / 'p.db')
    assert db.execute('SELECT pmin FROM population').fetchone()[0] == 3000
    _import(tmp_path, 'c', 30000, '--replace')
    assert db.execute('SELECT pmin FROM population').fetchone()[0] == 30000


# ---------- 밤 영업 비율: 쉼표 숫자 ----------
def _sales(tmp_path, n_kor, e_kor):
    p = tmp_path / 's.csv'
    p.write_text('서비스_업종_코드_명,시간대_17~21_매출_건수,시간대_21~24_매출_건수\n'
                 f'한식음식점,"{e_kor}","{n_kor}"\n호프-간이주점,"400","300"\n', encoding='cp949')
    return subprocess.run([PY, 'tools/night_open.py', str(p), '--out', str(tmp_path / 'n.json')], cwd=ROOT,
                          capture_output=True, text=True)


def test_night_open_comma_numbers_match_plain(tmp_path):
    assert _sales(tmp_path, '1,500', '40,000').returncode == 0
    a = json.load(open(tmp_path / 'n.json', encoding='utf-8'))
    assert _sales(tmp_path, '1500', '40000').returncode == 0
    b = json.load(open(tmp_path / 'n.json', encoding='utf-8'))
    assert a == b and a['by_service']['한식음식점'] == 0.05


def test_night_open_rejects_non_numbers(tmp_path):
    r = _sales(tmp_path, 'abc', '40000')
    assert r.returncode != 0 and '숫자가 아닌 행' in (r.stdout + r.stderr)


# ---------- 백테스트 --hours ----------
def test_backtest_hours():
    sys.path.insert(0, os.path.join(ROOT, 'tools'))
    import backtest
    assert backtest.parse_hours('21-24') == backtest.parse_hours('21~24') == (21, 24)
    assert backtest.parse_hours('21') == (21, 22)
    assert backtest.in_hours(1, (22, 2)) and backtest.in_hours(23, (22, 2)) and not backtest.in_hours(12, (22, 2))
    with pytest.raises(SystemExit):
        backtest.parse_hours('25')


# ---------- 쿠키 ----------
def test_non_ascii_cookie_gets_new_session_not_500(client):
    r = TestClient(client.app).get('/api/me', headers=[(b'cookie', 'al_sid=한.abc'.encode())])
    assert r.status_code == 200 and 'al_sid=' in r.headers.get('set-cookie', '')


def test_session_key_survives_admin_token_change(tmp_path):
    d = tmp_path / 'data'
    a = Settings(data_dir=str(d), db_path=str(tmp_path / 'h.db'))
    a.admin_token = ''  # 환경변수로 준 토큰이 있어도 이 시험은 파일 쪽 경로를 본다
    if not a._admin_from_file:
        pytest.skip('AFTERLIGHT_ADMIN_TOKEN이 환경에 있음')
    k1 = a.cookie_key()
    s = json.load(open(d / 'secrets.json'))
    s['admin_token'] = 'rotated'
    json.dump(s, open(d / 'secrets.json', 'w'))
    b = Settings(data_dir=str(d), db_path=str(tmp_path / 'h.db'))
    assert b.admin_token == 'rotated' and b.cookie_key() == k1


def test_plain_settings_do_not_write_session_key(tmp_path):
    d = tmp_path / 'data'
    Settings(data_dir=str(d), db_path=str(tmp_path / 'h.db'))
    if os.path.exists(d / 'secrets.json'):
        assert 'session_key' not in json.load(open(d / 'secrets.json'))


def test_explicit_admin_token_derives_key_without_file(tmp_path):
    c = Settings(data_dir=str(tmp_path / 'nod'), db_path=str(tmp_path / 'h.db'), admin_token=ADMIN)
    assert c.cookie_key() == 'admin:' + ADMIN and not os.path.exists(tmp_path / 'nod' / 'secrets.json')


# ---------- 시민 화면: 찬 가게 표시, 방문 뒤 새로고침 ----------
from conftest import demo_stores  # noqa: E402


def test_filled_store_is_marked_full_on_reload(hub):
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    hub.start_wave('ddp', 'ddp', 5000)
    o = hub.offers('f1', 'ddp')
    other = o['stores'][1]['store_id']
    assert not any(s['full'] for s in o['stores'])
    hub.set_tables(other, used=10)                         # 그 뒤 사장님이 만석 입력
    again = hub.offers('f1', 'ddp')                        # 같은 추천을 다시 받음(새로고침)
    assert again['offer_id'] == o['offer_id']
    card = next(s for s in again['stores'] if s['store_id'] == other)
    assert card['full'] and card['free'] == 0
    with pytest.raises(Exception):
        hub.choose('f1', o['offer_id'], other)            # 서버도 같은 기준으로 거절
    held = next(s for s in again['stores'] if s['store_id'] == o['stores'][0]['store_id'])
    assert not held['full']                               # 내가 잡아 둔 자리는 그대로


def _visit(hub, sess):
    o = hub.offers(sess, 'ddp')
    sid = o['stores'][0]['store_id']
    c = hub.choose(sess, o['offer_id'], sid)
    hub.confirm_visit(sid, c['code'], 'seated')
    return o['offer_id']


def test_reload_after_visit_shows_visit_not_new_hold(hub):
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    hub.start_wave('ddp', 'ddp', 5000)
    oid = _visit(hub, 'r1')
    held = hub.con.execute("SELECT COUNT(*) FROM offers WHERE status='offered'").fetchone()[0]
    again = hub.offers('r1', 'ddp')
    assert again['offer_id'] == oid and again['status'] == 'visited'
    assert hub.con.execute("SELECT COUNT(*) FROM offers WHERE status='offered'").fetchone()[0] == held


def test_booth_reload_after_visit_gives_new_offer(hub):
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    hub.set_params({'booth': 1})
    hub.start_wave('ddp', 'ddp', 5000)
    oid = _visit(hub, 'b2')
    again = hub.offers('b2', 'ddp')
    assert again['offer_id'] != oid and again['status'] == 'offered'


def test_new_wave_after_visit_gives_new_offer(hub, clock):
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    hub.start_wave('ddp', 'ddp', 5000)
    oid = _visit(hub, 'w1')
    clock.t += 60
    hub.start_wave('ddp', 'ddp', 5000)
    assert hub.offers('w1', 'ddp')['offer_id'] != oid


def test_board_qr_button_not_named_links():
    s = open(os.path.join(ROOT, 'afterlight/web/board.html'), encoding='utf-8').read()
    assert 'onclick="links()"' not in s and 'function links(' not in s and 'onclick="qrLinks()"' in s
