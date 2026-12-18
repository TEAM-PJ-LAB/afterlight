"""받은 데이터를 한 번에 넣는다: data/inbox/에 받은 파일을 그대로 두고 이 명령 하나.

    python tools/load_data.py              # 1) 시험: 무엇이 들어올지 보고 점검까지(실제 데이터는 그대로)
    python tools/load_data.py --apply      # 2) 반영: 지금 데이터를 data/backup/<시각>/에 보관한 뒤 바꾼다
    python tools/load_data.py --restore    # 되돌리기: 마지막 보관본으로(가게 목록·거리·영업 비율·인허가 파일)
    python tools/load_data.py 받은폴더 --apply   # inbox 대신 다른 폴더(또는 파일 하나)

파일 종류는 이름이 아니라 내용으로 가린다(폴더 안 하위 폴더, zip·gz 안도 본다).
- 음식점 인허가(OA-16094): 관리번호 열이 있는 csv·xlsx → 가게 목록(stores.json·areas.json)을 새로 만든다.
  주소를 보고 어느 구 파일인지 정한다. 같은 구의 예전 파일은 보관함으로 옮긴다.
- 실시간 인구 녹화(수집기·OA-21778/21285): json·jsonl·xml·AREA_NM 열이 있는 csv → DB에 더한다(같은 값은 한 번만).
- 상권 추정매출(OA-15572): 시간대 21~24 매출 열이 있는 csv → 밤 영업 비율(night_open.json).
가게 목록이 바뀌면 도보 거리(walk.json)도 다시 계산한다(osmnx가 있을 때. 없으면 새 가게만 직선 × 1.3).

시험·반영 모두 임시 폴더에서 먼저 다 만들어 tools/check_data.py로 점검한다. 반영은 그다음에만 한다.
반영 뒤에는 허브 서버를 다시 켜야 새 가게 목록을 읽는다(인구 녹화만 넣었으면 다시 켤 필요 없다).
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
DATA = os.path.join(ROOT, 'data')
INBOX = os.path.join(DATA, 'inbox')
BACKUP = os.path.join(DATA, 'backup')
BUILT = ('stores.json', 'areas.json', 'walk.json', 'night_open.json')   # 가게 목록에서 만들어지는 파일
POP_EXT = ('.json', '.jsonl', '.ndjson', '.txt', '.xml')
TABLE_EXT = ('.csv', '.xlsx', '.xls')


# ---------- 파일 가리기 ----------
def _decode(b: bytes) -> str:
    for enc in ('utf-8-sig', 'cp949', 'euc-kr'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode('utf-8', errors='replace')


def _header(path: str) -> list[str]:
    if path.lower().endswith(('.xlsx', '.xls')):
        import pandas as pd
        return [str(c) for c in pd.read_excel(path, nrows=0).columns]
    with open(path, 'rb') as f:
        head = _decode(f.read(64 * 1024)).splitlines()
    import csv
    return next(csv.reader(head[:1]), []) if head else []


def _norm(c: str) -> str:
    return ''.join(str(c).split()).lower().lstrip('\ufeff')


WHY: dict[str, str] = {}                              # kind_of가 unknown으로 본 이유


def peek(path: str, n: int = 3) -> list[str]:
    """모르는 파일의 앞줄(열 이름 + 값 n줄). 어떤 형식인지 사람이 보고 판단하게."""
    if path.lower().endswith(('.xlsx', '.xls', '.zip', '.gz')):
        return []
    try:
        with open(path, 'rb') as f:
            lines = _decode(f.read(16 * 1024)).splitlines()
    except OSError:
        return []
    return [ln[:160] for ln in lines if ln.strip()][:n + 1]


def kind_of(path: str) -> str:
    """'license' | 'sales' | 'population' | 'unknown'"""
    low = path.lower()
    if low.endswith(POP_EXT):
        return 'population'
    if not low.endswith(TABLE_EXT):
        return 'unknown'
    try:
        cols = {_norm(c) for c in _header(path)}
    except ImportError:
        WHY[path] = '엑셀을 읽을 openpyxl이 없다. 엑셀에서 "CSV UTF-8"로 저장해 넣는다'
        return 'unknown'
    except Exception as e:  # noqa: BLE001
        WHY[path] = f'열 이름을 못 읽음: {e}'
        return 'unknown'
    if cols & {'관리번호', 'mgtno', 'mng_no'}:
        return 'license'
    if any(('21~24' in c or '21_24' in c) and ('매출' in c or 'selng' in c) for c in cols):
        return 'sales'
    if cols & {'area_nm', '장소명', 'area_ppltn_min'}:
        return 'population'
    return 'unknown'


def unpack(src: str, into: str) -> list[str]:
    """폴더·파일 하나·zip·gz를 펼쳐 일반 파일 목록으로. 펼친 것은 into 아래에 둔다."""
    out = []
    files = [src] if os.path.isfile(src) else sorted(
        os.path.join(r, f) for r, _d, fs in os.walk(src) for f in fs if not f.startswith('.'))
    for fp in files:
        low = fp.lower()
        if low.endswith('.zip'):
            d = os.path.join(into, f'zip{len(out)}_' + os.path.basename(fp)[:-4])
            try:
                with zipfile.ZipFile(fp) as z:
                    for n in z.namelist():
                        if n.endswith('/') or n.startswith('__MACOSX') or os.path.basename(n).startswith('.'):
                            continue
                        name = n
                        try:                                   # 윈도우에서 만든 zip의 한글 이름(cp949)
                            name = n.encode('cp437').decode('cp949')
                        except (UnicodeEncodeError, UnicodeDecodeError):
                            pass
                        dst = os.path.join(d, os.path.normpath(name).lstrip(os.sep).replace('..', '_'))
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        with open(dst, 'wb') as f:
                            f.write(z.read(n))
            except zipfile.BadZipFile as e:
                print(f'  ✗ 못 연 zip: {fp} ({e})')
                continue
            out += unpack(d, into)
        elif low.endswith('.gz'):
            dst = os.path.join(into, f'gz{len(out)}_' + os.path.basename(fp)[:-3])
            try:
                with open(dst, 'wb') as f:
                    f.write(gzip.decompress(open(fp, 'rb').read()))
            except OSError as e:
                print(f'  ✗ 못 푼 gz: {fp} ({e})')
                continue
            out.append(dst)
        else:
            out.append(fp)
    return out


def license_gu(path: str, gus: list[str]) -> list[str]:
    """인허가 파일이 어느 구 것인지: 주소 열에서 설정된 구 이름이 나오는 비율로."""
    sys.path.insert(0, os.path.join(ROOT, 'tools'))
    import prep_stores
    d = prep_stores.standardize(prep_stores.read_table(path))
    addr = (d.get('road', '').fillna('') if 'road' in d else '') + ' ' + (d.get('jibun', '').fillna('') if 'jibun' in d else '')
    addr = addr if hasattr(addr, 'str') else None
    if addr is None or len(d) == 0:
        return []
    n = len(d)
    hit = {g: int(addr.str.contains(' ' + g + ' ', regex=False).sum() + addr.str.startswith(g + ' ').sum()) for g in gus}
    return [g for g, k in hit.items() if k >= max(1, 0.02 * n)]


# ---------- 단계 ----------
def run(cmd: list[str], env: dict | None = None) -> tuple[int, str]:
    p = subprocess.run(cmd, cwd=ROOT, env=(os.environ | env) if env else None, capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def indent(text: str, pre: str = '    ') -> str:
    return '\n'.join(pre + line for line in text.splitlines())


def db_copy(src: str, dst: str) -> None:
    """서버가 켜져 있어도 일관된 DB 복사본(sqlite 백업)."""
    s = sqlite3.connect(src)
    d = sqlite3.connect(dst)
    with d:
        s.backup(d)
    s.close(); d.close()


def registered_missing(db: str, stores_json: str, areas_json: str) -> list[tuple[str, str]]:
    """DB에 등록된 참여 가게 중 새 가게 목록(반경 안)에 없는 것: (id, 이름)."""
    import math
    if not os.path.exists(db):
        return []
    stores = json.load(open(stores_json, encoding='utf-8'))
    areas = json.load(open(areas_json, encoding='utf-8'))
    from afterlight.config import Settings
    walk = Settings().walk
    inside = {k: {s['id'] for s in stores if s['gu'] in a['gu']
                  and math.hypot(s['x'] - a['cx'], s['y'] - a['cy']) * walk <= a['radius_m']} for k, a in areas.items()}
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute('SELECT id, area, display_name FROM stores WHERE total_tables IS NOT NULL').fetchall()
    except sqlite3.Error:
        return []
    finally:
        pass
    old = {s['id']: s['name'] for s in json.load(open(os.path.join(DATA, 'stores.json'), encoding='utf-8'))} \
        if os.path.exists(os.path.join(DATA, 'stores.json')) else {}
    out = [(r['id'], r['display_name'] or old.get(r['id'], r['id'])) for r in rows
           if r['id'] not in inside.get(r['area'], set())]
    con.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='받은 데이터를 한 번에 넣는다(기본은 시험)')
    ap.add_argument('src', nargs='?', default=INBOX, help='받은 폴더나 파일(기본 data/inbox)')
    ap.add_argument('--apply', action='store_true', help='점검을 통과하면 실제로 반영')
    ap.add_argument('--force', action='store_true', help='점검에 ✗가 있어도 반영(권하지 않음)')
    ap.add_argument('--restore', nargs='?', const='latest', help='보관본으로 되돌리기(기본: 마지막)')
    ap.add_argument('--crs', action='append', default=[], help='prep_stores.py에 넘김: 구=EPSG:번호')
    ap.add_argument('--people', type=int, help='점검 시험 회차의 퇴장 인원')
    ap.add_argument('--no-walk', action='store_true', help='도보 거리를 다시 계산하지 않는다')
    ap.add_argument('--replace', action='store_true', help='인구 녹화: DB에 이미 있는 장소·시각도 파일 값으로 바꾼다')
    args = ap.parse_args(argv)
    if args.restore:
        return restore(args.restore)

    from afterlight.config import Settings
    cfg = Settings()
    py = sys.executable
    src = os.path.abspath(args.src)
    if not os.path.exists(src) or (os.path.isdir(src) and not any(
            not f.startswith('.') for _r, _d, fs in os.walk(src) for f in fs)):
        print(f'받은 파일이 없다: {src}\n받은 파일을 data/inbox/에 그대로 넣고 다시 실행한다.')
        return 1
    os.makedirs(DATA, exist_ok=True)
    work = tempfile.mkdtemp(prefix='.load_', dir=DATA)        # 같은 디스크(옮기기 빠름), 출력 경로도 짧게
    try:
        return _main(args, cfg, py, src, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _main(args, cfg, py: str, src: str, work: str) -> int:
    conf = json.load(open(os.path.join(ROOT, 'config', 'areas.json'), encoding='utf-8'))
    gus = sorted({g for k, a in conf.items() if not k.startswith('_') for g in a['gu']})
    files = unpack(src, os.path.join(work, 'unpacked'))

    print(f'[받은 파일] {src}')
    lic, sales, pop, unknown = {}, [], [], []
    for fp in files:
        k = kind_of(fp)
        show = os.path.relpath(fp, work) if fp.startswith(work) else os.path.relpath(fp, os.path.dirname(src))
        if k == 'license':
            try:
                got = license_gu(fp, gus)
            except Exception as e:  # noqa: BLE001
                print(f'  ✗ 인허가 파일을 못 읽음: {show} ({e})'); continue
            if not got:
                print(f'  ! 인허가 파일이지만 설정된 구({"·".join(gus)}) 주소가 없음: {show} → 건너뜀'); continue
            print(f'  · 음식점 인허가 ({"·".join(got)}): {show}')
            lic[fp] = got
        elif k == 'sales':
            print(f'  · 상권 추정매출(밤 영업 비율): {show}'); sales.append(fp)
        elif k == 'population':
            pop.append(fp)
        else:
            unknown.append((show, fp))
    if pop:
        print(f'  · 실시간 인구 녹화: 파일 {len(pop)}개')
    for u, fp in unknown[:10]:
        print(f'  ? 무슨 파일인지 모름(건너뜀): {u}' + (f' ({WHY[fp]})' if fp in WHY else ''))
        for ln in peek(fp):
            print(f'      | {ln}')
    if unknown:
        print('    아는 형식: 음식점 인허가(관리번호 열), 상권 추정매출(21~24시 매출 열), '
              '실시간 도시데이터 녹화(AREA_NM·PPLTN_TIME·AREA_PPLTN_MIN). 생활인구 집계 파일은 아직 못 넣는다')
    if not (lic or sales or pop):
        print('넣을 수 있는 파일이 없다.')
        return 1

    # 임시 data 폴더: 지금 데이터를 복사해 두고 그 위에 새로 만든다
    wdata = os.path.join(work, 'data')
    os.makedirs(os.path.join(wdata, 'raw'))
    for f in BUILT:
        if os.path.exists(os.path.join(DATA, f)):
            shutil.copy2(os.path.join(DATA, f), os.path.join(wdata, f))
    raw_now = [f for f in sorted(os.listdir(os.path.join(DATA, 'raw'))) if not f.startswith('.')] \
        if os.path.isdir(os.path.join(DATA, 'raw')) else []
    replaced = []                                    # 새 파일로 대신할 예전 인허가 파일
    new_raw = {}                                     # 새 이름 → 받은 파일
    for fp, got in lic.items():
        ext = os.path.splitext(fp)[1].lower()
        name = f'일반음식점_{got[0]}{ext}' if len(got) == 1 else f'서울_전체_{os.path.basename(fp)}'
        new_raw[name] = fp
        for f in raw_now:                            # 같은 구(또는 서울 전체) 예전 파일
            if (len(got) == 1 and got[0] in f) or (len(got) > 1 and ('서울' in f or '전체' in f)):
                replaced.append(f)
    for f in raw_now:
        if f not in replaced:
            shutil.copy2(os.path.join(DATA, 'raw', f), os.path.join(wdata, 'raw', f))
    for name, fp in new_raw.items():
        shutil.copy2(fp, os.path.join(wdata, 'raw', name))
    wdb = os.path.join(work, 'afterlight.db')
    if os.path.exists(cfg.db_path):
        db_copy(cfg.db_path, wdb)

    bad = 0
    stores_changed = False
    if lic:
        print('\n[가게 목록 만들기]')
        crs = [x for c in args.crs for x in ('--crs', c)]
        code, out = run([py, 'tools/prep_stores.py', '--raw', os.path.join(wdata, 'raw'), '--out', wdata, *crs])
        print(indent(out))
        if code:
            print('  ✗ 가게 목록을 만들지 못했다. 위 이유를 보고 고친다(좌표계가 틀리면 --crs 구=EPSG:5181)')
            bad += 1
        else:
            stores_changed = True
            miss = registered_missing(wdb, os.path.join(wdata, 'stores.json'), os.path.join(wdata, 'areas.json'))
            if miss:
                bad += 1
                print(f'  ✗ 등록한 참여 가게 {len(miss)}곳이 새 가게 목록(반경 안)에 없다(폐업·관리번호 변경). '
                      '그 가게는 추천에서 빠진다. 콘솔에서 다른 가게를 등록하거나 --force:')
                for sid, nm in miss[:10]:
                    print(f'      {nm} ({sid})')
    if stores_changed and not args.no_walk:
        print('\n[도보 거리]')
        try:
            import osmnx  # noqa: F401
            code, out = run([py, 'tools/walk_dist.py', '--data', wdata])
            print(indent(out[-1500:]))
            if code:
                print('  ! 도보 거리 계산 실패 → 예전 거리에 없는 가게는 직선 × 1.3을 쓴다')
        except ImportError:
            print('  ! osmnx 없음 → 새로 생긴 가게는 직선 × 1.3을 쓴다(pip install osmnx 뒤 다시 하면 실제 도보 거리)')
    if sales:
        print('\n[밤 영업 비율]')
        code, out = run([py, 'tools/night_open.py', sales[-1], '--out', os.path.join(wdata, 'night_open.json')])
        print(indent(out[-1200:]))
        if code:
            print('  ✗ 추정매출 파일을 읽지 못했다'); bad += 1
        if len(sales) > 1:
            print(f'  ! 추정매출 파일이 {len(sales)}개라 마지막 것만 썼다')
    if pop:
        print('\n[실시간 인구 녹화]')
        pdir = os.path.join(work, 'pop')
        os.makedirs(pdir)
        for i, fp in enumerate(pop):
            shutil.copy2(fp, os.path.join(pdir, f'{i:05d}_{os.path.basename(fp)}'))
        code, out = run([py, '-m', 'afterlight.collector', 'import', pdir] + (['--replace'] if args.replace else []),
                        env={'AFTERLIGHT_DB_PATH': wdb, 'AFTERLIGHT_DATA_DIR': wdata})
        print(indent(out[-2500:]))
        if code:
            print('  ✗ 인구 값을 하나도 읽지 못했다'); bad += 1

    print('\n[점검] (새 데이터 + DB 복사본으로 tools/check_data.py)')
    env = {'AFTERLIGHT_DB_PATH': wdb, 'AFTERLIGHT_DATA_DIR': wdata, 'AFTERLIGHT_ADMIN_TOKEN': 'load-check',
           'AFTERLIGHT_PARAMS_PATH': os.path.join(work, 'params.json')}
    ck = [py, 'tools/check_data.py'] + (['--people', str(args.people)] if args.people else [])
    code, out = run(ck, env)
    print(indent(out))
    if code:
        bad += 1

    if not args.apply:
        print('\n시험만 했다(실제 데이터는 그대로). ' +
              ('✗를 고친 뒤 다시 시험한다.' if bad else '반영하려면: python tools/load_data.py --apply'))
        return 1 if bad else 0
    if bad and not args.force:
        print('\n✗가 있어 반영하지 않았다. 고친 뒤 다시, 또는 알고 넘어가려면 --apply --force')
        return 1

    # ---------- 반영 ----------
    stamp = time.strftime('%Y%m%d-%H%M%S')
    bdir = os.path.join(BACKUP, stamp)
    os.makedirs(os.path.join(bdir, 'raw'))
    manifest = {'time': stamp, 'src': src, 'files': [], 'raw_added': [], 'raw_moved': [], 'db': None}
    for f in BUILT:
        if os.path.exists(os.path.join(DATA, f)):
            shutil.copy2(os.path.join(DATA, f), os.path.join(bdir, f))
            manifest['files'].append(f)
    if os.path.exists(cfg.db_path):
        db_copy(cfg.db_path, os.path.join(bdir, 'afterlight.db'))
        manifest['db'] = 'afterlight.db'
    os.makedirs(os.path.join(DATA, 'raw'), exist_ok=True)
    if stores_changed:
        for f in sorted(set(replaced)):
            shutil.move(os.path.join(DATA, 'raw', f), os.path.join(bdir, 'raw', f))
            manifest['raw_moved'].append(f)
        for name, fp in new_raw.items():
            shutil.copy2(fp, os.path.join(DATA, 'raw', name + '.tmp'))
            os.replace(os.path.join(DATA, 'raw', name + '.tmp'), os.path.join(DATA, 'raw', name))
            manifest['raw_added'].append(name)
    for f in BUILT:                                    # 임시 폴더에서 만든 것으로 바꾼다(파일마다 원자적으로)
        w = os.path.join(wdata, f)
        if os.path.exists(w) and (stores_changed or f == 'night_open.json' and sales):
            shutil.copy2(w, os.path.join(DATA, f + '.tmp'))
            os.replace(os.path.join(DATA, f + '.tmp'), os.path.join(DATA, f))
    json.dump(manifest, open(os.path.join(bdir, 'manifest.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    if pop:                                            # 실제 DB에 더한다(서버가 켜져 있어도 된다)
        code, out = run([py, '-m', 'afterlight.collector', 'import', os.path.join(work, 'pop')]
                        + (['--replace'] if args.replace else []))
        print('\n[인구 녹화 → 허브 DB]\n' + indent(out[-2500:]))
    print(f'\n반영 끝. 예전 데이터는 {os.path.relpath(bdir, ROOT)}/ 에 보관(되돌리기: python tools/load_data.py --restore)')
    if stores_changed or sales:
        print('허브 서버를 다시 켜야 새 가게 목록을 읽는다: 파이는 sudo systemctl restart afterlight-server, '
              '노트북은 uvicorn을 껐다 켠다')
    return 0


def restore(which: str) -> int:
    if not os.path.isdir(BACKUP) or not os.listdir(BACKUP):
        print('보관본이 없다(data/backup/)')
        return 1
    bdir = os.path.join(BACKUP, sorted(os.listdir(BACKUP))[-1] if which == 'latest' else which)
    mp = os.path.join(bdir, 'manifest.json')
    if not os.path.exists(mp):
        print(f'보관본이 아니다: {bdir}')
        return 1
    m = json.load(open(mp, encoding='utf-8'))
    for f in BUILT:
        dst = os.path.join(DATA, f)
        if f in m['files']:
            shutil.copy2(os.path.join(bdir, f), dst + '.tmp')
            os.replace(dst + '.tmp', dst)
        elif os.path.exists(dst) and f == 'night_open.json':
            os.remove(dst)                         # 반영 때 처음 생긴 파일
    for f in m['raw_added']:
        p = os.path.join(DATA, 'raw', f)
        if os.path.exists(p):
            os.remove(p)
    for f in m['raw_moved']:
        shutil.copy2(os.path.join(bdir, 'raw', f), os.path.join(DATA, 'raw', f))
    print(f'{os.path.relpath(bdir, ROOT)} 의 가게 목록·거리·영업 비율·인허가 파일로 되돌렸다. 허브 서버를 다시 켠다.')
    if m.get('db'):
        print('DB(인구 녹화·회차 기록)는 그대로 두었다. DB까지 되돌리려면 서버를 끄고 '
              f'{os.path.relpath(os.path.join(bdir, m["db"]), ROOT)} 를 data/afterlight.db로 복사한다.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
