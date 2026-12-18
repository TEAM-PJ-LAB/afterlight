"""AFTERLIGHT 가상 시연 페이지를 만든다: 저장소의 허브 코드·화면·데이터로 demo/dist/(올릴 파일 전부)를 만든다.

    python demo/build.py                  # 만들기
    python demo/build.py --check          # 만들고, 같은 S2 시나리오를 이 파이썬과 Pyodide(Node)에서 돌려 결과를 대조
    python demo/build.py --refresh-data   # demo/data/의 녹화 인구·도로선을 data/afterlight.db·data/osm에서 다시 뽑기

허브 코드(afterlight/)는 고치지 않고 그대로 묶는다. 화면 5개는 통신 부품(vnet.js) 한 줄과 경로만 바꿔 복사한다.
받은 파일(Pyodide 배포판, fastapi·starlette·segno 휠)은 임시 폴더에서 쓰고 끝나면 지운다.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

DEMO = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(DEMO)
DIST = os.path.join(DEMO, 'dist')
PYODIDE = '0.27.7'                      # web/index.html의 CDN 주소와 같아야 한다
PYODIDE_URL = f'https://github.com/pyodide/pyodide/releases/download/{PYODIDE}/pyodide-{PYODIDE}.tar.bz2'
WHEELS = ['fastapi==0.115.12', 'starlette==0.46.2', 'segno==1.6.6']   # Pyodide 0.27.7의 pydantic 2.10·anyio 4.9와 맞는 판
PACKAGES = ['numpy', 'sqlite3', 'pydantic', 'anyio', 'sniffio', 'idna', 'typing-extensions', 'annotated-types', 'ssl']
POP_WINDOW = ('2026-12-18 14:00', '2026-12-19 03:00')   # 녹화 재생(12/18 19:00부터)과 그 앞 3시간 그래프
WALK = 1.3                              # Settings.walk: hub._load_areas와 같은 거르기
NOTICE = f"""이 폴더의 파일은 Pyodide {PYODIDE} 배포판에서 꺼내 base64로 바꾼 것이다(내용은 그대로, 패키지는 잠금 파일의 sha256과 대조).
원본: {PYODIDE_URL}
소스: https://github.com/pyodide/pyodide/tree/{PYODIDE}

