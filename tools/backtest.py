"""퇴장 인원 제안이 얼마나 맞았는지 녹화분으로 잰다.

    python tools/backtest.py                       # 허브 DB의 행사장 장소 전부
    python tools/backtest.py --place "DDP(동대문디자인플라자)" --hours 21-24

녹화분에는 '그 시각 서울시가 낸 1시간 뒤 예측'과 '1시간 뒤 실제로 관측된 값'이 둘 다 있다.
제안식 (현재 − 1시간 뒤 예측) × α 중 α를 뺀 '감소량'을 실제 감소량과 비교한다.

  - 예측 인구 오차: 서울시 1시간 뒤 예측이 실제 인구와 몇 % 다른가
  - 감소량 오차: 우리가 쓴 감소량(현재 − 예측)이 실제 감소량(현재 − 1시간 뒤 실측)과 몇 명 다른가
  - 제안 인원 오차: 감소량 오차 × α (상황판에 뜨는 숫자의 오차)

α(식사 전환 비율) 자체는 인구 데이터만으로는 맞출 수 없다. 실제로 가게에 앉은 수가 있어야 한다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

FMT = '%Y-%m-%d %H:%M'
MATCH = timedelta(minutes=2)       # 예측 시각 ±2분 안의 실측만 '정답'으로 쓴다(서울시 값은 5분 간격)


def _mid(a, b):
    return (a + b) / 2


def in_hours(h: int, hours: tuple[int, int]) -> bool:
    """(21, 24)면 21~23시, (22, 2)처럼 자정을 넘으면 22~23시와 0~1시."""
    a, b = hours
    return a <= h < b if a < b else (h >= a or h < b)


def parse_hours(v: str) -> tuple[int, int]:
    """'21-24' '21~24' '21'(한 시간) → (시작, 끝). 끝은 포함하지 않는다."""
    import re
    m = re.fullmatch(r'\s*(\d{1,2})\s*(?:[-~]\s*(\d{1,2}))?\s*', v or '')
    if not m:
        raise SystemExit(f'--hours 형식: 21-24 또는 21~24 또는 21 (받은 값: {v!r})')
    a = int(m.group(1)); b = int(m.group(2)) if m.group(2) else a + 1
    if not (0 <= a <= 23 and 0 <= b <= 24) or a == b % 24:
        raise SystemExit(f'--hours 범위가 이상함: {v!r} (0~24시, 시작과 끝이 달라야 함)')
    return a, b


def pairs(con, place: str, hours: tuple[int, int] | None = None) -> list[dict]:
    """(관측 시각, 현재, 쓴 예측, 그 예측 시각의 실측) 쌍. hours=(21, 24)면 관측 시각이 21:00~23:59인 것만."""
    rows = con.execute('SELECT ppltn_time, pmin, pmax, fcst FROM population WHERE place=? '
                       'AND pmin IS NOT NULL AND pmax IS NOT NULL ORDER BY ppltn_time', (place,)).fetchall()
    obs = [(datetime.strptime(r[0], FMT), _mid(r[1], r[2])) for r in rows]
    times = [t for t, _ in obs]
    import bisect

    def actual_at(t):
        i = bisect.bisect_left(times, t)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(obs) and abs(obs[j][0] - t) <= MATCH:
                if best is None or abs(obs[j][0] - t) < abs(best[0] - t):
                    best = obs[j]
        return best

    out = []
    for r, (t0, now) in zip(rows, obs):
        if hours and not in_hours(t0.hour, hours):
            continue
        fc = []
        for f in json.loads(r[3] or '[]'):
            try:
                fc.append((datetime.strptime(f['time'], FMT), _mid(f['pmin'], f['pmax'])))
            except (KeyError, ValueError, TypeError):
                continue
        if not fc:
            continue
        target = t0 + timedelta(hours=1)
        ft, fv = min(fc, key=lambda x: abs((x[0] - target).total_seconds()))   # hub.suggest_people와 같은 선택
        act = actual_at(ft)
        if act is None:
            continue
        out.append({'time': t0, 'now': now, 'fcst_time': ft, 'fcst': fv, 'actual': act[1]})
    return out


def score(ps: list[dict], alpha: float) -> dict | None:
    if not ps:
        return None
    lvl = [(p['fcst'] - p['actual']) for p in ps]
    pct = [abs(e) / p['actual'] for e, p in zip(lvl, ps) if p['actual'] > 0]
    used = [max(0.0, p['now'] - p['fcst']) for p in ps]          # 상황판이 쓴 감소량(0 미만은 0)
    real = [max(0.0, p['now'] - p['actual']) for p in ps]        # 실제 감소량
    derr = [u - a for u, a in zip(used, real)]
    n = len(ps)
    s = sorted(abs(e) for e in derr)
    return {
        'n': n, 'from': ps[0]['time'].strftime(FMT), 'to': ps[-1]['time'].strftime(FMT),
        'fcst_mape': sum(pct) / len(pct) if pct else None,          # 예측 인구 평균 절대 % 오차
        'fcst_bias': sum(lvl) / n,                                   # +면 서울시 예측이 실제보다 많게 나옴
        'within10': sum(1 for x in pct if x <= 0.10) / len(pct) if pct else None,
        'drop_mae': sum(abs(e) for e in derr) / n,                   # 감소량 평균 절대 오차(명)
        'drop_bias': sum(derr) / n,                                  # +면 감소량을 크게 잡음
        'drop_p90': s[min(n - 1, int(0.9 * n))],
        'people_mae': sum(abs(e) for e in derr) / n * alpha,         # 제안 인원 평균 오차(명)
        'people_p90': s[min(n - 1, int(0.9 * n))] * alpha,
        'alpha': alpha,
    }


def summary_line(sc: dict) -> str:
    m = f'{sc["fcst_mape"] * 100:.1f}%' if sc['fcst_mape'] is not None else '-'
    return (f'{sc["n"]}건({sc["from"]} ~ {sc["to"]}): 서울시 1시간 예측 오차 평균 {m}'
            f'(+면 많게 {sc["fcst_bias"]:+,.0f}명), 제안 인원 오차 평균 ±{sc["people_mae"]:,.0f}명'
            f' · 90%는 ±{sc["people_p90"]:,.0f}명 안(α {sc["alpha"]})')


def main(argv=None) -> int:
    from afterlight import db as dbm
    from afterlight.config import Settings
    ap = argparse.ArgumentParser()
    ap.add_argument('--place', action='append')
    ap.add_argument('--hours', help='관측 시각 범위, 예: 21-24')
    ap.add_argument('--db')
    args = ap.parse_args(argv)
    cfg = Settings()
    con = dbm.connect(args.db or cfg.db_path)
    hours = parse_hours(args.hours) if args.hours else None
    places = args.place
    if places:                                                 # 별칭('동대문디자인플라자')도 DB 이름으로
        from afterlight.collector import canon_place, known_places
        known, alias = known_places(cfg)
        places = [canon_place(p, known, alias) for p in places]
    if not places:
        conf = json.load(open(os.path.join(ROOT, 'config', 'areas.json'), encoding='utf-8'))
        places = [a['event_place'] for k, a in conf.items() if not k.startswith('_')]
    alpha = cfg.alpha
    if os.path.exists(cfg.params_path):                       # 콘솔에서 바꾼 α가 있으면 그 값
        alpha = json.load(open(cfg.params_path, encoding='utf-8')).get('alpha', alpha)
    ok = False
    for p in places:
        sc = score(pairs(con, p, hours), alpha)
        print(f'[{p}]' + (f' {hours[0]}~{hours[1]}시' if hours else ''))
        if not sc:
            n, nf = con.execute("SELECT COUNT(*), SUM(fcst IS NOT NULL AND fcst NOT IN ('', '[]')) "
                                'FROM population WHERE place=?', (p,)).fetchone()
            if not n:
                print('  이 장소 이름으로 저장된 인구 값이 없다(장소 이름 확인: '
                      'sqlite3 data/afterlight.db "SELECT DISTINCT place FROM population")')
            elif not nf:
                print(f'  인구 값 {n}건은 있지만 서울시 예측(FCST_PPLTN)이 든 값이 없다 → 예측 정확도는 못 잰다')
            else:
                print(f'  맞춰 볼 쌍이 없다(값 {n}건, 예측 든 값 {nf}건). 예측 시각 ±2분 안에 실측이 있어야 하므로 '
                      '녹화가 1시간 넘게 이어져야 한다' + (' / 시간 범위도 확인' if hours else ''))
            continue
        ok = True
        print('  ' + summary_line(sc))
        print(f'  감소량(α 곱하기 전): 평균 오차 ±{sc["drop_mae"]:,.0f}명, 치우침 {sc["drop_bias"]:+,.0f}명'
              f'(+면 퇴장을 많게 봄), 90%는 ±{sc["drop_p90"]:,.0f}명 안')
        if sc['within10'] is not None:
            print(f'  서울시 예측이 실제와 10% 안으로 맞은 비율 {sc["within10"] * 100:.0f}%')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
