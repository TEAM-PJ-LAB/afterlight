"""데이터 받기: 받은 파일이 예상과 달라도 가게 목록과 인구 기록이 같은 결과로 만들어지는지."""
import copy
import gzip
import io
import json
import math
import os
import zipfile

import pytest

from afterlight import collector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = json.load(open(os.path.join(ROOT, 'config', 'areas.json'), encoding='utf-8'))


# ---------- 가게 목록(성동구 가짜 인허가 파일) ----------
def fake_rows():
    """뚝섬로13길 38 주변 60곳(영업 50, 폐업 10)과 멀리 떨어진 5곳."""
    rows = []
    for i in range(65):
        far = i >= 60
        ang, r = i * 2.4, (60 + 12 * i) if not far else 5000
        lon = 127.0470 + r * math.cos(ang) / 88000
        lat = 37.5440 + r * math.sin(ang) / 111000
        rows.append({'id': f'3040000-101-2020-{i:05d}', 'open': i % 6 != 5 or far, 'name': f'가게{i}',
                     'addr': '서울특별시 성동구 뚝섬로13길 38 (성수동2가)' if i == 0 else f'서울특별시 성동구 성수이로 {i}',
                     'area': 20 + i, 'lon': lon, 'lat': lat})
    return rows


def expected_open_near():
    return sum(1 for i, r in enumerate(fake_rows()) if r['open'] and i < 60)


def write_csv(path, rows, style):
    pd = pytest.importorskip('pandas')
    from pyproj import Transformer
    crs = {'ko': 'EPSG:5174', 'api': 'EPSG:5174', 'new': 'EPSG:5174', 'grs': 'EPSG:5186'}.get(style)
    tr = Transformer.from_crs('EPSG:4326', crs, always_xy=True) if crs else None
    out = []
    for r in rows:
        x, y = tr.transform(r['lon'], r['lat']) if tr else (r['lon'], r['lat'])
        code = '01' if r['open'] else '03'
        if style == 'ko' or style == 'grs':
            out.append({'관리번호': r['id'], '영업상태코드': code, '영업상태명': '영업/정상' if r['open'] else '폐업',
                        '시설총규모': str(r['area']), '좌표정보(X)': f'{x:.3f}', '좌표정보(Y)': f'{y:.3f}',
                        '사업장명': r['name'], '업태구분명': '한식', '도로명주소': r['addr'], '지번주소': ''})
        elif style == 'api':
            out.append({'MGTNO': r['id'], 'TRDSTATEGBN': code[-1], 'FACILTOTSCP': f'{r["area"]:,}', 'X': f'{x:.3f}',
                        'Y': f'{y:.3f}', 'BPLCNM': r['name'], 'UPTAENM': '한식', 'RDNWHLADDR': r['addr']})
        elif style == 'new':
            out.append({'관리번호': r['id'], '영업상태명': '영업/정상' if r['open'] else '폐업', '소재지면적': str(r['area']),
                        '좌표정보x(epsg5174)': x, '좌표정보y(epsg5174)': y, '사업장명': r['name'], '도로명전체주소': r['addr']})
        elif style == 'lonlat':
            out.append({'관리번호': r['id'], '영업상태코드': code, '시설총규모': r['area'], '경도': x, '위도': y,
                        '사업장명': r['name'], '도로명주소': r['addr']})
    enc = {'ko': 'cp949', 'grs': 'cp949', 'api': 'utf-8-sig'}.get(style, 'utf-8')
    pd.DataFrame(out).to_csv(path, index=False, encoding=enc)


@pytest.fixture
def prep(tmp_path, monkeypatch):
    pytest.importorskip('pandas'); pytest.importorskip('pyproj')
    import sys
    sys.path.insert(0, os.path.join(ROOT, 'tools'))
    import prep_stores
    raw = tmp_path / 'raw'
    raw.mkdir()
    monkeypatch.setattr(prep_stores, 'RAW', str(raw))
    return prep_stores, raw


def seongsu_only():
    return {'seongsu': copy.deepcopy(CONF['seongsu'])}


@pytest.mark.parametrize('style', ['ko', 'api', 'new', 'lonlat', 'grs'])
def test_seongdong_file_variants(prep, style):
    ps, raw = prep
    write_csv(raw / '일반음식점_성동구.csv', fake_rows(), style)
    stores, areas, notes = ps.build(seongsu_only())
    assert not notes and 'seongsu' in areas
    a = areas['seongsu']
    assert ps.in_radius(stores, a) == expected_open_near()
    # 중심은 '뚝섬로13길 38' 가게 좌표, 출발 지점은 중심
    lon, lat = a['center']
    assert abs(lon - 127.0470 - 60 / 88000) < 2e-4 and abs(lat - 37.5440) < 2e-4
    assert a['origins'][0]['id'] == 'splanet' and a['origins'][0]['lonlat'] == a['center']
    s0 = next(s for s in stores if s['id'].endswith('00000'))
    assert s0['area_m2'] == 20 and s0['gu'] == '성동구'


