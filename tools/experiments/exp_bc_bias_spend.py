"""B: 서울시 1시간 예측 치우침 보정(앞 기간으로 정하고 뒤 기간으로 검증)
   C: 상권(신한카드) 데이터로 밤 음식·음료 결제 1건당 금액"""
import sys, json, sqlite3, zipfile, gzip, re, os, statistics as st
from datetime import datetime as D, timedelta as T
DB, ZDIR = sys.argv[1], sys.argv[2]
F = '%Y-%m-%d %H:%M'; ALPHA = 0.3; SPLIT = D(2026, 12, 12)
con = sqlite3.connect(DB)
print('=== B. 예측 보정 (학습 11/29~12/11, 검증 12/12~12/18, 관측 18~24시)')
for place in ['DDP(동대문디자인플라자)', '동대문 관광특구', '성수카페거리']:
    rows = con.execute('select ppltn_time,pmin,pmax,fcst from population where place=? order by ppltn_time', (place,)).fetchall()
    obs = {r[0]: (r[1] + r[2]) / 2 for r in rows}
    data = []
    for t, a, b, f in rows:
        dt = D.strptime(t, F)
        if not (18 <= dt.hour <= 23) or not f: continue
        now = (a + b) / 2; tgt = dt + T(hours=1)
        fc = min(json.loads(f), key=lambda x: abs(D.strptime(x['time'], F) - tgt))
        ft = D.strptime(fc['time'], F)
        act = next((obs[(ft + T(minutes=k)).strftime(F)] for k in (0, -5, 5) if (ft + T(minutes=k)).strftime(F) in obs), None)
        if act is None: continue
        data.append((dt, now, (fc['pmin'] + fc['pmax']) / 2, act))
    tr = [x for x in data if x[0] < SPLIT]; te = [x for x in data if x[0] >= SPLIT]
    # 보정 1: 시각별 비율(실제/예측), 보정 2: 시각별 비율의 '예측 감소율'(학습 기간 실제 감소 / 예측 감소)
    ratio = {}
    for hh in range(18, 24):
        xs = [x for x in tr if x[0].hour == hh]
        ratio[hh] = st.median(x[3] / x[2] for x in xs if x[2] > 0)
    def err(xs, f):
        e = [abs(max(0, x[1] - f(x)) * ALPHA - max(0, x[1] - x[3]) * ALPHA) for x in xs]
        bias = [max(0, x[1] - f(x)) * ALPHA - max(0, x[1] - x[3]) * ALPHA for x in xs]
        return st.mean(e), st.mean(bias), sum(1 for x in xs if x[1] - f(x) > 0) / len(xs)
    base = err(te, lambda x: x[2]); cor = err(te, lambda x: x[2] * ratio[x[0].hour])
    print(f'[{place}] 검증 {len(te)}건  시각별 보정계수 ' + ' '.join(f'{h}시 {r:.3f}' for h, r in ratio.items()))
    print(f'   지금 식   : 제안 오차 평균 ±{base[0]:.0f}명, 치우침 {base[1]:+.0f}명, 제안>0 비율 {base[2]:.0%}')
    print(f'   보정한 식 : 제안 오차 평균 ±{cor[0]:.0f}명, 치우침 {cor[1]:+.0f}명, 제안>0 비율 {cor[2]:.0%}')

print('\n=== C. 밤(21~24시 기준) 음식·음료 결제 1건당 금액, 신한카드 표본, CMRCL_TIME 중복 제거')
POI = {'POI083': 'DDP', 'POI002': '동대문 관광특구', 'POI024': '동대문역', 'POI060': '광장시장', 'POI006': '종로·청계',
       'POI068': '성수카페거리', 'POI025': '뚝섬역', 'POI045': '왕십리역'}
fn = re.compile(r'_(POI\d+)_citydata_cmrcl\.xml\.gz$')
blk = re.compile(r'<CMRCL_RSB>(<RSB_LRG_CTGR>.*?)</CMRCL_RSB>')
g = lambda s, t: (re.search(rf'<{t}>([^<]*)</{t}>', s) or [None, None])[1]
seen = set(); agg = {}
for f in sorted(os.listdir(ZDIR)):
    if not f.endswith('.zip'): continue
    z = zipfile.ZipFile(os.path.join(ZDIR, f))
    for n in z.namelist():
        m = fn.search(n)
        if not m: continue
        x = gzip.decompress(z.read(n)).decode('utf-8', 'replace')
        ct = g(x, 'CMRCL_TIME')
        if not ct or (m[1], ct) in seen: continue
        seen.add((m[1], ct))
        hh = int(ct[9:11])
        band = '21~24시' if 21 <= hh <= 23 else ('17~21시' if 17 <= hh <= 20 else None)
        if not band: continue
        for b in blk.findall(x):
            if g(b, 'RSB_LRG_CTGR') != '음식·음료': continue
            cnt = int(g(b, 'RSB_SH_PAYMENT_CNT') or 0)
            lo, hi = int(g(b, 'RSB_SH_PAYMENT_AMT_MIN') or 0), int(g(b, 'RSB_SH_PAYMENT_AMT_MAX') or 0)
            if cnt <= 0: continue
            for key in ((POI[m[1]], band, g(b, 'RSB_MID_CTGR')), (POI[m[1]], band, '음식·음료 전체')):
                a = agg.setdefault(key, [0, 0, 0])
                a[0] += cnt; a[1] += lo; a[2] += hi
for key in sorted(agg):
    c, lo, hi = agg[key]
    if key[2] in ('음식·음료 전체', '한식', '일식/중식/양식', '기타요식') and c >= 30:
        print(f'  {key[0]:<10} {key[1]} {key[2]:<12} 결제 {c:>6}건  1건당 {lo / c:,.0f}~{hi / c:,.0f}원 (중간 {(lo + hi) / 2 / c:,.0f}원)')
