"""서울 실시간 인구 수집기. 5분마다 장소별로 받아 원본을 그대로 남기고 DB에 넣는다.

    python -m afterlight.collector            # 계속 수집 (systemd afterlight-collector)
    python -m afterlight.collector once       # 한 번만
    python -m afterlight.collector import DIR # 다른 수집기(정우진 라떼판다)가 모은 원본 JSON 넣기

API 주소 형식은 AFTERLIGHT_COLLECTOR_URL로 바꿀 수 있다. 응답 안에서 AREA_PPLTN_MIN이 있는
묶음을 찾아 읽으므로 감싸는 키 이름이 달라도 된다.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import db as dbm
from .config import Settings

KST = timezone(timedelta(hours=9))


def _num(v):
    try:
        return int(float(str(v).replace(',', '')))
    except (TypeError, ValueError):
        return None


def _find(obj):
    if isinstance(obj, dict):
        if 'AREA_PPLTN_MIN' in obj:
            yield obj
        for v in obj.values():
            yield from _find(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _find(v)


def parse(obj) -> list[dict]:
    rows = []
    for r in _find(obj):
        f = r.get('FCST_PPLTN') or []
        if isinstance(f, dict):
            f = next((v for v in f.values() if isinstance(v, list)), [f])
        fc = [{'time': x.get('FCST_TIME'), 'pmin': _num(x.get('FCST_PPLTN_MIN')), 'pmax': _num(x.get('FCST_PPLTN_MAX')),
               'congest': x.get('FCST_CONGEST_LVL')} for x in f if isinstance(x, dict)]
        fc = [x for x in fc if x['time'] and x['pmin'] is not None and x['pmax'] is not None]
        if r.get('AREA_NM') and r.get('PPLTN_TIME') and _num(r.get('AREA_PPLTN_MIN')) is not None:
            rows.append({'place': r['AREA_NM'], 'ppltn_time': str(r['PPLTN_TIME'])[:16],
                         'pmin': _num(r['AREA_PPLTN_MIN']), 'pmax': _num(r['AREA_PPLTN_MAX']),
                         'congest': r.get('AREA_CONGEST_LVL'), 'fcst': fc})
    return rows


def save(con, rows: list[dict], ts: float) -> int:
    n = 0
    for r in rows:
        n += con.execute('INSERT OR IGNORE INTO population(place, ppltn_time, ts, pmin, pmax, congest, fcst) '
                         'VALUES(?,?,?,?,?,?,?)', (r['place'], r['ppltn_time'], ts, r['pmin'], r['pmax'], r['congest'],
                                                   json.dumps(r['fcst'], ensure_ascii=False))).rowcount
    return n


def fetch(cfg: Settings, place: str, tries: int = 3) -> dict:
    url = cfg.collector_url.format(key=cfg.seoul_key, place=urllib.parse.quote(place))
    err = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                return json.loads(r.read().decode('utf-8'))
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f'{place}: {err}')


def places(cfg: Settings) -> list[str]:
    areas = json.load(open(os.path.join(cfg.data_dir, 'areas.json'), encoding='utf-8'))
    out = []
    for a in areas.values():
        out += [p for p in a['places'] if p not in out]
    return out


def collect_once(cfg: Settings, con) -> dict:
    now = time.time()
    stamp = datetime.fromtimestamp(now, KST)
    folder = os.path.join(cfg.rec_dir, stamp.strftime('%Y%m%d'))
    os.makedirs(folder, exist_ok=True)
    result = {}
    for p in places(cfg):
        try:
            raw = fetch(cfg, p)
            with open(os.path.join(folder, f"{stamp.strftime('%H%M%S')}_{p.replace('/', '_')}.json"), 'w',
                      encoding='utf-8') as f:
                json.dump(raw, f, ensure_ascii=False)
            result[p] = save(con, parse(raw), now)
        except Exception as e:  # noqa: BLE001
            result[p] = f'error: {e}'
    return result


def import_dir(cfg: Settings, con, path: str) -> int:
    n = 0
    for root, _dirs, files in os.walk(path):
        for f in sorted(files):
            if f.endswith('.json'):
                try:
                    raw = json.load(open(os.path.join(root, f), encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                n += save(con, parse(raw), os.path.getmtime(os.path.join(root, f)))
    return n


def main(argv: list[str]) -> int:
    cfg = Settings()
    con = dbm.connect(cfg.db_path)
    if argv[:1] == ['import']:
        print(import_dir(cfg, con, argv[1]), 'rows')
        return 0
    if not cfg.seoul_key:
        print('SEOUL_API_KEY가 없다', file=sys.stderr)
        return 2
    while True:
        print(datetime.now(KST).isoformat(timespec='seconds'), collect_once(cfg, con), flush=True)
        if argv[:1] == ['once']:
            return 0
        time.sleep(cfg.collect_every_s)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
