"""허브 서비스: 가게·회차·추천·코드·방문·원장. 모든 상태 변경은 이 클래스 하나를 거친다.

단위는 테이블(팀)이다. 사람 수는 평균 일행 g로 바꾼다.
한 프로세스 안에서 잠금 하나로 직렬화한다(가게 2,000곳·동시 100명 규모라 충분하다).
"""
from __future__ import annotations

import hashlib
import json
import math
import secrets
import threading
import time
from contextlib import contextmanager
import os
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import numpy as np

from . import db as dbm
from . import engine as E
from .config import Settings

KST = timezone(timedelta(hours=9))

# 운영자 콘솔에서 바꿀 수 있는 파라미터: 이름 → (최소, 최대). reward_mode는 따로 검사한다.
PARAMS = {'max_fill': (0.0, 1.0), 'k': (0.0, 100.0), 'd0': (0.0, 2000.0), 'cap': (0.0, 100000.0),
          'thr': (0.0, 1.0), 'alpha': (0.0, 1.0), 'group': (1.0, 10.0), 'comply': (0.0, 1.0),
          'virtual_part': (0.0, 1.0)}
MODES = ('auto', 'always')


class HubError(Exception):
    def __init__(self, status: int, code: str, msg: str = ''):
        super().__init__(code)
        self.status, self.code, self.msg = status, code, msg or code


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _kst(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, KST)


def _open_now(open_from: str | None, open_to: str | None, ts: float) -> bool:
    """'HH:MM' 두 개. 자정을 넘는 영업(17:00~02:00)도 된다. 등록이 없으면 닫힌 것으로 본다."""
    if not open_from or not open_to:
        return False
    now = _kst(ts).strftime('%H:%M')
    if open_from <= open_to:
        return open_from <= now < open_to
    return now >= open_from or now < open_to


@dataclass
class Area:
    key: str
    name: str
    ids: np.ndarray          # 반경 안 가게 id
    names: list
    lat: np.ndarray
    lon: np.ndarray
    tables_est: np.ndarray   # 면적으로 추정한 테이블 수
    dist: dict               # 출발 지점 id → 도보 거리(m) 배열
    origins: dict            # 출발 지점 id → 정보
    places: list
    event_place: str
    index: dict              # 가게 id → 배열 위치
    vkey: np.ndarray         # 가상 참여 선정용 고정 값(가게 id SHA-256 → 0~1)


