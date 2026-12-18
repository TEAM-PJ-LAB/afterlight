"""데이터 교체(tools/load_data.py)와, 가게 목록이 바뀌어 등록 가게가 목록에서 빠졌을 때 허브가 멈추지 않는지."""
import os
import sys

from conftest import ROOT, demo_stores

sys.path.insert(0, os.path.join(ROOT, 'tools'))
import load_data  # noqa: E402


def test_kind_of(tmp_path):
    lic = tmp_path / 'a.csv'
    lic.write_text('관리번호,사업장명,좌표정보(X),좌표정보(Y)\n1,가,1,2\n', encoding='cp949')
    sales = tmp_path / 'b.csv'
    sales.write_text('서비스_업종_코드_명,시간대_21~24_매출_금액,시간대_17~21_매출_금액\n한식음식점,1,2\n', encoding='utf-8')
    pop_csv = tmp_path / 'c.csv'
    pop_csv.write_text('AREA_NM,PPLTN_TIME,AREA_PPLTN_MIN\nDDP,2026-12-17 22:00,1\n', encoding='utf-8')
    other = tmp_path / 'd.csv'
    other.write_text('x,y\n1,2\n', encoding='utf-8')
    assert load_data.kind_of(str(lic)) == 'license'
    assert load_data.kind_of(str(sales)) == 'sales'
    assert load_data.kind_of(str(pop_csv)) == 'population'
    assert load_data.kind_of(str(tmp_path / 'e.jsonl')) == 'population'
    assert load_data.kind_of(str(other)) == 'unknown'


def test_registered_store_missing_from_list(hub):
    """새 인허가 데이터에서 사라진 등록 가게(폐업·관리번호 변경)가 DB에 남아도 회차·추천·상황판이 돈다."""
    demo_stores(hub, n=5, total=10, used=7, dist=900)
    with hub.tx():
        hub.con.execute("INSERT INTO stores(id, area, total_tables, used_tables, participating, open_from, open_to, "
                        "token_hash) VALUES('gone-1', 'ddp', 10, 0, 1, '00:00', '23:59', 'x')")
    w = hub.start_wave('ddp', 'ddp', 5000)
    assert w['reward_on'] and w['alloc']
    assert hub.offers('s1', 'ddp')['stores']
    assert hub.board_state('ddp')['stores']
    assert hub.areas['ddp'].name_of('gone-1') == 'gone-1'
