import sqlite3, json, sys
from datetime import datetime as D, timedelta as T
c = sqlite3.connect(sys.argv[1]); F = '%Y-%m-%d %H:%M'
for place in sys.argv[2:]:
    rows = c.execute('select ppltn_time,pmin,pmax,fcst from population where place=? order by ppltn_time', (place,)).fetchall()
    obs = {r[0]: (r[1] + r[2]) / 2 for r in rows}
    print(f'[{place}]  관측시각대 | 건수 | 제안>0 비율 | 제안 평균 | 실제 1h 감소×0.3 평균 | 실제 감소>0 비율')
    for h in range(18, 24):
        n = pos = 0; s_sum = a_sum = 0; apos = 0
        for t, pmin, pmax, f in rows:
            dt = D.strptime(t, F)
            if dt.hour != h or not f: continue
            now = (pmin + pmax) / 2
            tgt = dt + T(hours=1)
            fc = min(json.loads(f), key=lambda x: abs(D.strptime(x['time'], F) - tgt))
            sug = max(0, now - (fc['pmin'] + fc['pmax']) / 2) * 0.3
            act = None
            for k in range(-2, 3):
                v = obs.get((tgt + T(minutes=k)).strftime(F))
                if v is not None: act = v; break
            if act is None: continue
            n += 1; pos += sug > 0; s_sum += sug; a_sum += max(0, now - act) * 0.3; apos += now - act > 0
        print(f'  {h:02d}시 | {n} | {pos/n:.0%} | {s_sum/n:,.0f}명 | {a_sum/n:,.0f}명 | {apos/n:.0%}')