class Hub:
    def __init__(self, cfg: Settings, clock=time.time):
        self.cfg, self.now = cfg, clock
        self.defaults = {k: getattr(cfg, k) for k in (*PARAMS, 'reward_mode')}
        self._load_params()
        self.min_clock = datetime.strptime(cfg.min_clock, '%Y-%m-%d %H:%M').replace(tzinfo=KST).timestamp()
        self.lock = threading.RLock()
        self.sinks = []
        self.con = dbm.LockedCon(dbm.connect(cfg.db_path), self.lock)
        self.areas = self._load_areas()
        self.replay = None   # (실제 시작 시각, 녹화 시작 시각 'YYYY-MM-DD HH:MM', 배속)

    @contextmanager
    def tx(self):
        """한 묶음을 원자적으로 쓴다(자동 커밋 연결 위에 BEGIN IMMEDIATE). 잠금을 묶음 끝까지 쥔다."""
        with self.lock:
            self.con.execute('BEGIN IMMEDIATE')
            try:
                yield
            except BaseException:
                self.con.execute('ROLLBACK')
                raise
            self.con.execute('COMMIT')

    # ---------- 적재 ----------
    def _load_areas(self) -> dict:
        import os
        areas = json.load(open(os.path.join(self.cfg.data_dir, 'areas.json'), encoding='utf-8'))
        stores = json.load(open(os.path.join(self.cfg.data_dir, 'stores.json'), encoding='utf-8'))
        out = {}
        for key, a in areas.items():
            st = [s for s in stores if s['gu'] in a['gu']]
            x = np.array([s['x'] for s in st]); y = np.array([s['y'] for s in st])
            keep = np.hypot(x - a['cx'], y - a['cy']) * self.cfg.walk <= a['radius_m']
            st = [s for s, k in zip(st, keep) if k]
            x, y = x[keep], y[keep]
            seats = np.clip(np.round(np.array([s['area_m2'] for s in st]) * self.cfg.seat_per_m2),
                            self.cfg.seat_min, self.cfg.seat_max)
            ids = np.array([s['id'] for s in st])
            out[key] = Area(
                key=key, name=a['name'], ids=ids, names=[s['name'] for s in st],
                lat=np.array([s['lat'] for s in st]), lon=np.array([s['lon'] for s in st]),
                tables_est=np.ceil(seats / self.cfg.seats_per_table).astype(int),
                dist={o['id']: np.hypot(x - o['x'], y - o['y']) * self.cfg.walk for o in a['origins']},
                origins={o['id']: o for o in a['origins']}, places=a['places'], event_place=a['event_place'],
                index={sid: i for i, sid in enumerate(ids)},
                vkey=np.array([int(hashlib.sha256(s.encode()).hexdigest()[:8], 16) / 2**32 for s in ids]))
            with self.tx():
                self.con.executemany('INSERT OR IGNORE INTO stores(id, area) VALUES(?, ?)', [(s, key) for s in ids])
        return out

    def area_of_origin(self, origin: str) -> Area:
        for a in self.areas.values():
            if origin in a.origins:
                return a
        raise HubError(404, 'unknown_origin', '모르는 출발 지점')

    # ---------- 파라미터 ----------
    def _rebuild(self):
        c = self.cfg
        self.p = E.Params(lam=c.lam, k=c.k, d0=c.d0, cap=c.cap, max_fill=c.max_fill, thr=c.thr)

    def _load_params(self):
        try:
            saved = json.load(open(self.cfg.params_path, encoding='utf-8'))
        except (OSError, ValueError):
            saved = {}
        for k, v in saved.items():
            if k in self.defaults:
                setattr(self.cfg, k, v)
        self._rebuild()

    def params(self) -> dict:
        return {'values': {k: getattr(self.cfg, k) for k in self.defaults}, 'defaults': dict(self.defaults),
                'ranges': {k: list(r) for k, r in PARAMS.items()}, 'modes': list(MODES)}

    def set_params(self, changes: dict, reset: bool = False) -> dict:
        new = dict(self.defaults) if reset else {k: getattr(self.cfg, k) for k in self.defaults}
        for k, v in (changes or {}).items():
            if k == 'reward_mode':
                if v not in MODES:
                    raise HubError(422, 'bad_param', f'reward_mode는 {MODES} 중 하나')
                new[k] = v
                continue
            if k not in PARAMS:
                raise HubError(422, 'bad_param', f'바꿀 수 없는 파라미터: {k}')
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise HubError(422, 'bad_param', f'{k}: 숫자가 아님') from None
            lo, hi = PARAMS[k]
            if not (lo <= x <= hi) or math.isnan(x):
                raise HubError(422, 'bad_param', f'{k}: {lo}~{hi} 범위 밖')
            new[k] = x
        with self.lock:
            for k, v in new.items():
                setattr(self.cfg, k, v)
            self._rebuild()
            changed = {k: v for k, v in new.items() if v != self.defaults[k]}
            os.makedirs(os.path.dirname(os.path.abspath(self.cfg.params_path)), exist_ok=True)
            tmp = self.cfg.params_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(changed, f, ensure_ascii=False)
            os.replace(tmp, self.cfg.params_path)
            out = self.params()
            self.emit('params', None, out['values'])
            return out

    def time_ok(self) -> bool:
        return self.now() >= self.min_clock

    # ---------- 이벤트 ----------
    def emit(self, type_: str, area: str | None, payload: dict):
        self.con.execute('INSERT INTO events(ts, type, area, payload) VALUES(?,?,?,?)',
                         (self.now(), type_, area, json.dumps(payload, ensure_ascii=False)))
        for s in self.sinks:
            s(type_, area, payload)

    # ---------- 가게 상태 ----------
    def _store_rows(self, area: Area) -> dict:
        rows = self.con.execute('SELECT * FROM stores WHERE area=? AND (participating=1 OR total_tables IS NOT NULL)',
                                (area.key,)).fetchall()
        return {r['id']: r for r in rows}

    def capacity(self, area: Area):
        """(size, free, part, fresh). 사장님 입력이 유효하면 그 값, 아니면 면적 추정."""
        now = self.now()
        size = area.tables_est.copy()
        free = np.floor(size * (1 - self.cfg.occ)).astype(int)
        part = np.zeros(len(size), bool)
        fresh = np.zeros(len(size), bool)
        for sid, r in self._store_rows(area).items():
            i = area.index[sid]
            if r['total_tables']:
                size[i] = r['total_tables']
                if r['used_at'] is not None and now - r['used_at'] <= self.cfg.input_ttl_s:
                    free[i] = max(0, r['total_tables'] - (r['used_tables'] or 0))
                    fresh[i] = True
                else:
                    free[i] = int(math.floor(r['total_tables'] * (1 - self.cfg.occ)))
            part[i] = bool(r['participating']) and bool(r['total_tables']) and _open_now(r['open_from'], r['open_to'], now)
        if self.cfg.virtual_part > 0:
            reg = np.zeros(len(size), bool)
            for sid in self._store_rows(area):
                reg[area.index[sid]] = True
            part |= self.virtual_mask(area) & ~reg
        return size, free, part, fresh

    def virtual_mask(self, area: Area) -> np.ndarray:
        return area.vkey < self.cfg.virtual_part

    def register_store(self, store_id: str, total: int, open_from: str, open_to: str,
                       participating: bool = True, used: int | None = None, name: str | None = None) -> dict:
        if total < 1:
            raise HubError(422, 'bad_total', '전체 테이블 수는 1 이상')
        with self.lock:
            r = self.con.execute('SELECT * FROM stores WHERE id=?', (store_id,)).fetchone()
            if not r:
                raise HubError(404, 'unknown_store', '모르는 가게')
            token = secrets.token_urlsafe(12)
            used = min(max(0, used if used is not None else (r['used_tables'] or 0)), total)
            with self.tx():
                self.con.execute('UPDATE stores SET participating=?, open_from=?, open_to=?, total_tables=?, '
                                 'used_tables=?, used_at=?, demo_used=?, token_hash=?, display_name=? WHERE id=?',
                                 (int(participating), open_from, open_to, total, used, self.now(), used,
                                  _h(token), name, store_id))
                self._emit_tables(store_id)          # 이벤트도 같은 묶음에 넣어 디스크 쓰기를 한 번으로
            return {'store_id': store_id, 'token': token}

    def store_by_token(self, token: str):
        r = self.con.execute('SELECT * FROM stores WHERE token_hash=?', (_h(token or ''),)).fetchone()
        if not r:
            raise HubError(401, 'bad_token', '가게 링크가 맞지 않음')
        return r

    def _apply_tables(self, store_id: str, used: int | None, delta: int | None, total: int | None):
        """트랜잭션 안에서 부른다. 사용 중은 0~전체로 자른다."""
        r = self.con.execute('SELECT * FROM stores WHERE id=?', (store_id,)).fetchone()
        if not r:
            raise HubError(404, 'unknown_store', '모르는 가게')
        tot = total if total is not None else r['total_tables']
        if not tot or tot < 1:
            raise HubError(409, 'not_registered', '전체 테이블 수를 먼저 등록')
        if used is not None and (used < 0 or used > tot):
            raise HubError(422, 'used_over_total', '사용 중은 0 이상, 전체 이하')
        new = used if used is not None else (r['used_tables'] or 0) + (delta or 0)
        self.con.execute('UPDATE stores SET total_tables=?, used_tables=?, used_at=? WHERE id=?',
                         (tot, min(max(0, new), tot), self.now(), store_id))

    def set_tables(self, store_id: str, used: int | None = None, delta: int | None = None,
                   total: int | None = None) -> dict:
        with self.lock:
            with self.tx():
                self._apply_tables(store_id, used, delta, total)
                return self._emit_tables(store_id)

    def _emit_tables(self, store_id: str) -> dict:
        r = self.con.execute('SELECT * FROM stores WHERE id=?', (store_id,)).fetchone()
        a = self.areas[r['area']]
        st = {'store_id': store_id, 'name': r['display_name'] or a.names[a.index[store_id]],
              'total': r['total_tables'], 'used': r['used_tables'],
              'free': (r['total_tables'] or 0) - (r['used_tables'] or 0), 'applied_at': self.now()}
        self.emit('tables', r['area'], st)
        return st

    # ---------- 단말 ----------
    def bind_device(self, device_id: str, store_id: str) -> dict:
        with self.lock:
            if not self.con.execute('SELECT 1 FROM stores WHERE id=?', (store_id,)).fetchone():
                raise HubError(404, 'unknown_store', '모르는 가게')
            token = secrets.token_urlsafe(16)
            with self.tx():
                self.con.execute('INSERT INTO devices(id, token_hash, store_id) VALUES(?,?,?) '
                                 'ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash, '
                                 'store_id=excluded.store_id, last_seq=-1', (device_id, _h(token), store_id))
            return {'device_id': device_id, 'store_id': store_id, 'token': token}

    def _device(self, device_id: str, token: str):
        r = self.con.execute('SELECT * FROM devices WHERE id=?', (device_id,)).fetchone()
        if not r or not secrets.compare_digest(r['token_hash'], _h(token or '')):
            raise HubError(401, 'bad_device_token', '단말 토큰이 맞지 않음')
        return r

    def device_tables(self, device_id: str, token: str, delta: int, seq: int) -> dict:
        if delta not in (-1, 1):
            raise HubError(422, 'bad_delta', 'delta는 +1 또는 -1')
        with self.lock:
            dev = self._device(device_id, token)
            if seq <= dev['last_seq']:
                st = self.device_state(device_id, token)
                return {'store_id': dev['store_id'], 'name': st['store'], 'total': st['total'], 'used': st['used'],
                        'free': (st['total'] or 0) - (st['used'] or 0), 'duplicate': True}
            with self.tx():
                self._apply_tables(dev['store_id'], None, delta, None)
                self.con.execute('UPDATE devices SET last_seq=?, seen_at=? WHERE id=?', (seq, self.now(), device_id))
                return {**self._emit_tables(dev['store_id']), 'duplicate': False}

    def device_state(self, device_id: str, token: str) -> dict:
        dev = self._device(device_id, token)
        r = self.con.execute('SELECT * FROM stores WHERE id=?', (dev['store_id'],)).fetchone()
        a = self.areas[r['area']]
        incoming = self.con.execute("SELECT COUNT(*) FROM offers WHERE chosen_store=? AND status='chosen'",
                                    (r['id'],)).fetchone()[0]
        w = self.current_wave(a.key)
        self.con.execute('UPDATE devices SET seen_at=? WHERE id=?', (self.now(), device_id))
        return {'store': r['display_name'] or a.names[a.index[r['id']]], 'total': r['total_tables'],
                'used': r['used_tables'], 'incoming': incoming, 'wave_on': bool(w and w['reward_on'])}

    # ---------- 수요 ----------
    def population(self, place: str):
        if self.replay:
            q = ('SELECT * FROM population WHERE place=? AND ppltn_time<=? ORDER BY ppltn_time DESC LIMIT 1',
                 (place, self.replay_time()))
        else:
            q = ('SELECT * FROM population WHERE place=? ORDER BY ppltn_time DESC LIMIT 1', (place,))
        r = self.con.execute(*q).fetchone()
        return dict(r) | {'fcst': json.loads(r['fcst'] or '[]')} if r else None

    def suggest_people(self, area_key: str) -> dict:
        """(현재 인구 − 1시간 뒤 예측 인구) × α. 예측은 서울시 실시간 인구 API 값."""
        a = self.areas[area_key]
        pop = self.population(a.event_place)
        if not pop:
            return {'people': None, 'reason': 'no_population'}
        mid = (pop['pmin'] + pop['pmax']) / 2
        t0 = datetime.strptime(pop['ppltn_time'], '%Y-%m-%d %H:%M')
        target = t0 + timedelta(hours=1)
        best = None
        for f in pop['fcst']:
            try:
                ft = datetime.strptime(f['time'], '%Y-%m-%d %H:%M')
            except (KeyError, ValueError):
                continue
            if best is None or abs((ft - target).total_seconds()) < abs((best[0] - target).total_seconds()):
                best = (ft, (f['pmin'] + f['pmax']) / 2)
        if best is None:
            return {'people': None, 'reason': 'no_forecast', 'now': mid, 'time': pop['ppltn_time']}
        drop = max(0.0, mid - best[1])
        return {'people': int(round(drop * self.cfg.alpha)), 'now': mid, 'fcst_1h': best[1],
                'alpha': self.cfg.alpha, 'time': pop['ppltn_time'], 'congest': pop['congest']}

    # ---------- 회차 ----------
    def current_wave(self, area_key: str):
        return self.con.execute('SELECT * FROM waves WHERE area=? AND closed_at IS NULL ORDER BY id DESC LIMIT 1',
                                (area_key,)).fetchone()

    def start_wave(self, area_key: str, origin: str | None = None, people: int | None = None) -> dict:
        a = self.areas.get(area_key)
        if not a:
            raise HubError(404, 'unknown_area', '모르는 지역')
        origin = origin or next(iter(a.origins))
        if origin not in a.origins:
            raise HubError(404, 'unknown_origin', '모르는 출발 지점')
        if people is None:
            people = self.suggest_people(area_key).get('people')
            if people is None:
                raise HubError(409, 'no_demand', '퇴장 인원을 넣어 주세요(실시간 인구 없음)')
        if people < 0:
            raise HubError(422, 'bad_people', '퇴장 인원은 0 이상')
        if not self.time_ok():
            raise HubError(409, 'clock_not_set', '서버 시계가 맞지 않아 회차를 열 수 없음')
        with self.lock:
            self.expire()
            now = self.now()
            with self.tx():
                self.con.execute('UPDATE waves SET closed_at=? WHERE area=? AND closed_at IS NULL', (now, area_key))
            size, free, part, _ = self.capacity(a)
            d = a.dist[origin]
            teams = int(round(people / self.cfg.group))
            comply = int(round(teams * self.cfg.comply))
            p = self.p if self.cfg.reward_mode == 'auto' else replace(self.p, thr=-1.0)
            w = E.plan_wave(teams, comply, size.astype(float), free, d, part, p, rounding='nearest')
            planned_cost = float((w.plan * w.cost).sum())
            with self.tx():
                cur = self.con.execute(
                    'INSERT INTO waves(area, origin, started_at, people, teams, comply, reward_on, loss_none, '
                    'loss_with, unmet, planned_cost, params) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                    (area_key, origin, now, people, teams, comply, int(w.on), w.loss_none, w.loss_with,
                     w.unmet, planned_cost, json.dumps(self.params()['values'])))
                wid = cur.lastrowid
                idx = np.flatnonzero(w.plan)
                self.con.executemany('INSERT INTO alloc VALUES(?,?,?,?,?,?)',
                                     [(wid, a.ids[i], int(w.plan[i]), int(w.plan[i]), float(w.cost[i]), float(d[i]))
                                      for i in idx])
            dbm.backup(self.con, self.cfg.backup_dir, f'afterlight_wave{wid}.db')
            out = self.wave_summary(wid)
            self.emit('wave', area_key, out)
            return out

    def wave_summary(self, wid: int) -> dict:
        w = self.con.execute('SELECT * FROM waves WHERE id=?', (wid,)).fetchone()
        a = self.areas[w['area']]
        alloc = self.con.execute('SELECT * FROM alloc WHERE wave_id=? ORDER BY cost, dist', (wid,)).fetchall()
        return {'id': wid, 'area': w['area'], 'origin': w['origin'], 'started_at': w['started_at'],
                'people': w['people'], 'teams': w['teams'], 'comply': w['comply'], 'reward_on': bool(w['reward_on']),
                'loss_none': w['loss_none'], 'loss_with': w['loss_with'], 'unmet': w['unmet'],
                'planned_cost': w['planned_cost'], 'closed': w['closed_at'] is not None,
                'alloc': [{'store_id': r['store_id'], 'name': self._name(a, r['store_id']), 'planned': r['planned'],
                           'remaining': r['remaining'], 'reward': r['cost'], 'dist': round(r['dist'])} for r in alloc]}

    def _name(self, a: Area, sid: str) -> str:
        r = self.con.execute('SELECT display_name FROM stores WHERE id=?', (sid,)).fetchone()
        return (r and r['display_name']) or a.names[a.index[sid]]

    # ---------- 추천·선택 ----------
    def _store_card(self, a: Area, sid: str, origin: str, reward: float, free: int) -> dict:
        i = a.index[sid]
        d = float(a.dist[origin][i])
        return {'store_id': sid, 'name': self._name(a, sid), 'free': int(free), 'walk_min': max(1, round(d / 67)),
                'dist': round(d), 'reward': round(reward), 'lat': float(a.lat[i]), 'lon': float(a.lon[i])}

    def offers(self, session: str, origin: str) -> dict:
        a = self.area_of_origin(origin)
        with self.lock:
            self.expire()
            now = self.now()
            live = self.con.execute("SELECT * FROM offers WHERE session=? AND status IN ('offered','chosen') "
                                    "ORDER BY created_at DESC LIMIT 1", (session,)).fetchone()
            if live:
                return self.offer_view(live['id'])
            w = self.current_wave(a.key)
            size, free, part, _ = self.capacity(a)
            cards, held = [], None
            if w and w['reward_on']:
                rows = self.con.execute('SELECT * FROM alloc WHERE wave_id=? AND remaining>0', (w['id'],)).fetchall()
                if rows:
                    first = max(rows, key=lambda r: (r['remaining'], -r['cost'], -r['dist']))
                    rest = sorted((r for r in rows if r['store_id'] != first['store_id']),
                                  key=lambda r: (r['cost'], r['dist']))[:2]
                    for r in [first, *rest]:
                        cards.append(self._store_card(a, r['store_id'], origin, r['cost'],
                                                      free[a.index[r['store_id']]]))
                    held = first['store_id']
            else:
                cand = np.flatnonzero(part & (free > 0))
                if len(cand):
                    u = E.utility(size[cand].astype(float), a.dist[origin][cand], self.p)
                    for i in cand[np.argsort(-u)[:3]]:
                        cards.append(self._store_card(a, a.ids[i], origin, 0, free[i]))
            oid = secrets.token_urlsafe(9)
            with self.tx():
                if held:
                    self.con.execute('UPDATE alloc SET remaining=remaining-1 WHERE wave_id=? AND store_id=?',
                                     (w['id'], held))
                self.con.execute(
                    'INSERT INTO offers(id, session, wave_id, area, origin, stores, reward_on, held_store, hold_until, '
                    'status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (oid, session, w['id'] if w else None, a.key, origin, json.dumps(cards, ensure_ascii=False),
                     int(bool(w and w['reward_on'])), held, now + self.cfg.hold_s if held else None,
                     'offered' if cards else 'empty', now))
                if cards:
                    self.emit('offer', a.key, {'offer_id': oid, 'held': held, 'wave_id': w['id'] if w else None})
            return self.offer_view(oid)

    def offer_view(self, oid: str) -> dict:
        o = self.con.execute('SELECT * FROM offers WHERE id=?', (oid,)).fetchone()
        if not o:
            raise HubError(404, 'unknown_offer', '모르는 추천')
        a = self.areas[o['area']]
        return {'offer_id': o['id'], 'status': o['status'], 'reward_on': bool(o['reward_on']),
                'area_name': a.name, 'origin_name': a.origins[o['origin']]['name'],
                'stores': json.loads(o['stores']), 'hold_until': o['hold_until'], 'chosen_store': o['chosen_store'],
                'code': o['code'] if o['status'] in ('chosen', 'visited') else None, 'code_until': o['code_until'],
                'reward': o['reward'], 'server_time': self.now()}

    def _new_code(self) -> str:
        for _ in range(50):
            c = f'{secrets.randbelow(10**6):06d}'
            if not self.con.execute("SELECT 1 FROM offers WHERE code=? AND status='chosen'", (c,)).fetchone():
                return c
        raise HubError(503, 'no_code', '코드를 만들지 못함')

    def choose(self, session: str, oid: str, store_id: str) -> dict:
        with self.lock:
            self.expire()
            o = self.con.execute('SELECT * FROM offers WHERE id=? AND session=?', (oid, session)).fetchone()
            if not o:
                raise HubError(404, 'unknown_offer', '모르는 추천')
            if o['status'] == 'chosen' and o['chosen_store'] == store_id:
                return self.offer_view(oid)
            if o['status'] != 'offered':
                raise HubError(409, 'offer_' + o['status'], '이미 끝난 추천')
            cards = {c['store_id']: c for c in json.loads(o['stores'])}
            if store_id not in cards:
                raise HubError(422, 'not_offered', '추천에 없는 가게')
            now = self.now()
            with self.tx():
                if o['reward_on'] and store_id != o['held_store']:
                    took = self.con.execute('UPDATE alloc SET remaining=remaining-1 WHERE wave_id=? AND store_id=? '
                                            'AND remaining>0', (o['wave_id'], store_id)).rowcount
                    if not took:
                        raise HubError(409, 'taken', '방금 자리가 찼어요. 다른 가게를 골라 주세요')
                    self.con.execute('UPDATE alloc SET remaining=remaining+1 WHERE wave_id=? AND store_id=?',
                                     (o['wave_id'], o['held_store']))
                self.con.execute("UPDATE offers SET status='chosen', chosen_store=?, held_store=?, code=?, "
                                 'code_until=?, reward=? WHERE id=?',
                                 (store_id, store_id if o['reward_on'] else None, self._new_code(),
                                  now + self.cfg.code_ttl_s, cards[store_id]['reward'] if o['reward_on'] else 0, oid))
                self.emit('choose', o['area'], {'offer_id': oid, 'store_id': store_id})
            return self.offer_view(oid)

    def cancel(self, session: str, oid: str) -> dict:
        with self.lock:
            o = self.con.execute('SELECT * FROM offers WHERE id=? AND session=?', (oid, session)).fetchone()
            if not o or o['status'] not in ('offered', 'chosen'):
                raise HubError(409, 'not_active', '진행 중인 추천이 아님')
            self._release(o, 'released')
            return self.offer_view(oid)

    def _release(self, o, status: str):
        with self.tx():
            if o['reward_on'] and o['held_store']:
                self.con.execute('UPDATE alloc SET remaining=remaining+1 WHERE wave_id=? AND store_id=?',
                                 (o['wave_id'], o['held_store']))
            self.con.execute('UPDATE offers SET status=?, done_at=? WHERE id=?', (status, self.now(), o['id']))

    def expire(self) -> int:
        now = self.now()
        with self.lock:
            rows = self.con.execute("SELECT * FROM offers WHERE (status='offered' AND hold_until IS NOT NULL "
                                    "AND hold_until<?) OR (status='chosen' AND code_until<?)", (now, now)).fetchall()
            for o in rows:
                self._release(o, 'expired')
            return len(rows)

    # ---------- 방문 ----------
    def confirm_visit(self, store_id: str, code: str, result: str = 'seated') -> dict:
        if result not in ('seated', 'full'):
            raise HubError(422, 'bad_result', 'result는 seated 또는 full')
        with self.lock:
            self.expire()
            o = self.con.execute("SELECT * FROM offers WHERE code=? AND status='chosen'", (code,)).fetchone()
            if not o:
                old = self.con.execute('SELECT status FROM offers WHERE code=? ORDER BY created_at DESC LIMIT 1',
                                       (code,)).fetchone()
                if old and old['status'] in ('visited', 'full'):
                    raise HubError(409, 'already_used', '이미 쓴 코드')
                if old and old['status'] == 'expired':
                    raise HubError(409, 'expired', '시간이 지난 코드')
                raise HubError(404, 'unknown_code', '없는 코드')
            if o['chosen_store'] != store_id:
                raise HubError(409, 'wrong_store', '다른 가게를 고른 코드')
            now = self.now()
            amount = o['reward'] if result == 'seated' else 0
            with self.tx():
                self.con.execute('UPDATE offers SET status=?, done_at=? WHERE id=?',
                                 ('visited' if result == 'seated' else 'full', now, o['id']))
                if amount:
                    self.con.execute('INSERT INTO ledger(session, offer_id, store_id, wave_id, amount, ts) '
                                     'VALUES(?,?,?,?,?,?)', (o['session'], o['id'], store_id, o['wave_id'], amount, now))
                out = {'offer_id': o['id'], 'store_id': store_id, 'result': result, 'reward': amount}
                self.emit('visit', o['area'], out)
            return out

    def wallet(self, session: str) -> dict:
        rows = self.con.execute('SELECT * FROM ledger WHERE session=? ORDER BY ts', (session,)).fetchall()
        return {'balance': sum(r['amount'] for r in rows), 'entries': [dict(r) for r in rows]}

    # ---------- 상황판·지표 ----------
    def kpis(self, area_key: str) -> dict:
        w = self.current_wave(area_key)
        if not w:
            w = self.con.execute('SELECT * FROM waves WHERE area=? ORDER BY id DESC LIMIT 1', (area_key,)).fetchone()
        if not w:
            return {'wave': None}
        rows = self.con.execute("SELECT status, chosen_store, stores FROM offers WHERE wave_id=? AND status!='empty'",
                                (w['id'],)).fetchall()
        st = {}
        for r in rows:
            st[r['status']] = st.get(r['status'], 0) + 1
        chose = [r for r in rows if r['status'] in ('chosen', 'visited', 'full')]
        far = sum(1 for r in chose for c in json.loads(r['stores'])
                  if c['store_id'] == r['chosen_store'] and c['dist'] > self.cfg.far_m)
        paid = self.con.execute('SELECT COALESCE(SUM(amount),0) FROM ledger WHERE wave_id=?', (w['id'],)).fetchone()[0]
        g, teams = self.cfg.group, max(w['teams'], 1)
        gain = (w['loss_none'] - w['loss_with']) * g * self.cfg.ticket
        done = st.get('visited', 0) + st.get('full', 0)
        return {'wave': w['id'], 'reward_on': bool(w['reward_on']), 'people': w['people'], 'teams': w['teams'],
                'loss_rate_none': w['loss_none'] / teams, 'loss_rate_with': w['loss_with'] / teams,
                'far_share': far / len(chose) if chose else None,
                'full_rate': st.get('full', 0) / done if done else None,
                'reward_paid': paid, 'planned_cost': w['planned_cost'],
                'sales_per_won': gain / w['planned_cost'] if w['planned_cost'] else None,
                'visits': st.get('visited', 0), 'offers': len(rows), 'status': st}

    def board_stores(self, area_key: str) -> dict:
        a = self.areas[area_key]
        o = next(iter(a.origins))
        return {'area': area_key, 'name': a.name, 'origins': list(a.origins.values()),
                'walk': self.cfg.walk, 'far_m': self.cfg.far_m,
                'stores': [{'id': a.ids[i], 'name': a.names[i], 'lat': float(a.lat[i]), 'lon': float(a.lon[i]),
                            'dist': round(float(a.dist[o][i]))} for i in range(len(a.ids))]}

    def board_state(self, area_key: str) -> dict:
        a = self.areas[area_key]
        size, free, part, fresh = self.capacity(a)
        w = self.current_wave(area_key)
        alloc = {}
        if w:
            for r in self.con.execute('SELECT * FROM alloc WHERE wave_id=?', (w['id'],)):
                alloc[r['store_id']] = (r['planned'], r['remaining'])
        virt = self.virtual_mask(a) if self.cfg.virtual_part > 0 else np.zeros(len(size), bool)
        live = {}
        for i in np.flatnonzero(part | fresh):
            live[a.ids[i]] = {'size': int(size[i]), 'free': int(free[i]), 'part': bool(part[i]),
                              'fresh': bool(fresh[i]), 'virtual': bool(virt[i] and part[i] and not fresh[i])}
        for sid, (pl, rem) in alloc.items():
            i = a.index[sid]
            live.setdefault(sid, {'size': int(size[i]), 'free': int(free[i]), 'part': True, 'fresh': bool(fresh[i]),
                                  'virtual': bool(virt[i])})
            live[sid] |= {'planned': pl, 'remaining': rem}
        moves = []
        if w:
            for r in self.con.execute("SELECT chosen_store, status, origin FROM offers WHERE wave_id=? AND "
                                      "status IN ('chosen','visited','full')", (w['id'],)):
                i = a.index[r['chosen_store']]
                moves.append({'store_id': r['chosen_store'], 'status': r['status'], 'origin': r['origin'],
                              'lat': float(a.lat[i]), 'lon': float(a.lon[i])})
        log = [dict(r) | {'payload': json.loads(r['payload'])} for r in self.con.execute(
            'SELECT id, ts, type, payload FROM events WHERE area=? ORDER BY id DESC LIMIT 30', (area_key,))]
        return {'area': area_key, 'now': self.now(), 'wave': self.wave_summary(w['id']) if w else None,
                'kpi': self.kpis(area_key), 'stores': live, 'suggest': self.suggest_people(area_key),
                'population': {p: self.population(p) for p in a.places}, 'log': log,
                'replay': self.replay_info(), 'moves': moves, 'series': self.series(a.event_place),
                'name': a.name, 'last_collect': self.con.execute('SELECT MAX(ts) FROM population').fetchone()[0],
                'params': self.params()['values'], 'time_ok': self.time_ok()}

    def series(self, place: str, hours: int = 3) -> dict:
        """퇴장 물결 그래프: 최근 실측(중앙값)과 마지막 실측의 서울시 예측."""
        last = self.population(place)
        if not last:
            return {'place': place, 'obs': [], 'fcst': []}
        t1 = datetime.strptime(last['ppltn_time'], '%Y-%m-%d %H:%M')
        lo, hi = (t1 - timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M'), (t1 + timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M')
        obs = [{'t': r['ppltn_time'], 'v': (r['pmin'] + r['pmax']) / 2} for r in self.con.execute(
            'SELECT ppltn_time, pmin, pmax FROM population WHERE place=? AND ppltn_time BETWEEN ? AND ? '
            'ORDER BY ppltn_time', (place, lo, last['ppltn_time']))]
        fc = [{'t': f['time'], 'v': (f['pmin'] + f['pmax']) / 2} for f in last['fcst']
              if f.get('time') and last['ppltn_time'] < f['time'] <= hi]
        return {'place': place, 'obs': obs, 'fcst': sorted(fc, key=lambda x: x['t'])}

    def report(self, wave_id: int) -> dict:
        w = self.con.execute('SELECT * FROM waves WHERE id=?', (wave_id,)).fetchone()
        if not w:
            raise HubError(404, 'unknown_wave', '모르는 회차')
        return {'wave': self.wave_summary(wave_id), 'kpi': self.kpis(w['area'])
                if self.current_wave(w['area']) and self.current_wave(w['area'])['id'] == wave_id else None}

    # ---------- 재생·초기화 ----------
    def replay_time(self) -> str:
        t0, rec0, speed = self.replay
        base = datetime.strptime(rec0, '%Y-%m-%d %H:%M')
        return (base + timedelta(seconds=(self.now() - t0) * speed)).strftime('%Y-%m-%d %H:%M')

    def replay_info(self):
        return {'on': True, 'time': self.replay_time(), 'speed': self.replay[2]} if self.replay else {'on': False}

    def start_replay(self, rec_start: str, speed: float = 1.0) -> dict:
        datetime.strptime(rec_start, '%Y-%m-%d %H:%M')
        self.replay = (self.now(), rec_start, float(speed))
        self.emit('replay', None, self.replay_info())
        return self.replay_info()

    def stop_replay(self) -> dict:
        self.replay = None
        self.emit('replay', None, {'on': False})
        return {'on': False}

    def reset_demo(self) -> dict:
        with self.lock, self.tx():
            for t in ('alloc', 'offers', 'ledger', 'waves', 'events'):
                self.con.execute(f'DELETE FROM {t}')
            self.con.execute('UPDATE stores SET used_tables=demo_used, used_at=? WHERE total_tables IS NOT NULL',
                             (self.now(),))
            self.con.execute('UPDATE devices SET last_seq=-1')
        self.emit('reset', None, {})
        return {'ok': True}

    # ---------- 상태 ----------
    def health(self) -> dict:
        last = self.con.execute('SELECT MAX(ts) FROM population').fetchone()[0]
        return {'ok': True, 'time': self.now(), 'kst': _kst(self.now()).isoformat(timespec='seconds'),
                'time_ok': self.time_ok(), 'time_synced': os.path.exists('/run/systemd/timesync/synchronized'),
                'last_collect': last, 'areas': {k: len(a.ids) for k, a in self.areas.items()},
                'replay': self.replay_info()}
