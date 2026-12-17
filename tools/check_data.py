"""데이터 준비 상태를 한눈에 본다. 데이터를 넣은 직후, 시연 직전에 돌린다.

    python tools/check_data.py            # 허브 DB(data/afterlight.db) 기준
    python tools/check_data.py --area ddp # 한 지역만

✓ 정상, ! 시연은 되지만 확인 필요, ✗ 이대로면 안 되는 것. ✗가 하나라도 있으면 종료 코드 1.
라즈베리파이에서도 돈다(pandas·pyproj 필요 없음).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from afterlight import collector  # noqa: E402
import backtest  # noqa: E402
from afterlight import db as dbm  # noqa: E402
from afterlight.config import Settings  # noqa: E402

FMT = '%Y-%m-%d %H:%M'


class Report:
    def __init__(self):
        self.bad = 0

    def ok(self, m):
        print(f'  ✓ {m}')

    def warn(self, m):
        print(f'  ! {m}')

    def fail(self, m):
        self.bad += 1
        print(f'  ✗ {m}')


def check_population(r: Report, con, place: str, now_kst: datetime, event: bool, on: bool = True):
    rows = con.execute('SELECT ppltn_time, pmin, pmax, fcst FROM population WHERE place=? ORDER BY ppltn_time',
                       (place,)).fetchall()
    tag = ' (행사장, 퇴장 인원 제안에 씀)' if event else ''
    if not rows:
        (r.fail if event and on else r.warn)(f'{place}{tag}: 인구 값 0건')
        return
    ts = [datetime.strptime(x['ppltn_time'], FMT) for x in rows]
    gaps = [(a, b) for a, b in zip(ts, ts[1:]) if (b - a) > timedelta(minutes=15)]
    with_fc = sum(1 for x in rows if json.loads(x['fcst'] or '[]'))
    age = (now_kst - ts[-1]).total_seconds() / 60
    msg = f'{place}{tag}: {len(rows)}건 {rows[0]["ppltn_time"]} ~ {rows[-1]["ppltn_time"]}, 예측 있음 {with_fc}건'
    r.ok(msg)
    if gaps:
        big = max(gaps, key=lambda g: g[1] - g[0])
        r.warn(f'    15분 넘게 빈 구간 {len(gaps)}곳 (가장 긴 곳 {big[0]:%m-%d %H:%M} ~ {big[1]:%m-%d %H:%M}). 재생할 때 이 구간은 앞 값이 이어진다')
    if event and with_fc == 0:
        r.fail('    서울시 예측값이 한 건도 없어 퇴장 인원 제안이 안 된다(운영자가 직접 입력해야 함)')
    if age > 30:
        r.warn(f'    마지막 실측이 {int(age)}분 전. 라이브로 쓰려면 수집기 확인, 녹화분이면 재생 모드로')
    bad = [x for x in rows if x['pmin'] is None or x['pmax'] is None or x['pmax'] < x['pmin']]
    if bad:
        r.warn(f'    인구 범위가 이상한 값 {len(bad)}건')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--area')
    ap.add_argument('--people', type=int, help='시험 회차 퇴장 인원(기본: 제안값, 없으면 5000 = S2)')
    args = ap.parse_args(argv)
    cfg = Settings()
    r = Report()
    conf = json.load(open(os.path.join(ROOT, 'config', 'areas.json'), encoding='utf-8'))
    built_p = os.path.join(cfg.data_dir, 'areas.json')
    stores_p = os.path.join(cfg.data_dir, 'stores.json')

    print('[가게 데이터]')
    raw = sorted(f for f in os.listdir(os.path.join(cfg.data_dir, 'raw')) if not f.startswith('.')) if os.path.isdir(os.path.join(cfg.data_dir, 'raw')) else []
    r.ok('data/raw: ' + (', '.join(raw) if raw else '파일 없음'))
    if not (os.path.exists(built_p) and os.path.exists(stores_p)):
        r.fail('data/stores.json·areas.json 없음 → python tools/prep_stores.py (노트북에서)')
        return 1
    built = json.load(open(built_p, encoding='utf-8'))
    stores = json.load(open(stores_p, encoding='utf-8'))
    raw_mtime = max([os.path.getmtime(os.path.join(cfg.data_dir, 'raw', f)) for f in raw] or [0])
    if raw_mtime > os.path.getmtime(stores_p):
        r.warn('data/raw에 stores.json보다 새 파일이 있다 → python tools/prep_stores.py 다시 돌리기')
    import math
    keys = [k for k in conf if not k.startswith('_') and (not args.area or k == args.area)]
    for k in keys:
        if k not in built:
            has_raw = any(g in f for g in conf[k]['gu'] for f in raw) or any('서울' in f or '전체' in f for f in raw)
            msg = (f'{k}: 지역이 꺼져 있음. ' + ('인허가 파일은 있음 → python tools/prep_stores.py' if has_raw
                   else f'인허가 파일 없음(data/raw/일반음식점_{"·".join(conf[k]["gu"])}.csv)'))
            (r.fail if k == 'ddp' else r.warn)(msg)
            continue
        a = built[k]
        n = sum(1 for s in stores if s['gu'] in a['gu'] and math.hypot(s['x'] - a['cx'], s['y'] - a['cy']) * cfg.walk <= a['radius_m'])
        (r.ok if n >= 30 else r.fail)(f'{k}: 반경 {a["radius_m"]}m 안 가게 {n}곳, 출발 지점 ' +
                                      ', '.join(f'{o["name"]}({o["lonlat"][0]:.5f}, {o["lonlat"][1]:.5f})' for o in a['origins']))
        if k == 'ddp' and n != 1896:
            r.warn('ddp 가게 수가 예선 시뮬레이션(1,896곳)과 다르다. sim2.py 대조(T1)를 다시 돌릴 것')

    print('[실시간 인구]')
    con = dbm.connect(cfg.db_path)
    now_kst = datetime.now(timezone(timedelta(hours=9))).replace(tzinfo=None)
    known, _alias = collector.known_places(cfg)
    for k in keys:
        a = built.get(k) or conf[k]
        print(f' {k}')
        for p in a['places']:
            check_population(r, con, p, now_kst, p == a['event_place'], k in built)
    other = [x[0] for x in con.execute('SELECT DISTINCT place FROM population') if x[0] not in known]
    if other:
        r.warn('설정에 없는 장소 이름으로 들어간 값: ' + ', '.join(other) +
               ' → config/areas.json "_place_alias"에 {"받은 이름": "설정 이름"} 추가 후 다시 import')
    rec = os.path.join(cfg.rec_dir)
    if os.path.isdir(rec):
        r.ok(f'원본 보관 data/rec: 날짜 폴더 {len(os.listdir(rec))}개')
    else:
        r.warn('원본 보관 data/rec 없음(허브 수집기를 아직 안 돌림)')

    print('[퇴장 인원 제안]')
    os.environ.setdefault('AFTERLIGHT_NO_APP', '1')
    from afterlight.hub import Hub
    hub = Hub(cfg)
    for k in keys:
        if k not in hub.areas:
            continue
        s = hub.suggest_view(k)
        if s.get('people') is None:
            r.warn(f'{k}: 제안값 없음({s.get("reason")}). 회차 종료 때 퇴장 인원을 직접 넣어야 한다')
        else:
            r.ok(f'{k}: {s["people"]:,}명 = ({s["now"]:,.0f} − {s["fcst_1h"]:,.0f}) × α {s["alpha"]}, {s["time"]} 기준'
                 + (f' ({s["age_min"]}분 전 값)' if s.get('stale') else ''))
        if s.get('fcst_far'):
            r.warn(f'    1시간 뒤에 가장 가까운 예측이 {s["fcst_time"]}(1시간과 {abs(s["fcst_off_min"])}분 차이). 제안값이 덜 정확하다')
        sc = backtest.score(backtest.pairs(con, hub.areas[k].event_place), hub.cfg.alpha)
        if sc:
            r.ok('    지난 녹화로 맞춰 본 정확도: ' + backtest.summary_line(sc))
        else:
            r.warn('    녹화가 1시간 넘게 이어진 구간이 없어 제안값 정확도를 아직 잴 수 없다(tools/backtest.py)')
        reg = con.execute('SELECT COUNT(*) FROM stores WHERE area=? AND total_tables IS NOT NULL', (k,)).fetchone()[0]
        (r.ok if reg else r.warn)(f'{k}: 등록한 참여 가게 {reg}곳' + ('' if reg else ' → tools/demo_seed.py 또는 콘솔에서 등록'))
        old = [x['display_name'] or x['id'] for x in con.execute(
            'SELECT * FROM stores WHERE area=? AND total_tables IS NOT NULL AND participating=1 '
            'AND (used_at IS NULL OR used_at < ?)', (k, hub.now() - hub.cfg.input_ttl_s))]
        if old:
            r.warn(f'    빈 테이블 입력이 {hub.cfg.input_ttl_s // 60:.0f}분 넘게 없는 가게 {len(old)}곳: {", ".join(old[:5])}'
                   f'{" 외" if len(old) > 5 else ""}. 이 가게들은 실제 값 대신 추정치(점유 {hub.cfg.occ:.0%})로 배분된다'
                   ' → 회차 직전에 단말·사장님 화면으로 한 번 눌러 둘 것')

    print('[시험 회차] (DB 복사본에서 돌리고 지운다. 실제 회차·로그는 그대로)')
    import tempfile
    from afterlight.hub import HubError
    with tempfile.TemporaryDirectory() as td:
        tmp = os.path.join(td, 'trial.db')
        src = dbm.connect(cfg.db_path)
        dst = dbm.connect(tmp)
        src.backup(dst)
        src.close(); dst.close()
        for k in keys:
            if k not in hub.areas:
                continue
            reg = {x[0] for x in con.execute('SELECT id FROM stores WHERE area=? AND total_tables IS NOT NULL', (k,))}
            people = args.people or hub.suggest_people(k).get('people') or 5000
            # 설정도 복사본에서: 시험 회차가 계산 방식을 바꿔 보더라도 실제 data/params.json은 그대로 둔다
            tparams = os.path.join(td, 'params.json')
            if os.path.exists(cfg.params_path):
                import shutil
                shutil.copy(cfg.params_path, tparams)
            # Settings는 환경 변수(AFTERLIGHT_*)가 넘긴 값보다 우선하므로, 만든 뒤에 직접 덮어써 복사본만 쓰게 한다.
            # 시험 회차는 USB 백업에도 쓰지 않는다(회차 번호가 겹쳐 실제 백업을 덮어씀).
            ts = Settings()
            ts.db_path, ts.data_dir, ts.admin_token, ts.params_path, ts.backup_dir = tmp, cfg.data_dir, 'trial', tparams, ''
            t = Hub(ts)
            try:
                w = t.start_wave(k, people=people)
            except HubError as e:
                r.warn(f'{k}: 시험 회차 실패 — {e}')
                continue
            on = [x for x in w['alloc'] if x['store_id'] in reg]
            msg = (f'{k}: 퇴장 {people:,}명 → 보상 {"켬" if w["reward_on"] else "끔"}, 배정 {sum(x["planned"] for x in w["alloc"])}테이블'
                   f' / 등록 가게 {len(reg)}곳 중 배정받은 곳 {len(on)}곳')
            if not reg:
                r.warn(msg + ' (등록 가게가 없어 시민 추천이 비게 된다)')
                continue
            elif w['reward_on'] and not on:
                r.fail(msg + ' — 보상은 켜지는데 추천할 가게가 없다. 퇴장 인원을 줄이거나(--people), 등록 가게의 빈 테이블을 늘리거나, 가게를 더 등록')
            else:
                r.ok(msg)
            # S2: 심사위원 5명이 동시에 찍는 장면을 이탈 계산·배분 방식 네 가지로(복사본에서)
            for lm, am in (('prd', 'prd'), ('prd', 'effective'), ('stochastic', 'prd'), ('stochastic', 'effective')):
                t.reset_demo()
                t.set_params({'loss_model': lm, 'alloc_mode': am, 'booth': 0})
                try:
                    w = t.start_wave(k, people=people)
                except HubError as e:
                    r.warn(f'    [{lm}/{am}] 회차 실패 — {e}')
                    continue
                offs = [t.offers(f'judge{n}', next(iter(t.areas[k].origins))) for n in range(5)]
                firsts = [o['stores'][0]['store_id'] for o in offs if o['stores'] and o['reward_on']]
                kp = t.kpis(k)
                spw, rng_ = kp.get('sales_per_won'), kp.get('sales_per_won_range')
                line = (f'    [{lm}/{am}] 5명 1순위 서로 다름 {len(set(firsts))}/5, 1원당 '
                        + ('–' if spw is None else f'{spw:.2f}원') + (f' (가정 범위 {min(rng_):.2f}~{max(rng_):.2f}원)' if rng_ else ''))
                if len(set(firsts)) < 5:
                    r.fail(line + ' — S2 조건이 아님: python tools/demo_seed.py 기본값(900m, 10·7)으로 등록하고 퇴장 5,000명')
                elif spw is None or spw < 2:
                    r.warn(line + ' — 2원 미만. 퇴장 인원·시연 가게 거리를 docs/ENGINE.md 12장대로')
                else:
                    r.ok(line)

    print('[거리·영업 근거]')
    for k in keys:
        if k not in hub.areas:
            continue
        src = {o: hub.walk_src.get((k, o), 'straight') for o in hub.areas[k].origins}
        net = all(v.startswith('network') for v in src.values())
        (r.ok if net else r.warn)(f'{k}: 도보 거리 ' + ', '.join(f'{o} {v}' for o, v in src.items())
                                  + ('' if net else ' → 노트북에서 python tools/walk_dist.py (없으면 직선 × 1.3)'))
    (r.ok if hub.night_src else r.warn)('밤 영업 비율: ' + (hub.night_src or '없음(모든 가게가 밤에도 연다고 봄) → 추정매출 CSV로 python tools/night_open.py'))

    print('[허브]')
    (r.ok if cfg.seoul_key else r.warn)('SEOUL_API_KEY ' + ('있음' if cfg.seoul_key else '없음(실시간 수집 안 됨, 녹화 재생만)'))
    (r.ok if hub.time_ok() else r.fail)(f'서버 시계 {hub.health()["kst"]}' + ('' if hub.time_ok() else f' — {cfg.min_clock}보다 이르다'))
    print()
    print('결과: ' + ('준비됨' if not r.bad else f'고쳐야 할 것 {r.bad}개(✗)'))
    return 1 if r.bad else 0


if __name__ == '__main__':
    sys.exit(main())
