"""음식점 인허가 파일 → data/stores.json, config/areas.json → data/areas.json.

허브(라즈베리파이)에서는 좌표 변환 라이브러리 없이 돌도록, 변환은 여기서 한 번만 한다.
좌표는 sim2.py와 같은 EPSG:5174(m) 평면 좌표로 저장하고, 지도용 경도·위도를 함께 둔다.

    python tools/prep_stores.py                       # data/raw/ 의 인허가 파일을 읽는다
    python tools/prep_stores.py --crs 성동구=EPSG:5181  # 좌표계를 직접 지정(자동 판별이 틀릴 때)

받은 파일이 예상과 달라도 돌도록 한다.
- 파일: data/raw/일반음식점_<구>.csv 가 먼저. 없으면 이름에 <구>가 든 csv/xlsx,
  그것도 없으면 이름에 '서울'·'전체'가 든 파일에서 주소에 <구>가 든 행만 쓴다.
- 인코딩: utf-8(BOM 포함), cp949, euc-kr 순으로 시도(cp949 파일은 utf-8에서 반드시 실패한다).
- 열 이름: 한글 원본, 서울 API 영문(MGTNO·BPLCNM·X·Y…), '좌표정보x(epsg5174)' 같은 변형, 경도·위도 열.
- 좌표계: 경도·위도면 WGS84, Y가 50만보다 크면 EPSG:5186, 아니면 EPSG:5174(서울 인허가 원본).
- 영업 중: 영업상태코드 01(또는 1). 코드가 없으면 영업상태명에 '영업'이 든 행.
DDP(중구·종로구) 원본 파일이면 결과가 예전과 바이트 단위로 같다(sim2.py 대조 T1).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

import numpy as np
import pandas as pd
from pyproj import Transformer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, 'data', 'raw')
OUT = os.path.join(ROOT, 'data')
TM = 'EPSG:5174'
TO_TM = Transformer.from_crs('EPSG:4326', TM, always_xy=True)
TO_LL = Transformer.from_crs(TM, 'EPSG:4326', always_xy=True)

# 표준 열 이름 ← 받을 수 있는 열 이름들 (비교는 소문자·공백 없앰)
COLS = {
    'id': ['관리번호', 'MGTNO', 'MNG_NO'],
    'status': ['영업상태코드', 'TRDSTATEGBN', 'SALS_STTS_CD', '영업상태구분코드'],
    'status_name': ['영업상태명', 'TRDSTATENM', 'SALS_STTS_NM'],
    'area': ['시설총규모', 'FACILTOTSCP', 'FCLT_TOTL_SCALE'],
    'area_alt': ['소재지면적', 'SITEAREA', 'LCTN_AREA'],
    'x': ['좌표정보(X)', '좌표정보x(epsg5174)', '좌표정보X', 'X', 'CRD_INFO_X'],
    'y': ['좌표정보(Y)', '좌표정보y(epsg5174)', '좌표정보Y', 'Y', 'CRD_INFO_Y'],
    'lon': ['경도', 'lon', 'lng', 'longitude'],
    'lat': ['위도', 'lat', 'latitude'],
    'name': ['사업장명', 'BPLCNM', 'BPLC_NM', '상호명'],
    'type': ['업태구분명', 'UPTAENM', 'BZSTAT_SE_NM', '위생업태명'],
    'road': ['도로명주소', '도로명전체주소', 'RDNWHLADDR', 'ROAD_NM_ADDR'],
    'jibun': ['지번주소', '소재지전체주소', 'SITEWHLADDR', 'LOTNO_ADDR'],
}


class PrepError(Exception):
    pass


def _key(c: str) -> str:
    return re.sub(r'\s+', '', str(c)).lower().lstrip('﻿')


def read_table(path: str) -> pd.DataFrame:
    """csv(여러 인코딩)·xlsx를 문자열 표로 읽는다."""
    if path.lower().endswith(('.xlsx', '.xls')):
        try:
            return pd.read_excel(path, dtype=str)
        except ImportError as e:
            raise PrepError(f'{path}: 엑셀을 읽으려면 pip install openpyxl ({e})') from e
    last = None
    for enc in ('utf-8-sig', 'cp949', 'euc-kr'):
        try:
            return pd.read_csv(path, encoding=enc, dtype=str, low_memory=False)
        except UnicodeDecodeError as e:
            last = e
    raise PrepError(f'{path}: 인코딩을 알 수 없음 ({last})')


def standardize(raw: pd.DataFrame) -> pd.DataFrame:
    """열 이름을 표준 이름으로 바꾼다. 없는 열은 만들지 않는다."""
    have = {_key(c): c for c in raw.columns}
    ren = {}
    for std, names in COLS.items():
        for n in names:
            if _key(n) in have and have[_key(n)] not in ren:
                ren[have[_key(n)]] = std
                break
    d = raw.rename(columns=ren)
    d = d.loc[:, ~d.columns.duplicated()]
    missing = [c for c in ('id',) if c not in d.columns]
    if missing:
        raise PrepError(f'필수 열 없음: 관리번호. 받은 열: {list(raw.columns)[:15]}…')
    if 'area' not in d.columns and 'area_alt' in d.columns:
        d['area'] = d['area_alt']
        print('  · 시설총규모 열이 없어 소재지면적을 쓴다', file=sys.stderr)
    if 'area' not in d.columns:
        raise PrepError(f'면적 열(시설총규모·소재지면적) 없음. 받은 열: {list(raw.columns)[:15]}…')
    has_xy = 'x' in d.columns and 'y' in d.columns
    has_ll = 'lon' in d.columns and 'lat' in d.columns
    if not (has_xy or has_ll):
        raise PrepError(f'좌표 열(좌표정보(X)·(Y) 또는 경도·위도) 없음. 받은 열: {list(raw.columns)[:15]}…')
    return d


def open_rows(d: pd.DataFrame) -> pd.Series:
    if 'status' in d.columns and d['status'].notna().any():
        code = d['status'].fillna('').str.strip()
        code = code.where(~code.str.fullmatch(r'\d'), '0' + code)
        return code == '01'
    if 'status_name' in d.columns:
        return d['status_name'].fillna('').str.contains('영업') & ~d['status_name'].fillna('').str.contains('폐업|휴업')
    print('  · 영업상태 열이 없어 모든 행을 영업 중으로 본다', file=sys.stderr)
    return pd.Series(True, index=d.index)


def detect_crs(x: np.ndarray, y: np.ndarray) -> str:
    mx, my = float(np.median(x)), float(np.median(y))
    if 124 <= mx <= 132 and 33 <= my <= 39:
        return 'EPSG:4326'
    if 100000 <= mx <= 400000 and 500000 < my <= 700000:
        return 'EPSG:5186'
    if 100000 <= mx <= 400000 and 300000 <= my <= 500000:
        return TM
    raise PrepError(f'좌표계를 알 수 없음(X 중앙값 {mx:.1f}, Y 중앙값 {my:.1f}). --crs 구=EPSG:번호로 지정')


def to_tm(x: np.ndarray, y: np.ndarray, crs: str):
    if crs == TM:
        return x, y
    tx, ty = Transformer.from_crs(crs, TM, always_xy=True).transform(x, y)
    return np.asarray(tx, float), np.asarray(ty, float)


def load_gu(gu: str, path: str | None = None, crs: str | None = None, addr_filter: bool = False) -> pd.DataFrame:
    """sim2.py와 같은 거름: 영업 중, 면적·좌표가 숫자인 행만, 파일 안 순서 유지. 좌표는 EPSG:5174."""
    path = path or os.path.join(RAW, f'일반음식점_{gu}.csv')
    d = standardize(read_table(path))
    if addr_filter:
        addr = d.get('road', pd.Series('', index=d.index)).fillna('') + ' ' + d.get('jibun', pd.Series('', index=d.index)).fillna('')
        d = d[addr.str.contains(gu, regex=False)]
    d = d[open_rows(d)].copy()
    use_ll = not ('x' in d.columns and 'y' in d.columns) or pd.to_numeric(d['x'], errors='coerce').notna().sum() == 0
    cx, cy = ('lon', 'lat') if use_ll else ('x', 'y')
    for c in ['area', cx, cy]:
        d[c] = pd.to_numeric(d[c].astype(str).str.replace(',', '', regex=False).str.strip(), errors='coerce')
    d = d.dropna(subset=[cx, cy, 'area'])
    if use_ll:
        d = d[(d[cx] != 0) & (d[cy] != 0)]
    if d.empty:
        raise PrepError(f'{gu}: 영업 중이고 면적·좌표가 있는 행이 0개')
    xs, ys = d[cx].to_numpy(float), d[cy].to_numpy(float)
    c = crs or ('EPSG:4326' if use_ll else detect_crs(xs[(xs != 0) & (ys != 0)], ys[(xs != 0) & (ys != 0)]))
    if c != TM:
        print(f'  · {gu}: 좌표계 {c} → {TM} 변환', file=sys.stderr)
    tx, ty = to_tm(xs, ys, c)
    d['x'], d['y'] = tx, ty
    d['id'] = d['id'].astype(str).str.strip()
    dup = d['id'].duplicated()
    if dup.any():
        print(f'  · {gu}: 관리번호 중복 {int(dup.sum())}행은 첫 행만 쓴다', file=sys.stderr)
        d = d[~dup]
    d['gu'] = gu
    return d


def find_file(gu: str) -> tuple[str, bool] | None:
    """(경로, 주소로 거를지). 구 전용 파일을 먼저, 없으면 서울 전체 파일."""
    exact = os.path.join(RAW, f'일반음식점_{gu}.csv')
    if os.path.exists(exact):
        return exact, False
    files = sorted(glob.glob(os.path.join(RAW, '*.csv')) + glob.glob(os.path.join(RAW, '*.xlsx')))
    for f in files:
        if gu in os.path.basename(f):
            return f, False
    for f in files:
        b = os.path.basename(f)
        if '서울' in b or '전체' in b:
            return f, True
    return None


def resolve_point(p, frames: list[pd.DataFrame], what: str):
    """[경도, 위도] 또는 주소 문자열 → (x, y, [경도, 위도]). 주소는 인허가 파일에서 찾은 가게 좌표의 평균."""
    if isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p):
        x, y = TO_TM.transform(*p)
        return x, y, list(p)
    if isinstance(p, (list, tuple)):  # 주소 후보를 차례로
        last = None
        for q in p:
            try:
                return resolve_point(q, frames, what)
            except PrepError as e:
                last = e
        raise last or PrepError(f'{what}: 좌표 없음')
    if isinstance(p, str) and p.strip():
        key = re.sub(r'\s+', '', p)
        hits = []
        for d in frames:
            addr = (d.get('road', pd.Series('', index=d.index)).fillna('') + '|' +
                    d.get('jibun', pd.Series('', index=d.index)).fillna('')).str.replace(r'\s+', '', regex=True)
            hits.append(d[addr.str.contains(key, regex=False)])
        h = pd.concat(hits) if hits else pd.DataFrame()
        if h.empty:
            raise PrepError(f'{what}: 주소 "{p}"인 가게를 인허가 파일에서 못 찾음. [경도, 위도]로 넣어 주세요')
        x, y = float(h['x'].mean()), float(h['y'].mean())
        lon, lat = TO_LL.transform(x, y)
        print(f'  · {what}: 주소 "{p}" → 가게 {len(h)}곳 평균 ({lon:.6f}, {lat:.6f})', file=sys.stderr)
        return x, y, [round(lon, 6), round(lat, 6)]
    raise PrepError(f'{what}: 좌표 없음')


def build(areas: dict, crs: dict[str, str] | None = None):
    crs = crs or {}
    stores, resolved, frames, notes = [], {}, {}, {}
    for key, a in areas.items():
        if key.startswith('_'):
            continue
        got = []
        for g in a['gu']:
            if g not in frames:
                f = find_file(g)
                if not f:
                    continue
                print(f'[{key}] {g}: {os.path.relpath(f[0], ROOT)}' + (' (주소로 거름)' if f[1] else ''), file=sys.stderr)
                try:
                    frames[g] = load_gu(g, f[0], crs.get(g), addr_filter=f[1])
                except PrepError as e:
                    notes[key] = str(e)
                    print(f'[{key}] {g}: 실패 — {e}', file=sys.stderr)
                    continue
            got.append(g)
        if not got:
            notes.setdefault(key, f'인허가 파일 없음(data/raw/일반음식점_{"·".join(a["gu"])}.csv)')
            print(f'[{key}] 건너뜀: {notes[key]}', file=sys.stderr)
            continue
        fr = [frames[g] for g in got]
        try:
            cx, cy, center = resolve_point(a.get('center') or a.get('center_addr'), fr, f'{key} 중심')
            origins = []
            for o in a['origins'] or [{'id': key, 'name': a['name'], 'at': 'center'}]:
                if o.get('at') == 'center':
                    ox, oy, ll = cx, cy, center
                else:
                    ox, oy, ll = resolve_point(o.get('lonlat') or o.get('addr'), fr, f'{key} 출발 지점 {o["id"]}')
                origins.append({k: v for k, v in o.items() if k not in ('at', 'addr')} | {'lonlat': ll, 'x': ox, 'y': oy})
        except PrepError as e:
            notes[key] = str(e)
            print(f'[{key}] 건너뜀: {e}', file=sys.stderr)
            continue
        keep = {k: v for k, v in a.items() if not k.startswith('_') and k != 'center_addr'}
        resolved[key] = keep | {'center': center, 'cx': cx, 'cy': cy, 'origins': origins}
    seen = set()
    for g, d in frames.items():
        lon, lat = TO_LL.transform(d['x'].values, d['y'].values)
        road = d['road'].values if 'road' in d.columns else [None] * len(d)
        jibun = d['jibun'].values if 'jibun' in d.columns else [''] * len(d)
        name = d['name'].values if 'name' in d.columns else d['id'].values
        typ = d['type'].values if 'type' in d.columns else [''] * len(d)
        for i in range(len(d)):
            sid = d['id'].iat[i]
            if sid in seen:
                continue
            seen.add(sid)
            stores.append({
                'id': sid,
                'name': str(name[i]).strip(),
                'gu': g,
                'type': str(typ[i]).strip(),
                'addr': str(road[i] if isinstance(road[i], str) else jibun[i]).strip(),
                'area_m2': float(d['area'].iat[i]),
                'x': float(d['x'].iat[i]),
                'y': float(d['y'].iat[i]),
                'lon': round(float(lon[i]), 6),
                'lat': round(float(lat[i]), 6),
            })
    return stores, resolved, notes


def in_radius(stores: list[dict], a: dict, walk: float = 1.3) -> int:
    return sum(1 for s in stores if s['gu'] in a['gu']
               and np.hypot(s['x'] - a['cx'], s['y'] - a['cy']) * walk <= a['radius_m'])


def main(argv=None) -> int:
    global RAW
    ap = argparse.ArgumentParser()
    ap.add_argument('--crs', action='append', default=[], help='구=EPSG:번호 (좌표계 직접 지정)')
    ap.add_argument('--areas', default=os.path.join(ROOT, 'config', 'areas.json'))
    ap.add_argument('--out', default=OUT)
    ap.add_argument('--raw', default=RAW, help='인허가 파일 폴더(기본 data/raw)')
    args = ap.parse_args(argv)
    RAW = args.raw
    crs = dict(c.split('=', 1) for c in args.crs)
    areas = json.load(open(args.areas, encoding='utf-8'))
    stores, resolved, notes = build(areas, crs)
    if not resolved:
        print('만들 수 있는 지역이 없다. 기존 data/ 파일을 그대로 둔다', file=sys.stderr)
        return 1
    if 'ddp' in areas and 'ddp' not in resolved:
        print('DDP 지역을 만들지 못해 기존 data/ 파일을 그대로 둔다(시연 지역 보호)', file=sys.stderr)
        return 1
    bad = []
    for key, a in resolved.items():
        n = in_radius(stores, a)
        print(f'[{key}] 반경 {a["radius_m"]}m 안 가게 {n}곳, 출발 지점 {len(a["origins"])}곳')
        if n < 30:
            bad.append(f'{key}: 반경 안 가게 {n}곳 — 중심 좌표나 좌표계를 확인')
    if bad:
        print('\n'.join(bad), file=sys.stderr)
        print('기존 data/ 파일을 그대로 둔다', file=sys.stderr)
        return 1
    os.makedirs(args.out, exist_ok=True)
    for name, obj, kw in (('stores.json', stores, {}), ('areas.json', resolved, {'indent': 1})):
        tmp = os.path.join(args.out, name + '.tmp')
        json.dump(obj, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, **kw)
        os.replace(tmp, os.path.join(args.out, name))
    print(f'stores.json {len(stores)}곳' + ''.join(f'\n  (꺼진 지역 {k}: {v})' for k, v in notes.items()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
