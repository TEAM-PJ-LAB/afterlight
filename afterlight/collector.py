"""서울 실시간 인구 수집기. 5분마다 장소별로 받아 원본을 그대로 남기고 DB에 넣는다.

    python -m afterlight.collector            # 계속 수집 (systemd afterlight-collector)
    python -m afterlight.collector once       # 한 번만
    python -m afterlight.collector import DIR # 다른 수집기(정우진 라떼판다)가 모은 원본 넣기
    python -m afterlight.collector import DIR --dry   # DB에 넣지 않고 무엇이 읽히는지만 본다

API 주소 형식은 AFTERLIGHT_COLLECTOR_URL로 바꿀 수 있다. 받은 데이터가 예상과 달라도 읽히게 한다.
- 파일: .json, .jsonl·.ndjson·.txt(한 줄에 하나), .xml, .csv, .gz, .zip(안의 파일 모두). 인코딩 utf-8·cp949.
- 구조: AREA_PPLTN_MIN이 든 묶음을 어디서든 찾는다(감싸는 키 이름 무관). 예측(FCST_PPLTN)이 문자열 JSON이어도 읽는다.
- 장소 이름: 띄어쓰기·괄호·대소문자가 달라도 config/areas.json의 장소에 맞춘다. 별칭은 "_place_alias"에 적는다.
- 시각: '2026-12-17 23:00', '202612172300', '2026/12/17 23:00:00', ISO, 유닉스 초·밀리초를 모두 'YYYY-MM-DD HH:MM'으로.
- 인구 최소·최대가 뒤바뀌어 있으면 바로잡는다.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import db as dbm
from .config import ROOT, Settings

KST = timezone(timedelta(hours=9))
EXTS = ('.json', '.jsonl', '.ndjson', '.txt', '.xml', '.csv')


# ---------- 값 정리 ----------
def _num(v):
    try:
        return int(float(str(v).replace(',', '').strip()))
    except (TypeError, ValueError):
        return None


_TIME_RE = re.compile(r'(\d{4})[-/.]?(\d{1,2})[-/.]?(\d{1,2})[ T]*(\d{1,2}):?(\d{2})(?::?\d{2})?')


_YMDH_RE = re.compile(r'(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[ T]?([01]\d|2[0-3])|[ T]+(\d))')
_MDY_RE = re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4})[ T]+(\d{1,2}):(\d{2})(?::\d{2})?')
_AMPM_RE = re.compile(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\.?\s*(오전|오후|AM|PM|am|pm)\s*(\d{1,2}):(\d{2})(?::\d{2})?')


def norm_time(v) -> str | None:
    """여러 시각 표기를 KST 'YYYY-MM-DD HH:MM'으로. 모르면 None.

    10자리 숫자는 유닉스 초와 'YYYYMMDDHH'가 겹친다. 20으로 시작하는 유닉스 초는 2033-05-18 이후라
    20YYMMDDHH로 읽히는 10자리는 날짜·시로 본다(2026년 유닉스 초는 17억대).
    """
    if v is None or v == '':
        return None
    if isinstance(v, str):
        m = _YMDH_RE.fullmatch(v.strip())                # 2026121723, 20261217 23, 20261217 0
        if m:
            y, mo, d, h2, h1 = m.groups()
            try:
                return datetime(int(y), int(mo), int(d), int(h2 or h1)).strftime('%Y-%m-%d %H:%M')
            except ValueError:
                return None
        m = _MDY_RE.fullmatch(v.strip())                 # 엑셀로 다시 저장한 12/01/2026 20:05 (월/일/년)
        if m:
            mo, d, y, h, mi = map(int, m.groups())
            try:
                return datetime(y, mo, d, h, mi).strftime('%Y-%m-%d %H:%M')
            except ValueError:
                return None
        m = _AMPM_RE.fullmatch(v.strip())                # 2026-12-01 오후 8:05
        if m:
            y, mo, d, ap, h, mi = m.groups()
            h = int(h) % 12 + (12 if ap in ('오후', 'PM', 'pm') else 0)
            try:
                return datetime(int(y), int(mo), int(d), h, int(mi)).strftime('%Y-%m-%d %H:%M')
            except ValueError:
                return None
    if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r'\d{10}(\d{3})?(\.\d+)?', v.strip())):
        t = float(v)
        if t > 1e12:
            t /= 1000
        if 1.5e9 < t < 2.5e9:
            return datetime.fromtimestamp(t, KST).strftime('%Y-%m-%d %H:%M')
    s = re.sub(r'(\+09:?00|Z)$', '', str(v).strip())
    s = re.sub(r'\.\d+$', '', s)
    m = _TIME_RE.fullmatch(s)
    if m:
        try:
            return datetime(*map(int, m.groups())).strftime('%Y-%m-%d %H:%M')
        except ValueError:
            return None
    return None


def _norm_name(s: str) -> str:
    return re.sub(r'[\s()\[\]·.,_\-]', '', str(s)).lower()


def known_places(cfg: Settings | None = None) -> tuple[list[str], dict[str, str]]:
    """수집할 장소(설정 파일 + 만들어진 지역)와 별칭 표."""
    out, alias = [], {}
    paths = [os.path.join(ROOT, 'config', 'areas.json')]
    if cfg:
        paths.append(os.path.join(cfg.data_dir, 'areas.json'))
    for p in paths:
        if not os.path.exists(p):
            continue
        areas = json.load(open(p, encoding='utf-8'))
        alias.update(areas.get('_place_alias', {}))
        for k, a in areas.items():
            if k.startswith('_') or not isinstance(a, dict):
                continue
            out += [x for x in a.get('places', []) if x not in out]
    return out, alias


def canon_place(name: str, known: list[str], alias: dict[str, str] | None = None) -> str:
    """받은 장소 이름을 설정의 장소 이름으로. 맞는 게 없으면 받은 이름 그대로."""
    if not known or name in known:
        return name
    alias = alias or {}
    if name in alias:
        return alias[name]
    n = _norm_name(name)
    for k in known:
        if _norm_name(k) == n:
            return k
    for a, k in alias.items():
        if _norm_name(a) == n:
            return k
    hits = [k for k in known if n and (n in _norm_name(k) or _norm_name(k) in n)]
    return hits[0] if len(hits) == 1 else name


# ---------- 응답 읽기 ----------
def _find(obj):
    if isinstance(obj, dict):
        if 'AREA_PPLTN_MIN' in obj:
            yield obj
        for v in obj.values():
            yield from _find(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _find(v)


def _fcst_list(f):
    if isinstance(f, str):
        try:
            f = json.loads(f)
        except ValueError:
            return []
    if isinstance(f, dict):
        f = next((v for v in f.values() if isinstance(v, list)), [f])
    return f if isinstance(f, list) else []


def parse(obj, known: list[str] | None = None, alias: dict[str, str] | None = None,
          skipped: dict | None = None) -> list[dict]:
    """skipped를 주면 버린 행을 이유별로 센다: {'이유': [건수, 첫 예]}."""
    rows = []
    for r in _find(obj):
        fc = []
        for x in _fcst_list(r.get('FCST_PPLTN')):
            if not isinstance(x, dict):
                continue
            t, lo, hi = norm_time(x.get('FCST_TIME')), _num(x.get('FCST_PPLTN_MIN')), _num(x.get('FCST_PPLTN_MAX'))
            if t and lo is not None and hi is not None:
                fc.append({'time': t, 'pmin': min(lo, hi), 'pmax': max(lo, hi), 'congest': x.get('FCST_CONGEST_LVL')})
        t, lo, hi = norm_time(r.get('PPLTN_TIME')), _num(r.get('AREA_PPLTN_MIN')), _num(r.get('AREA_PPLTN_MAX'))
        if hi is None:
            hi = lo
        why = ('장소 이름(AREA_NM) 없음' if not r.get('AREA_NM') else
               '시각(PPLTN_TIME)을 못 읽음' if not t else
               '인구(AREA_PPLTN_MIN)가 숫자가 아님(* 가림 등)' if lo is None else
               '인구가 음수' if lo < 0 else None)
        if why:
            if skipped is not None:
                e = skipped.setdefault(why, [0, None])
                e[0] += 1
                if e[1] is None:
                    e[1] = {k: r.get(k) for k in ('AREA_NM', 'PPLTN_TIME', 'AREA_PPLTN_MIN')}
            continue
        rows.append({'place': canon_place(str(r['AREA_NM']).strip(), known or [], alias), 'ppltn_time': t,
                     'pmin': min(lo, hi), 'pmax': max(lo, hi), 'congest': r.get('AREA_CONGEST_LVL'),
                     'fcst': sorted(fc, key=lambda x: x['time'])})
    return rows


def api_result(obj) -> str | None:
    """서울 API의 RESULT 코드·메시지(정상 INFO-000이면 None)."""
    for k in ('RESULT', 'result'):
        r = obj.get(k) if isinstance(obj, dict) else None
        if isinstance(r, dict):
            code = r.get('RESULT.CODE') or r.get('CODE') or r.get('code')
            if code and code != 'INFO-000':
                return f"{code} {r.get('RESULT.MESSAGE') or r.get('MESSAGE') or ''}".strip()
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, dict):
                m = api_result(v)
                if m:
                    return m
    return None


def _xml_to_obj(el):
    kids = list(el)
    if not kids:
        return (el.text or '').strip()
    out = {}
    for c in kids:
        v = _xml_to_obj(c)
        if c.tag in out:
            if not isinstance(out[c.tag], list):
                out[c.tag] = [out[c.tag]]
            out[c.tag].append(v)
        else:
            out[c.tag] = v
    return out


def _decode(b: bytes) -> str:
    for enc in ('utf-8-sig', 'cp949'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode('utf-8', errors='replace')


def load_bytes(name: str, b: bytes) -> list:
    """파일 이름·내용 → 읽힌 객체 목록. 못 읽으면 ValueError."""
    low = name.lower()
    if low.endswith('.gz'):
        return load_bytes(name[:-3], gzip.decompress(b))
    if low.endswith('.zip'):
        out = []
        with zipfile.ZipFile(io.BytesIO(b)) as z:
            for n in sorted(z.namelist()):
                if n.lower().endswith(EXTS + ('.gz',)) and not n.startswith('__MACOSX'):
                    try:
                        out += load_bytes(n, z.read(n))
                    except ValueError:
                        pass
        return out
    text = _decode(b).strip()
    if not text:
        return []
    if low.endswith('.xml') or text.startswith('<'):
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            raise ValueError(f'xml: {e}') from e
        return [{root.tag: _xml_to_obj(root)}]
    if low.endswith('.csv'):                            # 영문 열 이름은 대문자로(area_nm → AREA_NM)
        rd = csv.reader(io.StringIO(text))
        head = [c.strip().lstrip('\ufeff') for c in next(rd, [])]
        head = [c.upper() if c.isascii() else c for c in head]
        return [[dict(zip(head, row)) for row in rd if any(x.strip() for x in row)]]
    try:
        return [json.loads(text)]
    except ValueError:
        out = []
        for line in text.splitlines():
            line = line.strip().rstrip(',')
            if line.startswith(('{', '[')):
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
        if not out:
            raise ValueError('json으로 읽히지 않음')
        return out


# ---------- 저장 ----------
def save(con, rows: list[dict], ts: float, replace: bool = False) -> int:
    """같은 장소·시각이 이미 있으면 기본은 그대로 둔다. replace면 새 값으로 바꾼다."""
    n = 0
    verb = 'INSERT OR REPLACE' if replace else 'INSERT OR IGNORE'
    for r in rows:
        n += con.execute(verb + ' INTO population(place, ppltn_time, ts, pmin, pmax, congest, fcst) '
                         'VALUES(?,?,?,?,?,?,?)', (r['place'], r['ppltn_time'], ts, r['pmin'], r['pmax'], r['congest'],
                                                   json.dumps(r['fcst'], ensure_ascii=False))).rowcount
    return n


def fetch(cfg: Settings, place: str, tries: int = 3) -> tuple[bytes, object]:
    url = cfg.collector_url.format(key=cfg.seoul_key, place=urllib.parse.quote(place))
    err = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                b = r.read()
            return b, load_bytes('resp.xml' if b.lstrip().startswith(b'<') else 'resp.json', b)[0]
        except Exception as e:  # noqa: BLE001
            err = e
            if i < tries - 1:
                time.sleep(2 * (i + 1))
    raise RuntimeError(f'{place}: {err}')


def places(cfg: Settings) -> list[str]:
    return known_places(cfg)[0]


def event_places(cfg: Settings | None = None) -> list[str]:
    """퇴장 인원 제안에 쓰는 행사장 장소(지역마다 event_place)."""
    out = []
    for path in (os.path.join(ROOT, 'config', 'areas.json'),
                 os.path.join((cfg or Settings()).data_dir, 'areas.json')):
        try:
            areas = json.load(open(path, encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for k, a in areas.items():
            if not k.startswith('_') and a.get('event_place') and a['event_place'] not in out:
                out.append(a['event_place'])
    return out


def hub_time(cfg: Settings) -> float:
    """허브와 같은 시계: 운영자가 맞춘 보정(data/clock_offset.json)을 더한다(NTP가 맞으면 보정 없음)."""
    if os.path.exists('/run/systemd/timesync/synchronized'):
        return time.time()
    try:
        return time.time() + float(json.load(open(os.path.join(os.path.dirname(os.path.abspath(cfg.params_path)),
                                                               'clock_offset.json'), encoding='utf-8'))['offset'])
    except (OSError, ValueError, KeyError, TypeError):
        return time.time()


def collect_once(cfg: Settings, con, only: list[str] | None = None) -> dict:
    now = hub_time(cfg)
    stamp = datetime.fromtimestamp(now, KST)
    folder = os.path.join(cfg.rec_dir, stamp.strftime('%Y%m%d'))
    os.makedirs(folder, exist_ok=True)
    known, alias = known_places(cfg)
    result = {}
    for p in (only if only is not None else known):
        try:
            b, obj = fetch(cfg, p)
            ext = 'xml' if b.lstrip().startswith(b'<') else 'json'
            with open(os.path.join(folder, f"{stamp.strftime('%H%M%S')}_{p.replace('/', '_')}.{ext}"), 'wb') as f:
                f.write(b)
            rows = parse(obj, known, alias)
            if not rows:
                result[p] = f'error: 읽힌 값 0건 ({api_result(obj) or "응답 형식 확인: data/rec 원본"})'
                continue
            result[p] = save(con, rows, now)
        except Exception as e:  # noqa: BLE001
            result[p] = f'error: {e}'
    return result


def import_dir(cfg: Settings, con, path: str, dry: bool = False, replace: bool = False) -> dict:
    """폴더(또는 파일 하나)의 원본을 모두 넣고 무엇이 들어갔는지 돌려준다.

    replace가 아니면 이미 있는 장소·시각은 그대로 두고, 값이 다른 것은 'conflict'로 센다.
    """
    known, alias = known_places(cfg)
    files = [path] if os.path.isfile(path) else [
        os.path.join(r, f) for r, _d, fs in os.walk(path) for f in sorted(fs) if not f.startswith('.')]
    st = {'files': 0, 'unread': [], 'empty': 0, 'rows': 0, 'inserted': 0, 'places': defaultdict(list), 'unknown': set(),
          'skipped': {}, 'conflict': 0, 'conflict_ex': None}
    for fp in sorted(files):
        if fp.lower().endswith(('.xlsx', '.xls')):
            st['files'] += 1
            st['unread'].append(f'{os.path.basename(fp)}: 엑셀 파일은 못 읽는다. 엑셀에서 "CSV UTF-8"로 저장해 넣는다')
            continue
        if not fp.lower().endswith(EXTS + ('.gz', '.zip')):
            continue
        st['files'] += 1
        try:
            objs = load_bytes(fp, open(fp, 'rb').read())
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            st['unread'].append(f'{os.path.relpath(fp, path) if os.path.isdir(path) else fp}: {e}')
            continue
        rows = [r for o in objs for r in parse(o, known, alias, st['skipped'])]
        if not rows:
            st['empty'] += 1
            continue
        st['rows'] += len(rows)
        for r in rows:
            st['places'][r['place']].append(r['ppltn_time'])
            if known and r['place'] not in known:
                st['unknown'].add(r['place'])
        for r in rows:
            old = con.execute('SELECT pmin, pmax FROM population WHERE place=? AND ppltn_time=?',
                              (r['place'], r['ppltn_time'])).fetchone()
            if old is not None and (old[0], old[1]) != (r['pmin'], r['pmax']):
                st['conflict'] += 1
                if st['conflict_ex'] is None:
                    st['conflict_ex'] = f"{r['place']} {r['ppltn_time']}: DB {old[0]}~{old[1]}, 파일 {r['pmin']}~{r['pmax']}"
        if not dry:
            con.execute('BEGIN')
            try:
                st['inserted'] += save(con, rows, os.path.getmtime(fp), replace)
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise
    st['replaced'] = replace
    st['places'] = {p: {'rows': len(ts), 'from': min(ts), 'to': max(ts)} for p, ts in st['places'].items()}
    st['unknown'] = sorted(st['unknown'])
    st['missing'] = [p for p in known if p not in st['places']]
    return st


def print_import(st: dict, dry: bool) -> None:
    print(f"파일 {st['files']}개 · 읽힌 값 {st['rows']}건 · " + ('(시험, DB에 안 넣음)' if dry else f"새로 넣음 {st['inserted']}건"))
    for p, v in sorted(st['places'].items()):
        print(f"  {p}: {v['rows']}건 {v['from']} ~ {v['to']}" + ('  ← 설정에 없는 장소(무시됨)' if p in st['unknown'] else ''))
    if st['missing']:
        print('  받은 값이 없는 장소: ' + ', '.join(st['missing']))
    if st['unknown']:
        print('  설정에 없는 장소 이름은 config/areas.json "_place_alias"에 {"받은 이름": "설정 이름"}으로 적으면 맞춰진다')
    skipped = sum(v[0] for v in st['skipped'].values())
    if skipped:
        print(f"  ! 버린 행 {skipped}건(전체 행의 {skipped / max(1, st['rows'] + skipped) * 100:.0f}%):")
        for why, (n, ex) in sorted(st['skipped'].items(), key=lambda x: -x[1][0]):
            print(f'    {why}: {n}건, 예 {ex}')
    if st['conflict']:
        print(f"  ! DB에 이미 있는 장소·시각인데 값이 다른 것 {st['conflict']}건(예 {st['conflict_ex']}). "
              + ('(시험이라 DB는 그대로)' if dry else '파일 값으로 바꿨다' if st.get('replaced')
                 else '그대로 두었다. 파일 값으로 바꾸려면 --replace'))
    if st['empty']:
        print(f"  인구 값이 없는 파일 {st['empty']}개(오류 응답이거나 형식이 다름. "
              "필요한 열: AREA_NM, PPLTN_TIME, AREA_PPLTN_MIN. 생활인구 집계 파일은 이 도구로 못 넣는다)")
    for u in st['unread'][:10]:
        print(f'  못 읽은 파일: {u}')
    if len(st['unread']) > 10:
        print(f"  … 못 읽은 파일 {len(st['unread']) - 10}개 더")


def main(argv: list[str]) -> int:
    cfg = Settings()
    con = dbm.connect(cfg.db_path)
    if argv[:1] == ['import']:
        if len(argv) < 2:
            print('사용법: python -m afterlight.collector import 폴더 [--dry] [--replace]', file=sys.stderr)
            return 2
        dry = '--dry' in argv
        st = import_dir(cfg, con, argv[1], dry=dry, replace='--replace' in argv)
        print_import(st, dry)
        return 0 if st['rows'] else 1
    if not cfg.seoul_key:
        print('SEOUL_API_KEY가 없다', file=sys.stderr)
        return 2
    # 하루 호출 수를 줄인다(서울 열린데이터 API는 하루 호출 한도가 있을 수 있다): 행사장 장소는 5분마다,
    # 나머지 장소는 collect_other_every번에 한 번(기본 3 → 15분). 6곳이면 하루 1,728회 → 960회.
    ev = event_places(cfg)
    tick = 0
    while True:
        known = places(cfg)
        only = known if (argv[:1] == ['once'] or tick % max(1, cfg.collect_other_every) == 0) \
            else [p for p in known if p in ev]
        print(datetime.now(KST).isoformat(timespec='seconds'), collect_once(cfg, con, only), flush=True)
        if argv[:1] == ['once']:
            return 0
        tick += 1
        time.sleep(cfg.collect_every_s)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