- Pyodide (pyodide.asm.wasm, python_stdlib.zip): Mozilla Public License 2.0
- CPython 3.12 표준 라이브러리: Python Software Foundation License 2.0
- numpy 2.0.2: BSD-3-Clause
- pydantic 2.10.5, pydantic-core 2.27.2, anyio 4.9.0, annotated-types 0.6.0: MIT
- sniffio 1.3.1: MIT 또는 Apache-2.0
- idna 3.7: BSD-3-Clause
- typing_extensions 4.11.0: Python Software Foundation License 2.0
- sqlite3 (SQLite): Public Domain
- openssl 1.1.1w: OpenSSL License / SSLeay License
각 패키지의 라이선스 전문은 해당 휠(.whl) 안의 dist-info에 들어 있다.
"""
dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':'))


def read(p):
    with open(p, encoding='utf-8') as f:
        return f.read()


def write(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as f:
        f.write(text)


def refresh_data():
    """녹화 인구(data/afterlight.db)와 OSM 도보망(data/osm/ddp_walk.graphml)에서 demo/data/를 다시 만든다."""
    import xml.etree.ElementTree as ET
    areas = json.loads(read(f'{ROOT}/data/areas.json'))
    con = sqlite3.connect(f'file:{ROOT}/data/afterlight.db?mode=ro', uri=True)
    places = {p for a in areas.values() for p in a['places']}
    ev = {a['event_place'] for a in areas.values()}
    pop = [[p, t, ts, lo, hi, cg, f if p in ev else '[]'] for p, t, ts, lo, hi, cg, f in con.execute(
        'SELECT place, ppltn_time, ts, pmin, pmax, congest, fcst FROM population WHERE ppltn_time BETWEEN ? AND ? '
        'ORDER BY place, ppltn_time', POP_WINDOW) if p in places]
    write(f'{DEMO}/data/population.json', dump(pop))
    ns = '{http://graphml.graphdrawing.org/xmlns}'
    root = ET.parse(f'{ROOT}/data/osm/ddp_walk.graphml').getroot()
    key = {k.get('attr.name') + ':' + k.get('for'): k.get('id') for k in root.iter(ns + 'key')}
    g = root.find(ns + 'graph')
    xy = {}
    for n in g.iter(ns + 'node'):
        d = {e.get('key'): e.text for e in n.iter(ns + 'data')}
        xy[n.get('id')] = (float(d[key['x:node']]), float(d[key['y:node']]))
    cx, cy = areas['ddp']['center']
    near = lambda p: math.hypot((p[0] - cx) * 88200, (p[1] - cy) * 110540) < 1500
    seen, lines = set(), []
    for e in g.iter(ns + 'edge'):
        u, v = e.get('source'), e.get('target')
        if (v, u) in seen or (u, v) in seen:
            continue
        seen.add((u, v))
        d = {x.get('key'): x.text for x in e.iter(ns + 'data')}
        geo = d.get(key['geometry:edge'])
        pts = [tuple(map(float, q.split())) for q in geo[geo.index('(') + 1:-1].split(',')] if geo else [xy[u], xy[v]]
        if not any(near(p) for p in pts):
            continue
        hw = d.get(key['highway:edge'], '')
        w = 2 if any(h in hw for h in ('primary', 'secondary', 'trunk')) else 1
        lines.append([w] + [c for p in pts for c in (round(p[1], 5), round(p[0], 5))])
    write(f'{DEMO}/data/streets.json', dump(lines))
    print(f'demo/data: 녹화 인구 {len(pop)}건, 도로선 {len(lines)}개')


def app_bundle() -> dict:
    """afterlight 원본 코드 + 시연 다리(bridge.py) + 허브와 같은 규칙으로 거른 DDP 가게·도보 거리."""
    files = {f'app/afterlight/{f}': read(f'{ROOT}/afterlight/{f}')
             for f in sorted(os.listdir(f'{ROOT}/afterlight')) if f.endswith('.py')}
    files['vpi/bridge.py'] = read(f'{DEMO}/web/bridge.py')
    files['app/afterlight/web/style.css'] = read(f'{ROOT}/afterlight/web/style.css')   # StaticFiles 폴더가 있어야 앱이 켜진다
    areas = json.loads(read(f'{ROOT}/data/areas.json'))
    stores = json.loads(read(f'{ROOT}/data/stores.json'))
    keep = [s for a in areas.values() for s in stores
            if s['gu'] in a['gu'] and math.hypot(s['x'] - a['cx'], s['y'] - a['cy']) * WALK <= a['radius_m']]
    ids = {s['id'] for s in keep}
    walk = json.loads(read(f'{ROOT}/data/walk.json'))
    walk = {k: {o: {i: d for i, d in v.items() if i in ids} for o, v in w.items()} for k, w in walk.items()}
    files.update({'app/data/areas.json': dump(areas), 'app/data/stores.json': dump(keep), 'app/data/walk.json': dump(walk)})
    return files


def lib_bundle(tmp) -> dict:
    """fastapi·starlette·segno(순수 파이썬)를 PyPI에서 받아 .py와 라이선스만 묶는다."""
    wd = os.path.join(tmp, 'wheels')
    subprocess.run([sys.executable, '-m', 'pip', 'download', '-q', '--no-deps', '-d', wd, *WHEELS], check=True)
    files = {}
    for whl in sorted(os.listdir(wd)):
        z = zipfile.ZipFile(os.path.join(wd, whl))
        for n in z.namelist():
            if n.endswith('.py') and '.dist-info/' not in n:
                files['lib/' + n] = z.read(n).decode('utf-8')
            elif '.dist-info/' in n and 'LICENSE' in n.upper():   # BSD·MIT: 소스 배포에 저작권 고지를 함께
                files['lib/_licenses/' + n.split('/')[0] + '/' + n.rsplit('/', 1)[1]] = z.read(n).decode('utf-8')
    return files


def pages():
    """라즈베리파이 화면 5개(상황판·손님·사장님·단말 설정·추천 지도)를 시연용으로 복사: vnet.js를 맨 앞에 끼우고 경로만 바꾼다. 화면 코드는 그대로."""
    web = f'{ROOT}/afterlight/web'
    for name in ('board.html', 'citizen.html', 'owner.html', 'setup.html', 'map.html'):
        h = read(f'{web}/{name}')
        h = h.replace('<meta charset="utf-8">', '<meta charset="utf-8">\n<script src="vnet.js"></script>', 1)
        h = h.replace('/static/vendor/', 'vendor/').replace('/static/style.css', 'style.css')
        if name in ('board.html', 'setup.html', 'map.html'):   # 바탕 지도 타일(외부 이미지) 대신 같은 OSM 도보망 선, 핀은 SVG
            h = h.replace('<script src="vendor/leaflet/leaflet.js"></script>',
                          '<script src="vendor/leaflet/leaflet.js"></script>\n<script src="streets.js"></script>', 1)
        if name == 'owner.html':        # 사장님 화면 주소 /o/<토큰> → owner.html?t=<토큰>
            h = h.replace("const TOKEN = location.pathname.split('/').pop();",
                          "const TOKEN = new URLSearchParams(location.search).get('t') || location.pathname.split('/').pop();", 1)
            assert "get('t')" in h, 'owner.html의 TOKEN 줄이 바뀌었다: build.py를 맞출 것'
        assert 'vnet.js' in h and '/static/' not in h and ('tileLayer' not in h or 'streets.js' in h), name
        # map.html은 areamap.html로: 공개 주소의 /map(고정 링크 map/ → 현장 허브)과 이름이 겹치지 않게
        write(f'{DIST}/' + ('areamap.html' if name == 'map.html' else name), h)
    shutil.copy(f'{web}/style.css', DIST)
    os.makedirs(f'{DIST}/vendor/leaflet', exist_ok=True)
    for f in ('leaflet.js', 'leaflet.css'):
        shutil.copy(f'{web}/vendor/leaflet/{f}', f'{DIST}/vendor/leaflet/{f}')
    shutil.copy(f'{web}/vendor/leaflet/LICENSE', f'{DIST}/vendor/leaflet/LICENSE.txt')


def pyodide_files(tmp, src='', keep='') -> str:
    """Pyodide 배포판에서 필요한 파일만 꺼낸다(sha256을 잠금 파일과 대조). 꺼낸 폴더를 돌려준다."""
    out = src or os.path.join(tmp, 'pyodide')
    if not src:
        os.makedirs(out)
    pre = ('pyodide.', 'pyodide-lock.json', 'python_stdlib.zip', 'numpy-', 'sqlite3-', 'pydantic-', 'pydantic_core-',
           'typing_extensions-', 'annotated_types-', 'anyio-', 'sniffio-', 'idna-', 'ssl-', 'openssl-')
    if not src:
        print(f'Pyodide {PYODIDE} 배포판 받는 중(약 390MB, 필요한 파일만 꺼냄)…', flush=True)
        with urllib.request.urlopen(PYODIDE_URL) as r, tarfile.open(fileobj=r, mode='r|bz2') as t:
            for m in t:
                name = m.name.split('/', 1)[-1]
                if m.isfile() and '/' not in name and name.startswith(pre) and not name.endswith(('.metadata', '.tar', '.map', '.d.ts')):
                    with open(os.path.join(out, name), 'wb') as f:
                        f.write(t.extractfile(m).read())
        if keep:
            shutil.copytree(out, keep, dirs_exist_ok=True)
    lock = json.loads(read(f'{out}/pyodide-lock.json'))
    assert lock['info']['version'] == PYODIDE, lock['info']['version']
    P, need = lock['packages'], set()

    def add(n):
        n = n.lower().replace('_', '-')
        if n not in need:
            need.add(n)
            for d in P[n]['depends']:
                add(d)
    for n in PACKAGES:
        add(n)
    for n in need:
        f = os.path.join(out, P[n]['file_name'])
        assert hashlib.sha256(open(f, 'rb').read()).hexdigest() == P[n]['sha256'], f'sha256 다름: {f}'
    return out, ['pyodide.asm.wasm', 'python_stdlib.zip'] + sorted(P[n]['file_name'] for n in need)


def check(tmp, pyo_dir):
    """같은 S2 시나리오를 이 파이썬(스레드 있는 실제 서버와 같은 길)과 Pyodide(Node)에서 돌려 결과를 대조한다."""
    import asyncio
    root = os.path.join(tmp, 'native')
    os.environ['AL_ROOT'] = root
    sys.path[:0] = [f'{DEMO}/web', f'{DEMO}/check']
    import bridge
    import scenario
    bridge.ROOT = root
    bridge.install(read(f'{DIST}/app.json'))

    async def native():
        pi = bridge.VirtualPi(scenario.ADMIN, 'check-session-key', 'https://demo.afterlight', browser=False)
        await pi.boot(read(f'{DIST}/population.json'))
        r = await scenario.run(pi)
        await pi.shutdown()
        return r
    a = asyncio.run(native())
    js = subprocess.run(['node', f'{DEMO}/check/pyodide_run.js', pyo_dir, DIST, f'{DEMO}/web/bridge.py', f'{DEMO}/check/scenario.py'],
                        capture_output=True, text=True)
    if js.returncode:
        sys.exit('Pyodide 실행 실패:\n' + js.stderr[-3000:])
    b = json.loads(js.stdout.strip().splitlines()[-1])

    def norm(x):        # JSON 숫자 표기(1.0/1)와 단말 반영 시각은 비교에서 뺀다
        if isinstance(x, dict):
            return {k: norm(v) for k, v in x.items() if k != 'applied_at'}
        if isinstance(x, (list, tuple)):      # 네이티브는 튜플, Pyodide 결과는 JSON 배열
            return [norm(v) for v in x]
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x
    same = norm(a) == norm(b)
    print(json.dumps(a, ensure_ascii=False))
    print('대조:', '같음' if same else '다름')
    w, k = a['wave'], a['kpi']
    print(f"S2: 가게 {len(a['pick'])}곳 등록 · 배정 {sum(p for _, p in w['alloc'])}팀/{len(w['alloc'])}곳 · 1순위 {a['first_distinct']}명 모두 다름 · "
          f"지급 {len(a['paid'])}건 {k['reward_paid']:,.0f}원 · 예측 이탈 {w['loss_none']:.2f}→{w['loss_with']:.2f}팀 · "
          f"보상 1원당 {k['sales_per_won']:.2f}원(모델 추정)")
    if not same:
        for key in sorted(set(a) | set(b)):
            if norm(a.get(key)) != norm(b.get(key)):
                print(f'  다른 곳 {key}:\n    네이티브 {json.dumps(a.get(key), ensure_ascii=False)[-500:]}\n    Pyodide  {json.dumps(b.get(key), ensure_ascii=False)[-500:]}')
        sys.exit('네이티브와 Pyodide 결과가 다르다')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--check', action='store_true', help='네이티브·Pyodide 결과 대조(fastapi·numpy와 node 필요)')
    ap.add_argument('--refresh-data', action='store_true', help='demo/data를 data/afterlight.db·data/osm에서 다시 뽑기')
    ap.add_argument('--pyo-from', default='', help='이미 꺼낸 Pyodide 폴더(배포판을 다시 받지 않음, 잠금 파일 sha256은 다시 대조)')
    ap.add_argument('--pyo-keep', default='', help='꺼낸 Pyodide 파일을 이 폴더에 남긴다(다음 --pyo-from용)')
    a = ap.parse_args()
    if a.refresh_data:
        refresh_data()
    shutil.rmtree(DIST, ignore_errors=True)
    os.makedirs(DIST)
    tmp = tempfile.mkdtemp(prefix='afterlight-demo-')
    try:
        write(f'{DIST}/app.json', dump({'files': app_bundle()}))
        write(f'{DIST}/libs.json', dump({'files': lib_bundle(tmp)}))
        shutil.copy(f'{DEMO}/data/population.json', DIST)
        shutil.copy(f'{DEMO}/data/streets.json', DIST)
        for f in ('index.html', 'vnet.js', 'streets.js', 'portal.html', 'live.json'):
            shutil.copy(f'{DEMO}/web/{f}', DIST)
        for f in ('map', 'go'):        # 고정 링크 → 현장 허브(라즈베리파이 터널). 주소는 live.json
            os.makedirs(f'{DIST}/{f}')
            shutil.copy(f'{DEMO}/web/live/{f}.html', f'{DIST}/{f}/index.html')
        assert f'/pyodide/v{PYODIDE}/' in read(f'{DEMO}/web/index.html'), 'index.html의 Pyodide 판이 build.py와 다르다'
        pages()
        pyo, names = pyodide_files(tmp, a.pyo_from, a.pyo_keep)
        os.makedirs(f'{DIST}/pyo')
        shutil.copy(f'{pyo}/pyodide-lock.json', f'{DIST}/pyo/')
        for n in names:       # 아티팩트 페이지는 외부 fetch가 막혀 있어 Pyodide가 받는 파일을 자기 파일(base64 텍스트)로 둔다
            with open(f'{pyo}/{n}', 'rb') as f:
                write(f'{DIST}/pyo/{n}.txt', base64.b64encode(f.read()).decode())
        write(f'{DIST}/pyo/NOTICE.txt', NOTICE)
        # 상황판 QR(공개 주소/c?o=…)을 폰으로 찍으면 정적 호스팅에는 /c가 없으니 시연 첫 화면으로 돌린다
        write(f'{DIST}/c/index.html', '<!DOCTYPE html>\n<meta charset="utf-8">\n<title>AFTERLIGHT 가상 시연</title>\n'
              '<meta http-equiv="refresh" content="0; url=../">\n<a href="../">AFTERLIGHT 가상 시연 열기</a>\n')
        write(f'{DIST}/.nojekyll', '')     # GitHub Pages: Jekyll 처리 없이 파일 그대로
        size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(DIST) for f in fs)
        n = sum(len(fs) for _, _, fs in os.walk(DIST))
        print(f'demo/dist: 파일 {n}개, {size / 1e6:.1f}MB')
        if a.check:
            check(tmp, pyo)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
