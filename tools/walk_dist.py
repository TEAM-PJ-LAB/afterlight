"""출발 지점 → 가게 '실제 도보 거리'를 OpenStreetMap 도로망으로 미리 계산한다(노트북에서 한 번).

    pip install osmnx                       # 노트북에만. 라즈베리파이에는 필요 없다
    python tools/prep_stores.py             # 먼저 가게 목록
    python tools/walk_dist.py               # data/walk.json 생성 (도로망은 data/osm/에 보관해 다음엔 인터넷 없이)
    python tools/walk_dist.py --area ddp

거리 = 출발 지점 → 가장 가까운 길 위 점(직선) + 도로망 최단 경로 + 길 위 점 → 가게(직선).
허브는 data/walk.json이 있으면 이 거리로 자연 선택·보상·도보 시간을 계산하고, 없으면 직선 × 1.3을 쓴다.
후보 가게(반경 1.2km 안)를 고르는 기준은 PRD·예선과 같게 직선 × 1.3으로 둔다(DDP 1,896곳 유지).

출력 끝에 '도로망 거리 ÷ 직선거리' 분포를 찍는다. PRD의 도보 우회계수 1.3이 맞는지 보는 근거다.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
OSM = os.path.join(DATA, 'osm')
CUTOFF = 5000          # 이보다 먼 길은 찾지 않는다(반경 1.2km 지역에는 충분)


def lonlat_to_xy_m(lon, lat, lon0, lat0):
    """작은 지역용 평면 근사(m). 노드·가게 짝짓기에만 쓴다."""
    k = 111320.0
    return (np.asarray(lon) - lon0) * k * math.cos(math.radians(lat0)), (np.asarray(lat) - lat0) * 110540.0


def graph_for(area_key: str, a: dict, refresh: bool = False):
    import osmnx as ox
    os.makedirs(OSM, exist_ok=True)
    path = os.path.join(OSM, f'{area_key}_walk.graphml')
    if os.path.exists(path) and not refresh:
        return ox.load_graphml(path)
    lon, lat = a['center']
    ox.settings.requests_timeout = 180
    g = ox.graph_from_point((lat, lon), dist=a['radius_m'] + 700, network_type='walk', simplify=True)
    ox.save_graphml(g, path)
    return g


def near_nodes(node_xy, px, py, radius=80.0, k_min=1):
    """점에서 radius m 안의 노드들과 거리. 하나도 없으면 가장 가까운 k_min개.
    건물 안 통로처럼 한 노드만 잡으면 엉뚱하게 돌아가는 길이 나오므로, 근처 길 여러 개를 모두 후보로 둔다."""
    nx_, ny_ = node_xy
    d = np.hypot(nx_ - px, ny_ - py)
    idx = np.flatnonzero(d <= radius)
    if len(idx) < k_min:
        idx = np.argsort(d)[:k_min]
    return idx, d[idx]


def compute(area_key: str, a: dict, stores: list, walk: float = 1.3, refresh: bool = False) -> tuple[dict, dict]:
    import networkx as nx
    g = graph_for(area_key, a, refresh)
    g = g.to_undirected() if g.is_directed() else g             # 걷기는 양방향
    nodes = list(g.nodes)
    lon0, lat0 = a['center']
    nlon = np.array([g.nodes[n]['x'] for n in nodes]); nlat = np.array([g.nodes[n]['y'] for n in nodes])
    node_xy = lonlat_to_xy_m(nlon, nlat, lon0, lat0)

    st = [s for s in stores if s['gu'] in a['gu']]
    sx, sy = np.array([s['x'] for s in st]), np.array([s['y'] for s in st])
    keep = np.hypot(sx - a['cx'], sy - a['cy']) * walk <= a['radius_m']      # 허브와 같은 후보
    st = [s for s, k in zip(st, keep) if k]
    s_xy = lonlat_to_xy_m([s['lon'] for s in st], [s['lat'] for s in st], lon0, lat0)
    s_near = [near_nodes(node_xy, px, py, radius=60.0, k_min=3) for px, py in zip(*s_xy)]

    out, stats = {}, {}
    for o in a['origins']:
        ox_, oy_ = lonlat_to_xy_m([o['lonlat'][0]], [o['lonlat'][1]], lon0, lat0)
        cand, gaps = near_nodes(node_xy, ox_[0], oy_[0], radius=80.0, k_min=3)
        src = ('__origin__', o['id'])                               # 출발 지점 가상 노드 → 근처 길들(직선)
        g.add_node(src)
        for ci, gp in zip(cand, gaps):
            g.add_edge(src, nodes[ci], length=float(gp))
        lengths = nx.single_source_dijkstra_path_length(g, src, cutoff=CUTOFF, weight='length')
        g.remove_node(src)
        d, ratio = {}, []
        for s, (ids, gps) in zip(st, s_near):
            best = min((lengths[nodes[i]] + gp for i, gp in zip(ids, gps) if nodes[i] in lengths), default=None)
            if best is None:
                continue                                             # 도로망에서 닿지 않음 → 허브가 직선 × 1.3
            straight = math.hypot(s['x'] - o['x'], s['y'] - o['y'])
            m = max(float(best), straight)                           # 걷는 거리는 직선보다 짧을 수 없다
            d[s['id']] = math.ceil(m * 10) / 10                    # 0.1m 올림(직선보다 짧아지지 않게)
            if straight > 100:
                ratio.append(m / straight)
        out[o['id']] = d
        r = np.array(ratio)
        stats[o['id']] = {'stores': len(st), 'reached': len(d), 'ratio_median': float(np.median(r)),
                          'ratio_p10': float(np.percentile(r, 10)), 'ratio_p90': float(np.percentile(r, 90)),
                          'ratio_mean': float(r.mean())}
    return out, stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--area', action='append')
    ap.add_argument('--refresh', action='store_true', help='도로망을 다시 내려받는다')
    ap.add_argument('--data', default=DATA, help='areas.json·stores.json을 읽고 walk.json을 쓸 폴더(기본 data/). 도로망 보관은 늘 data/osm')
    args = ap.parse_args(argv)
    areas = json.load(open(os.path.join(args.data, 'areas.json'), encoding='utf-8'))
    stores = json.load(open(os.path.join(args.data, 'stores.json'), encoding='utf-8'))
    path = os.path.join(args.data, 'walk.json')
    walk = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
    for k, a in areas.items():
        if args.area and k not in args.area:
            continue
        print(f'[{k}] 도로망 준비…', flush=True)
        d, stats = compute(k, a, stores, refresh=args.refresh)
        walk[k] = d
        for o, s in stats.items():
            print(f'  {o}: 가게 {s["reached"]}/{s["stores"]}곳, 도로망 ÷ 직선 = 중앙 {s["ratio_median"]:.2f} '
                  f'(10%~90%: {s["ratio_p10"]:.2f}~{s["ratio_p90"]:.2f}, 평균 {s["ratio_mean"]:.2f}). PRD 가정 1.30')
    tmp = path + '.tmp'
    json.dump(walk, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, path)
    print(f'저장: {path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