def test_seoul_wide_file_filtered_by_address(prep):
    ps, raw = prep
    rows = fake_rows() + [dict(r, id='x' + r['id'], addr='서울특별시 강남구 테헤란로 1') for r in fake_rows()]
    write_csv(raw / '서울시_일반음식점_전체.csv', rows, 'ko')
    stores, areas, _ = ps.build(seongsu_only())
    assert all('강남구' not in s['addr'] for s in stores)
    assert ps.in_radius(stores, areas['seongsu']) == expected_open_near()


def test_center_falls_back_to_street(prep):
    ps, raw = prep
    rows = fake_rows()
    rows[0]['addr'] = '서울특별시 성동구 뚝섬로13길 40'
    write_csv(raw / '일반음식점_성동구.csv', rows, 'ko')
    _stores, areas, notes = ps.build(seongsu_only())
    assert 'seongsu' in areas and not notes


def test_bad_file_turns_area_off_with_reason(prep):
    ps, raw = prep
    (raw / '일반음식점_성동구.csv').write_text('관리번호,사업장명\n1,가게\n', encoding='utf-8')
    _stores, areas, notes = ps.build(seongsu_only())
    assert 'seongsu' not in areas and '면적' in notes['seongsu']


def test_ddp_output_unchanged():
    """실제 중구·종로구 파일로 만든 가게 목록이 지금 data/stores.json과 같다(sim2.py 대조 T1의 전제)."""
    pytest.importorskip('pandas'); pytest.importorskip('pyproj')
    if not os.path.exists(os.path.join(ROOT, 'data', 'raw', '일반음식점_중구.csv')):
        pytest.skip('원본 인허가 파일 없음')
    import sys
    sys.path.insert(0, os.path.join(ROOT, 'tools'))
    import prep_stores
    stores, areas, _ = prep_stores.build({'ddp': CONF['ddp']})
    old = json.load(open(os.path.join(ROOT, 'data', 'stores.json'), encoding='utf-8'))
    assert [s for s in old if s['gu'] in ('중구', '종로구')] == stores
    assert prep_stores.in_radius(stores, areas['ddp']) == 1896


# ---------- 실시간 인구 ----------
KNOWN = ['DDP(동대문디자인플라자)', '동대문 관광특구', '동대문역', '광장(전통)시장', '성수카페거리', '뚝섬역']


def row(name='DDP(동대문디자인플라자)', t='2026-12-17 22:55', lo='31000', hi='33000', fc=None):
    return {'AREA_NM': name, 'AREA_CD': 'POI000', 'AREA_CONGEST_LVL': '붐빔', 'AREA_PPLTN_MIN': lo, 'AREA_PPLTN_MAX': hi,
            'PPLTN_TIME': t, 'FCST_PPLTN': fc if fc is not None else [
                {'FCST_TIME': '2026-12-17 23:55', 'FCST_CONGEST_LVL': '보통', 'FCST_PPLTN_MIN': '18000', 'FCST_PPLTN_MAX': '20000'}]}


@pytest.mark.parametrize('raw,want', [
    ('2026-12-17 23:00', '2026-12-17 23:00'), ('2026-12-17 23:00:00', '2026-12-17 23:00'),
    ('202612172300', '2026-12-17 23:00'), ('20261217 2300', '2026-12-17 23:00'), ('2026/12/17 23:00', '2026-12-17 23:00'),
    ('2026-12-17T23:00:00+09:00', '2026-12-17 23:00'), (1797516000, '2026-12-17 23:00'), ('1797516000000', '2026-12-17 23:00'),
    ('', None), ('어제', None)])
def test_norm_time(raw, want):
    assert collector.norm_time(raw) == want


@pytest.mark.parametrize('got,want', [
    ('DDP(동대문디자인플라자)', 'DDP(동대문디자인플라자)'), ('DDP (동대문디자인플라자)', 'DDP(동대문디자인플라자)'),
    ('동대문디자인플라자', 'DDP(동대문디자인플라자)'), ('동대문관광특구', '동대문 관광특구'), ('광장시장', '광장(전통)시장'),
    ('뚝섬역', '뚝섬역'), ('강남역', '강남역')])
def test_canon_place(got, want):
    alias = CONF['_place_alias']
    assert collector.canon_place(got, KNOWN, alias) == want


def test_parse_fixes_swapped_range_and_string_forecast():
    r = row(lo='33000', hi='31000', fc=json.dumps([{'FCST_TIME': '202612172355', 'FCST_PPLTN_MIN': '20000', 'FCST_PPLTN_MAX': '18000'}]))
    out = collector.parse({'x': r}, KNOWN)
    assert out[0]['pmin'] == 31000 and out[0]['pmax'] == 33000
    assert out[0]['fcst'] == [{'time': '2026-12-17 23:55', 'pmin': 18000, 'pmax': 20000, 'congest': None}]


