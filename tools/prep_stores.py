"""음식점 인허가 CSV → data/stores.json, config/areas.json → data/areas.json.

허브(라즈베리파이)에서는 좌표 변환 라이브러리 없이 돌도록, 변환은 여기서 한 번만 한다.
좌표는 sim2.py와 같은 EPSG:5174(m) 평면 좌표로 저장하고, 지도용 경도·위도를 함께 둔다.

    python tools/prep_stores.py            # data/raw/일반음식점_<구>.csv 를 읽는다
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
import pandas as pd
from pyproj import Transformer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, 'data', 'raw')
OUT = os.path.join(ROOT, 'data')
TO_TM = Transformer.from_crs('EPSG:4326', 'EPSG:5174', always_xy=True)
TO_LL = Transformer.from_crs('EPSG:5174', 'EPSG:4326', always_xy=True)


def load_gu(gu: str) -> pd.DataFrame:
    """sim2.py와 같은 거름: 영업상태코드 01, 면적·좌표가 숫자인 행만, 파일 안 순서 유지."""
    d = pd.read_csv(os.path.join(RAW, f'일반음식점_{gu}.csv'), encoding='cp949', dtype=str)
    d = d[d['영업상태코드'] == '01'].copy()
    for c in ['시설총규모', '좌표정보(X)', '좌표정보(Y)']:
        d[c] = pd.to_numeric(d[c], errors='coerce')
    d = d.dropna(subset=['좌표정보(X)', '좌표정보(Y)', '시설총규모'])
    d['gu'] = gu
    return d


def main() -> int:
    areas = json.load(open(os.path.join(ROOT, 'config', 'areas.json'), encoding='utf-8'))
    stores, resolved = [], {}
    seen = set()
    for key, a in areas.items():
        if key.startswith('_'):
            continue
        files = [g for g in a['gu'] if os.path.exists(os.path.join(RAW, f'일반음식점_{g}.csv'))]
        if not files or not a.get('center'):
            print(f'[{key}] 건너뜀: 데이터 또는 중심 좌표 없음', file=sys.stderr)
            continue
        cx, cy = TO_TM.transform(*a['center'])
        origins = []
        for o in a['origins']:
            ox, oy = TO_TM.transform(*o['lonlat'])
            origins.append({**o, 'x': ox, 'y': oy})
        resolved[key] = {k: v for k, v in a.items() if not k.startswith('_')} | {'cx': cx, 'cy': cy, 'origins': origins}
        for g in files:
            if g in seen:
                continue
            seen.add(g)
            d = load_gu(g)
            lon, lat = TO_LL.transform(d['좌표정보(X)'].values, d['좌표정보(Y)'].values)
            road, jibun = d['도로명주소'].values, d['지번주소'].values
            for i in range(len(d)):
                stores.append({
                    'id': d['관리번호'].iat[i].strip(),
                    'name': str(d['사업장명'].iat[i]).strip(),
                    'gu': g,
                    'type': str(d['업태구분명'].iat[i]).strip(),
                    'addr': str(road[i] if isinstance(road[i], str) else jibun[i]).strip(),
                    'area_m2': float(d['시설총규모'].iat[i]),
                    'x': float(d['좌표정보(X)'].iat[i]),
                    'y': float(d['좌표정보(Y)'].iat[i]),
                    'lon': round(float(lon[i]), 6),
                    'lat': round(float(lat[i]), 6),
                })
    ids = [s['id'] for s in stores]
    assert len(ids) == len(set(ids)), '관리번호 중복'
    json.dump(stores, open(os.path.join(OUT, 'stores.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    json.dump(resolved, open(os.path.join(OUT, 'areas.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    for key, a in resolved.items():
        n = sum(1 for s in stores if s['gu'] in a['gu']
                and np.hypot(s['x'] - a['cx'], s['y'] - a['cy']) * 1.3 <= a['radius_m'])
        print(f'[{key}] 반경 {a["radius_m"]}m 안 가게 {n}곳')
    print(f'stores.json {len(stores)}곳')
    return 0


if __name__ == '__main__':
    sys.exit(main())
