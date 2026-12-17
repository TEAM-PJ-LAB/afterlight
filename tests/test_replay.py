"""검증 T7(녹화 재생)과 수집기 파서, 시간 규칙."""
from afterlight import collector
from afterlight.hub import _open_now

RAW = {'SeoulRtd.citydata_ppltn': [{
    'AREA_NM': 'DDP(동대문디자인플라자)', 'AREA_CD': 'POI000', 'AREA_CONGEST_LVL': '붐빔',
    'AREA_PPLTN_MIN': '30000', 'AREA_PPLTN_MAX': '32000', 'PPLTN_TIME': '2026-12-17 21:55',
    'FCST_YN': 'Y', 'FCST_PPLTN': [
        {'FCST_TIME': '2026-12-17 22:00', 'FCST_CONGEST_LVL': '붐빔', 'FCST_PPLTN_MIN': '30000', 'FCST_PPLTN_MAX': '32000'},
        {'FCST_TIME': '2026-12-17 23:00', 'FCST_CONGEST_LVL': '보통', 'FCST_PPLTN_MIN': '18000', 'FCST_PPLTN_MAX': '20000'}]}]}


def raw_at(t, lo, hi, f_lo, f_hi, f_t):
    r = {'SeoulRtd.citydata_ppltn': [dict(RAW['SeoulRtd.citydata_ppltn'][0])]}
    r['SeoulRtd.citydata_ppltn'][0].update(PPLTN_TIME=t, AREA_PPLTN_MIN=str(lo), AREA_PPLTN_MAX=str(hi),
                                          FCST_PPLTN=[{'FCST_TIME': f_t, 'FCST_PPLTN_MIN': str(f_lo),
                                                       'FCST_PPLTN_MAX': str(f_hi)}])
    return r


def test_parse_raw():
    rows = collector.parse(RAW)
    assert rows[0]['place'] == 'DDP(동대문디자인플라자)' and rows[0]['pmin'] == 30000 and len(rows[0]['fcst']) == 2


def test_suggest_uses_forecast(hub):
    collector.save(hub.con, collector.parse(RAW), 0)
    s = hub.suggest_people('ddp')
    assert s['now'] == 31000 and s['fcst_1h'] == 19000
    assert s['people'] == round((31000 - 19000) * hub.cfg.alpha)


def test_t7_replay_matches_live(hub, clock):
    a = raw_at('2026-12-17 21:50', 30000, 32000, 20000, 22000, '2026-12-17 22:50')
    b = raw_at('2026-12-17 21:55', 31000, 33000, 18000, 20000, '2026-12-17 22:55')
    collector.save(hub.con, collector.parse(a), 1)
    live_a = hub.suggest_people('ddp')            # 이 시점의 실시간
    collector.save(hub.con, collector.parse(b), 2)
    live_b = hub.suggest_people('ddp')
    hub.start_replay('2026-12-17 21:50', speed=1)
    assert hub.suggest_people('ddp') == live_a
    clock.t += 300
    assert hub.suggest_people('ddp') == live_b
    hub.stop_replay()
    assert hub.suggest_people('ddp') == live_b


def test_open_hours_overnight():
    # 2026-12-17 23:30 KST
    t = 1797517800.0
    assert _open_now('17:00', '02:00', t)
    assert not _open_now('11:00', '22:00', t)
    assert not _open_now(None, None, t)