def to_xml(r):
    fc = ''.join(f'<FCST_PPLTN><FCST_TIME>{f["FCST_TIME"]}</FCST_TIME><FCST_PPLTN_MIN>{f["FCST_PPLTN_MIN"]}</FCST_PPLTN_MIN>'
                 f'<FCST_PPLTN_MAX>{f["FCST_PPLTN_MAX"]}</FCST_PPLTN_MAX></FCST_PPLTN>' for f in r['FCST_PPLTN'])
    body = ''.join(f'<{k}>{v}</{k}>' for k, v in r.items() if k != 'FCST_PPLTN')
    return (f'<?xml version="1.0" encoding="UTF-8"?><Map><RESULT><RESULT.CODE>INFO-000</RESULT.CODE></RESULT>'
            f'<SeoulRtd.citydata_ppltn>{body}<FCST_PPLTN>{fc}</FCST_PPLTN></SeoulRtd.citydata_ppltn></Map>').encode()


def write_variants(d):
    """정우진 수집기가 보낼 수 있는 여러 형식. 장소·시각이 모두 다른 7건."""
    d.mkdir()
    (d / 'a.json').write_text(json.dumps({'SeoulRtd.citydata_ppltn': [row(t='2026-12-17 22:00')]}, ensure_ascii=False), encoding='utf-8-sig')
    (d / 'b.jsonl').write_text('\n'.join(json.dumps(row(t=t), ensure_ascii=False) for t in ('202612172205', '202612172210')), encoding='utf-8')
    (d / 'c.xml').write_bytes(to_xml(row(t='2026-12-17 22:15')))
    (d / 'd.json.gz').write_bytes(gzip.compress(json.dumps([row(name='동대문역', t='2026-12-17 22:15')], ensure_ascii=False).encode()))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('day/e.json', json.dumps(row(name='광장시장', t='2026-12-17 22:15'), ensure_ascii=False))
    (d / 'f.zip').write_bytes(buf.getvalue())
    r = row(name='DDP', t='2026-12-17 22:20')
    r['FCST_PPLTN'] = json.dumps(r['FCST_PPLTN'], ensure_ascii=False)
    import csv
    with open(d / 'g.csv', 'w', encoding='cp949', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(r)); w.writeheader(); w.writerow(r)
    (d / 'h.json').write_text(json.dumps({'RESULT': {'RESULT.CODE': 'ERROR-500', 'RESULT.MESSAGE': '서버 오류'}}), encoding='utf-8')
    (d / 'broken.json').write_text('{ not json', encoding='utf-8')
    (d / 'unknown.json').write_text(json.dumps(row(name='강남역', t='2026-12-17 22:20'), ensure_ascii=False), encoding='utf-8')


def test_import_any_format(hub, tmp_path):
    d = tmp_path / 'rec'
    write_variants(d)
    dry = collector.import_dir(hub.cfg, hub.con, str(d), dry=True)
    assert dry['inserted'] == 0
    st = collector.import_dir(hub.cfg, hub.con, str(d))
    assert st['places']['DDP(동대문디자인플라자)'] == {'rows': 5, 'from': '2026-12-17 22:00', 'to': '2026-12-17 22:20'}
    assert st['places']['동대문역']['rows'] == 1 and st['places']['광장(전통)시장']['rows'] == 1
    assert st['unknown'] == ['강남역'] and st['empty'] == 1 and len(st['unread']) == 1
    assert st['inserted'] == 8
    again = collector.import_dir(hub.cfg, hub.con, str(d))
    assert again['inserted'] == 0                      # 같은 장소·기준 시각은 한 번만
    s = hub.suggest_people('ddp')                      # 들어간 값으로 퇴장 인원 제안이 돈다
    assert s['time'] == '2026-12-17 22:20' and s['now'] == 32000 and s['fcst_1h'] == 19000


def test_collector_watches_seongsu_before_its_store_file():
    """성동구 가게 파일이 없어도 성수 장소의 인구는 미리 쌓는다."""
    places, _ = collector.known_places(None)
    assert '성수카페거리' in places and '뚝섬역' in places


def test_api_error_message():
    assert collector.api_result({'RESULT': {'RESULT.CODE': 'INFO-200', 'RESULT.MESSAGE': '해당하는 데이터가 없습니다.'}}) \
        == 'INFO-200 해당하는 데이터가 없습니다.'
    assert collector.api_result({'RESULT': {'RESULT.CODE': 'INFO-000'}}) is None


def test_stale_flag(hub, clock):
    collector.save(hub.con, collector.parse(row(t='2026-12-17 17:00')), 0)
    s = hub.suggest_view('ddp')                        # 시계는 18:33
    assert s['stale'] and s['age_min'] == 93
    collector.save(hub.con, collector.parse(row(t='2026-12-17 18:30')), 0)
    assert not hub.suggest_view('ddp')['stale']
