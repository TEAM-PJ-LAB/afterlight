"""실험 A: 교체한 19일치 실제 인구로 매일 밤 회차를 열어 본다(DB 사본). + 퇴장 인원 스윕."""
import os, sys, json, sqlite3, tempfile, shutil
ROOT = sys.argv[1]; OUT = sys.argv[2]
sys.path.insert(0, ROOT); os.chdir(ROOT); os.environ['AFTERLIGHT_NO_APP'] = '1'
from afterlight.config import Settings
from afterlight.hub import Hub, HubError
td = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
cfg = Settings(); db = os.path.join(td, 'a.db')
s = sqlite3.connect(cfg.db_path); d = sqlite3.connect(db); s.backup(d); s.close(); d.close()
ts = Settings(); ts.db_path, ts.admin_token, ts.params_path, ts.backup_dir = db, 'x', os.path.join(td, 'p.json'), ''
h = Hub(ts)


def wave(preset, people=None, at=None):
    h.reset_demo()
    h.replay = (h.now(), at, 1.0) if at else None
    p = h.apply_preset(preset, 'ddp')
    sug = h.suggest_people('ddp') if at else {}
    try:
        w = h.start_wave('ddp', people=people if people is not None else p['people'])
    except HubError as e:
        return {'error': str(e), 'sug': sug}
    k = h.kpis('ddp')
    return {'people': w['people'], 'reward_on': w['reward_on'], 'planned': sum(x['planned'] for x in w['alloc']),
            'loss_none': w['loss_none'], 'loss_with': w['loss_with'], 'teams': w['teams'],
            'recovered': k.get('recovered_teams'), 'spw': k.get('sales_per_won'), 'spw_range': k.get('sales_per_won_range'),
            'cost': w['planned_cost'], 'sug': {x: sug.get(x) for x in ('now', 'fcst_1h', 'time', 'fcst_time')}}


res = {'nightly': [], 'sweep': {}}
days = sorted({r[0][:10] for r in sqlite3.connect(db).execute(
    "select ppltn_time from population where place='DDP(동대문디자인플라자)'")})
for day in days:
    for hm in ('20:30', '21:30', '22:30', '22:50'):
        r = wave('s1', None, f'{day} {hm}')
        r['at'] = f'{day} {hm}'
        res['nightly'].append(r)
for preset in ('s1', 's2'):
    res['sweep'][preset] = []
    for n in (100, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 4000, 5000):
        r = wave(preset, n)
        r['n'] = n
        res['sweep'][preset].append(r)
h.replay = None
json.dump(res, open(OUT, 'w'), ensure_ascii=False, indent=1, default=str)
shutil.rmtree(td)
print('done')
