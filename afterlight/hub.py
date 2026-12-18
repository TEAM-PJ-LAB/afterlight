"""허브 서비스: 가게·회차·추천·코드·방문·원장. 모든 상태 변경은 이 클래스 하나를 거친다.

단위는 테이블(팀)이다. 사람 수는 평균 일행 g로 바꾼다.
한 프로세스 안에서 잠금 하나로 직렬화한다(가게 2,000곳·동시 100명 규모라 충분하다).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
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
          'virtual_part': (0.0, 1.0), 'booth': (0.0, 1.0), 'min_return': (0.0, 10.0)}
MODES = ('auto', 'always')
LOSS_MODELS = ('prd', 'stochastic')     # 이탈 계산: PRD 식(평균 수요) / 난수 반영 기대값
ALLOC_MODES = ('prd', 'effective')       # 배분: PRD(싼 가게부터 상한까지) / 효과 기준(보상 1원당 min_return원 이상만)


class HubError(Exception):
    def __init__(self, status: int, code: str, msg: str = ''):
        super().__init__(code)
        self.status, self.code, self.msg = status, code, msg or code


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _r(x: float) -> int:
    """PRD의 '반올림'(0.5는 올림). 파이썬 round()는 0.5를 짝수 쪽으로 보내(round(2.5)=2) 쓰지 않는다.
    가게 좌석 추정의 np.round는 sim2.py와 같아야 하므로(T1) 그대로 둔다."""
    return int(math.floor(x + 0.5 + 1e-9))      # 50 × 0.29 = 14.4999…98 같은 부동소수 오차를 0.5로 본다


def _num(v) -> float | None:
    """JSON 숫자(또는 숫자 문자열)를 float로. 없으면 None, 숫자가 아니면 422."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        if isinstance(v, bool):
            raise ValueError
        f = float(v)
    except (TypeError, ValueError):
        raise HubError(422, 'bad_number', f'숫자가 아님: {v}') from None
    if not math.isfinite(f):
        raise HubError(422, 'bad_number', f'숫자가 아님: {v}')
    return f


def _kst(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, KST)


_HHMM = re.compile(r'^\s*(\d{1,2})\s*(?:[:시.]\s*(\d{1,2})?\s*분?)?\s*$')


def _hhmm(v: str | None) -> str | None:
    """'9' '9:0' '09:00' '21시' '21시 30분' '2130' → 'HH:MM'. 24:00은 하루 끝으로 받는다. 못 읽으면 None."""
    if v is None:
        return None
    t = str(v).strip()
    if re.fullmatch(r'\d{3,4}', t):
        t = f'{t[:-2]}:{t[-2:]}'
    m = _HHMM.match(t)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if (h, mi) == (24, 0):
        return '24:00'
    if h > 23 or mi > 59:
        return None
    return f'{h:02d}:{mi:02d}'


def _open_now(open_from: str | None, open_to: str | None, ts: float) -> bool:
    """'HH:MM' 두 개. 자정을 넘는 영업(17:00~02:00)도 된다. 시작 = 끝이면 24시간 영업.
    등록이 없거나 읽을 수 없으면 닫힌 것으로 본다."""
    f, t = _hhmm(open_from), _hhmm(open_to)
    if not f or not t:
        return False
    if f == t or (f == '00:00' and t == '24:00'):
        return True
    now = _kst(ts).strftime('%H:%M')
    if f <= t:
        return f <= now < t
    return now >= f or now < t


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

    def name_of(self, sid: str) -> str:
        """가게 원본 이름. 가게 목록을 바꿔 목록에서 빠진 등록 가게면 id를 그대로 보인다."""
        i = self.index.get(sid)
        return self.names[i] if i is not None else sid
    vkey: np.ndarray         # 가상 참여 선정용 고정 값(가게 id SHA-256 → 0~1)
    night_q: np.ndarray = None   # 밤에도 영업 중일 비율(업태별, tools/night_open.py). 없으면 1


class Hub:
    def __init__(self, cfg: Settings, clock=time.time):
        self.cfg, self._raw_clock = cfg, clock
        self.clock_offset = self._load_clock_offset()
        self.now = self._now
        self.defaults = {k: getattr(cfg, k) for k in (*PARAMS, 'reward_mode', 'loss_model', 'alloc_mode')}
        self._load_params()
        self.min_clock = datetime.strptime(cfg.min_clock, '%Y-%m-%d %H:%M').replace(tzinfo=KST).timestamp()
        self.lock = threading.RLock()
        self.sinks = []
        self.con = dbm.LockedCon(dbm.connect(cfg.db_path), self.lock)
        self.areas = self._load_areas()
        self.replay = None   # (실제 시작 시각, 녹화 시작 시각 'YYYY-MM-DD HH:MM', 배속)
        if cfg.replay_start:  # 서버를 켜자마자 녹화의 이 시각부터 재생(예: 행사 끝난 직후 시연)
            self.start_replay(cfg.replay_start, 1.0)

    @contextmanager
    def tx(self, durable: bool = False):
        """한 묶음을 원자적으로 쓴다(자동 커밋 연결 위에 BEGIN IMMEDIATE). 잠금을 묶음 끝까지 쥔다.

        durable=True(지급·회차 배정·가게 등록·단말 연결): 디스크에 확정 기록(synchronous=FULL)한다. WAL에서는
        이 확정 기록이 그 앞의 모든 기록까지 함께 디스크로 내보낸다. 나머지(추천 잡기·선택·테이블 +/−)는
        보통 기록이라 SD 카드 확정 기록(10~30ms)을 기다리지 않는다. 전원이 갑자기 빠지면 마지막 몇 초의
        잡기·선택만 사라질 수 있고(2분·15분 안에 저절로 풀리는 것), 확정된 지급은 잃지 않는다(PRD 저장 요구의 목적)."""
        with self.lock:
            if durable:
                self.con.execute('PRAGMA synchronous=FULL')
            try:
                self.con.execute('BEGIN IMMEDIATE')
                try:
                    yield
                except BaseException:
                    self.con.execute('ROLLBACK')
                    raise
                self.con.execute('COMMIT')
            finally:
                if durable:
                    self.con.execute('PRAGMA synchronous=NORMAL')

    # ---------- 적재 ----------
    def _load_areas(self) -> dict:
        import os
        areas = json.load(open(os.path.join(self.cfg.data_dir, 'areas.json'), encoding='utf-8'))
        stores = json.load(open(os.path.join(self.cfg.data_dir, 'stores.json'), encoding='utf-8'))
        only = [o.strip() for o in self.cfg.origins.split(',') if o.strip()]
        if only:   # 출발 지점(QR 장소)을 이것만 쓴다. 남는 출발 지점이 없는 지역은 통째로 뺀다
            areas = {k: {**a, 'origins': [o for o in a['origins'] if o['id'] in only]} for k, a in areas.items()}
            areas = {k: a for k, a in areas.items() if a['origins']}
            if not areas:
                raise ValueError(f'AFTERLIGHT_ORIGINS={self.cfg.origins}: 그런 출발 지점이 없음(예: ddp)')
        wp = os.path.join(self.cfg.data_dir, 'walk.json')
        try:
            walk_net = json.load(open(wp, encoding='utf-8')) if self.cfg.use_walk_net and os.path.exists(wp) else {}
        except (OSError, ValueError):
            walk_net = {}
        self.walk_src = {}
        np_ = os.path.join(self.cfg.data_dir, 'night_open.json')
        try:
            night = json.load(open(np_, encoding='utf-8')) if os.path.exists(np_) else None
        except (OSError, ValueError):
            night = None
        self.night_src = night.get('source') if night else None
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
                dist={o['id']: self._walk_dist(walk_net.get(key, {}).get(o['id'], {}), ids,
                                               np.hypot(x - o['x'], y - o['y']) * self.cfg.walk, (key, o['id']))
                      for o in a['origins']},
                origins={o['id']: o for o in a['origins']}, places=a['places'], event_place=a['event_place'],
                index={sid: i for i, sid in enumerate(ids)},
                night_q=np.array([float(night['by_type'].get(s.get('type') or '', night.get('default', 1.0)))
                                  if night else 1.0 for s in st]),
                vkey=np.array([int(hashlib.sha256(s.encode()).hexdigest()[:8], 16) / 2**32 for s in ids]))
            with self.tx():
                self.con.executemany('INSERT OR IGNORE INTO stores(id, area) VALUES(?, ?)', [(s, key) for s in ids])
        return out

    def _walk_dist(self, net: dict, ids, straight: np.ndarray, tag) -> np.ndarray:
        """도로망 도보 거리(tools/walk_dist.py가 노트북에서 계산)가 있으면 그것, 없는 가게는 직선 × 1.3."""
        if not net:
            self.walk_src[tag] = 'straight'
            return straight
        d = np.array([float(net.get(s, np.nan)) for s in ids])
        miss = np.isnan(d)
        d[miss] = straight[miss]
        self.walk_src[tag] = f'network({len(ids) - int(miss.sum())}/{len(ids)})'
        return d

    @property
    def booth(self) -> bool:
        return self.cfg.booth >= 0.5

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
                'ranges': {k: list(r) for k, r in PARAMS.items()}, 'modes': list(MODES),
                'choices': {'reward_mode': list(MODES), 'loss_model': list(LOSS_MODELS), 'alloc_mode': list(ALLOC_MODES)}}

    def set_params(self, changes: dict, reset: bool = False) -> dict:
        new = dict(self.defaults) if reset else {k: getattr(self.cfg, k) for k in self.defaults}
        for k, v in (changes or {}).items():
            if k == 'reward_mode':
                if v not in MODES:
                    raise HubError(422, 'bad_param', f'reward_mode는 {MODES} 중 하나')
                new[k] = v
                continue
            if k == 'loss_model':
                if v not in LOSS_MODELS:
                    raise HubError(422, 'bad_param', f'loss_model은 {LOSS_MODELS} 중 하나')
                new[k] = v
                continue
            if k == 'alloc_mode':
                if v not in ALLOC_MODES:
                    raise HubError(422, 'bad_param', f'alloc_mode는 {ALLOC_MODES} 중 하나')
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

    # ---------- 시계(파이 4는 시계 배터리가 없다) ----------
    def _offset_path(self) -> str:
        # 콘솔에서 바꾼 파라미터와 같은 곳(파이에서는 data/). 테스트·시험 회차는 임시 폴더라 실제 파일을 건드리지 않는다
        return os.path.join(os.path.dirname(os.path.abspath(self.cfg.params_path)), 'clock_offset.json')

    def _ntp_synced(self) -> bool:
        return os.path.exists('/run/systemd/timesync/synchronized')

    def _load_clock_offset(self) -> float:
        """운영자가 맞춘 시계 보정값. 시스템 시계가 NTP로 맞춰졌으면 보정을 버린다(이중 보정 방지)."""
        if self._ntp_synced():
            return 0.0
        try:
            return float(json.load(open(self._offset_path(), encoding='utf-8'))['offset'])
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0

    def _now(self) -> float:
        # 이중 보정 방지(_load_clock_offset와 같은 규칙)를 시작 때만이 아니라 늘 지킨다: 운영자가 보정한 뒤
        # 인터넷이 붙어 NTP가 시스템 시계를 맞추면, 보정값은 맞추기 전 시계 기준이라 더하면 그만큼 틀린다.
        # 보정값이 없으면(평소) 아무것도 확인하지 않는다.
        if self.clock_offset and self._ntp_synced():
            self._drop_clock_offset()
        return self._raw_clock() + self.clock_offset

    def _drop_clock_offset(self) -> None:
        self.clock_offset = 0.0
        try:                                   # 다음에 NTP 없이 켜질 때 지난 보정값을 다시 쓰지 않게 지운다
            os.remove(self._offset_path())
        except OSError:
            pass

    def set_clock(self, epoch: float) -> dict:
        """운영자 폰·노트북의 지금 시각(epoch 초)으로 허브 시계를 맞춘다. 인터넷이 없어 NTP가 안 될 때만 쓴다."""
        if self._ntp_synced():
            raise HubError(409, 'clock_synced', '허브 시계가 이미 인터넷 시각(NTP)으로 맞아 있어 보정하지 않음')
        try:
            epoch = float(epoch)
        except (TypeError, ValueError):
            raise HubError(422, 'bad_time', '시각(epoch 초)이 숫자가 아님') from None
        if not math.isfinite(epoch) or epoch < self.min_clock:
            raise HubError(422, 'bad_time', '맞추려는 시각이 너무 이르다')
        off = epoch - self._raw_clock()
        self.clock_offset = 0.0 if abs(off) < 2 else off
        tmp = self._offset_path() + '.tmp'
        json.dump({'offset': self.clock_offset, 'set_at': epoch}, open(tmp, 'w', encoding='utf-8'))
        os.replace(tmp, self._offset_path())
        self.emit('clock', None, {'offset': self.clock_offset})
        return {'offset': self.clock_offset, 'kst': _kst(self.now()).isoformat(timespec='seconds')}

    def disk_ms(self) -> float:
        """디스크 확정 쓰기 1번에 걸리는 시간(ms, 3번 평균, 60초 기억). SD 카드가 느리면 동시 접속 때 줄이 선다."""
        c = getattr(self, '_disk_cache', None)
        if c and time.monotonic() - c[0] < 60:
            return c[1]
        self.con.execute('CREATE TABLE IF NOT EXISTS diag(k TEXT PRIMARY KEY, v REAL)')
        t = time.perf_counter()
        for _ in range(3):
            with self.tx(durable=True):
                self.con.execute("INSERT OR REPLACE INTO diag VALUES('disk', ?)", (time.time(),))
        ms = (time.perf_counter() - t) / 3 * 1000
        self._disk_cache = (time.monotonic(), ms)
        return ms

    def time_ok(self) -> bool:
        return self.now() >= self.min_clock

    # ---------- 이벤트 ----------
    def emit(self, type_: str, area: str | None, payload: dict):
        self.con.execute('INSERT INTO events(ts, type, area, payload) VALUES(?,?,?,?)',
                         (self.now(), type_, area, json.dumps(payload, ensure_ascii=False)))
        for s in self.sinks:
            try:                               # 화면 알림이 실패해도 그 묶음(지급 등)은 확정되어야 한다
                s(type_, area, payload)
            except Exception:  # noqa: BLE001
                pass

    # ---------- 가게 상태 ----------
    def _store_rows(self, area: Area) -> dict:
        rows = self.con.execute('SELECT * FROM stores WHERE area=? AND (participating=1 OR total_tables IS NOT NULL)',
                                (area.key,)).fetchall()
        # 가게 목록(stores.json)을 새 데이터로 바꿔 목록에서 빠진 등록 가게는 건너뛴다(없으면 회차·추천 전체가 멈춘다)
        return {r['id']: r for r in rows if r['id'] in area.index}

    def capacity(self, area: Area):
        """(size, free, part, fresh). 사장님 입력이 유효하면 그 값, 아니면 면적 추정."""
        now = self.now()
        size = area.tables_est.copy()
        q = area.night_q if area.night_q is not None else 1.0
        # 사장님 입력이 없는 가게: 빈 테이블 = ⌊크기 × (1 − 점유) × 밤 영업 비율⌋ (비율 파일이 없으면 1 → PRD 그대로)
        free = np.floor(size * (1 - self.cfg.occ) * q + 1e-9).astype(int)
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
            is_open = _open_now(r['open_from'], r['open_to'], now)
            if r['total_tables'] and not is_open:
                # 사장님이 등록한 오늘 영업시간 밖 = 지금 받을 수 있는 자리가 없다(사장님 입력 그대로, 추정 아님).
                # 손님이 가게를 고르는 방식(자연 선택)은 그대로 두고 빈 테이블 값만 바로잡는다. PRD_CHANGES 16
                free[i] = 0
            part[i] = bool(r['participating']) and bool(r['total_tables']) and is_open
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
        if total > 500:
            raise HubError(422, 'bad_total', '전체 테이블 수가 너무 큼(500 이하)')
        f, t = _hhmm(open_from), _hhmm(open_to)
        if not f or not t:
            raise HubError(422, 'bad_hours', f'영업시간을 읽을 수 없음: {open_from} ~ {open_to} (예: 17:00, 02:00)')
        open_from, open_to = f, t
        with self.lock:
            r = self.con.execute('SELECT * FROM stores WHERE id=?', (store_id,)).fetchone()
            if not r:
                raise HubError(404, 'unknown_store', '모르는 가게')
            token = secrets.token_urlsafe(12)
            used = min(max(0, used if used is not None else (r['used_tables'] or 0)), total)
            with self.tx(durable=True):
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
        if tot > 500:
            raise HubError(422, 'bad_total', '전체 테이블 수가 너무 큼(500 이하)')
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
        st = {'store_id': store_id, 'name': r['display_name'] or a.name_of(store_id),
              'total': r['total_tables'], 'used': r['used_tables'],
              'free': (r['total_tables'] or 0) - (r['used_tables'] or 0), 'applied_at': self.now()}
        self.emit('tables', r['area'], st)
        return st

    # ---------- 단말 ----------
    def bind_device(self, device_id: str, store_id: str, token: str | None = None) -> dict:
        """단말을 가게에 묶는다. token을 주면 그 값을 쓴다: 펌웨어 config.h의 DEVICE_TOKEN과 같게 두면
        다시 묶어도 펌웨어를 다시 올릴 필요가 없다. token 없이 이미 있는 단말을 다시 묶으면 토큰은 그대로 두고
        가게만 바꾼다(예전에는 새 토큰을 뽑아, 콘솔에서 '단말 연결'을 누르는 순간 단말이 401로 끊겼다).
        처음 묶는 단말에 token이 없으면 새로 뽑는다."""
        if token is not None and not re.fullmatch(r'[A-Za-z0-9_\-]{12,64}', token):
            raise HubError(422, 'bad_token', '단말 토큰은 영문·숫자·_·- 12~64자')
        with self.lock:
            if not self.con.execute('SELECT 1 FROM stores WHERE id=?', (store_id,)).fetchone():
                raise HubError(404, 'unknown_store', '모르는 가게')
            old = self.con.execute('SELECT token_hash FROM devices WHERE id=?', (device_id,)).fetchone()
            # 토큰 없이, 또는 같은 토큰으로 다시 묶으면 같은 단말이다: 토큰·seq 기록을 그대로 둔다(seq를 지우면
            # 응답을 못 받아 다시 보낸 마지막 누름이 한 번 더 반영된다). 다른 토큰이면 새 단말로 보고 seq를 지운다.
            kept = old is not None and (token is None or secrets.compare_digest(old['token_hash'], _h(token)))
            with self.tx(durable=True):
                if kept:
                    self.con.execute('UPDATE devices SET store_id=? WHERE id=?', (store_id, device_id))
                else:
                    token = token or secrets.token_urlsafe(16)          # 처음 묶는 단말이거나 토큰이 바뀜
                    self.con.execute('INSERT INTO devices(id, token_hash, store_id) VALUES(?,?,?) '
                                     'ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash, '
                                     'store_id=excluded.store_id, last_seq=-1', (device_id, _h(token), store_id))
            return {'device_id': device_id, 'store_id': store_id, 'token': token, 'kept': kept}   # 토큰 없이 유지면 None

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
            # 단말은 seq를 플래시에 저장하고 대기열 맨 앞만 같은 seq로 다시 보낸다. 그래서 진짜 중복은
            # 'seq = 마지막으로 받은 seq'뿐이다. 더 작은 seq는 펌웨어를 다시 올리거나 저장소가 지워져
            # 번호가 처음부터 다시 시작된 것이므로, 버리지 않고 받아서 기준을 새 번호로 바꾼다.
            if seq == dev['last_seq']:
                st = self.device_state(device_id, token)
                return {'store_id': dev['store_id'], 'name': st['store'], 'total': st['total'], 'used': st['used'],
                        'free': (st['total'] or 0) - (st['used'] or 0), 'duplicate': True}
            with self.tx():
                self._apply_tables(dev['store_id'], None, delta, None)
                self.con.execute('UPDATE devices SET last_seq=?, seen_at=? WHERE id=?', (seq, self.now(), device_id))
                return {**self._emit_tables(dev['store_id']), 'duplicate': False}

    def device_set(self, device_id: str, token: str, used: int | None, total: int | None) -> dict:
        """단말이 숫자를 통째로 보낸다(ESP8266 단말: 처음엔 사용 중 수, 나중에 전체 테이블 수).
        같은 값을 다시 보내도 결과가 같으므로 seq 중복 검사는 하지 않는다.
        사용 중만 왔는데 전체가 아직 없거나 더 작으면, 전체를 사용 중과 같게 둔다(빈자리 0 = 추천 안 함).
        뒤에 진짜 전체 수가 오면 그때 빈자리가 생긴다. 전체만 줄면 사용 중은 전체로 잘린다."""
        if used is None and total is None:
            raise HubError(422, 'nothing_to_set', 'used나 total 중 하나는 보내야 함')
        if used is not None and not 0 <= used <= 500:
            raise HubError(422, 'bad_used', '사용 중은 0~500')
        if total is not None and not 1 <= total <= 500:
            raise HubError(422, 'bad_total', '전체 테이블 수는 1~500')
        with self.lock:
            dev = self._device(device_id, token)
            r = self.con.execute('SELECT total_tables FROM stores WHERE id=?', (dev['store_id'],)).fetchone()
            if total is None and used is not None and (not r['total_tables'] or used > r['total_tables']):
                total = max(used, 1)
            if total is not None and used is not None and used > total:
                raise HubError(422, 'used_over_total', '사용 중은 전체 이하')
            with self.tx():
                self._apply_tables(dev['store_id'], used, None, total)
                self.con.execute('UPDATE devices SET seen_at=? WHERE id=?', (self.now(), device_id))
                return {**self._emit_tables(dev['store_id']), 'duplicate': False}

    def device_state(self, device_id: str, token: str) -> dict:
        dev = self._device(device_id, token)
        r = self.con.execute('SELECT * FROM stores WHERE id=?', (dev['store_id'],)).fetchone()
        a = self.areas[r['area']]
        incoming = self.con.execute("SELECT COUNT(*) FROM offers WHERE chosen_store=? AND status='chosen'",
                                    (r['id'],)).fetchone()[0]
        w = self.current_wave(a.key)
        self.con.execute('UPDATE devices SET seen_at=? WHERE id=?', (self.now(), device_id))
        return {'store': r['display_name'] or a.name_of(r['id']), 'total': r['total_tables'],
                'used': r['used_tables'], 'incoming': incoming, 'wave_on': bool(w and w['reward_on'])}

    # ---------- ESP8266 단말 QR 연결 (docs/DEVICE_SETUP_API.md v1.0) ----------
    SETUP_CHARS = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'     # 0·O·1·I 제외(단말이 QR 영숫자 모드로 담는다)
    PENDING_TTL_S = 86400                                # 연결 대기 24시간
    TOKEN_TTL_S = 600                                    # 평문 단말 토큰은 설정 끝난 뒤 10분만 보관
    REPORT_FIELDS = ('device_id', 'store_id', 'seq', 'event', 'used', 'total', 'free', 'turnaway',
                     'lat', 'lon', 'rssi', 'uptime_s', 'fw')

    def reports_path(self) -> str:
        # 콘솔 파라미터 파일과 같은 곳(파이에서는 data/). 테스트·시험 회차는 임시 폴더라 실제 파일을 건드리지 않는다
        return os.path.join(os.path.dirname(os.path.abspath(self.cfg.params_path)), 'device_reports.csv')

    def _expire_pending(self):
        """트랜잭션 밖에서 부른다. 10분 지난 평문 토큰을 지우고, 받아 가지 못한 설정·24시간 지난 대기를 만료로."""
        now = self.now()
        with self.tx():
            self.con.execute('UPDATE pending_devices SET token_plain=NULL WHERE token_plain IS NOT NULL AND ready_at<?',
                             (now - self.TOKEN_TTL_S,))
            # 휴대폰 설정은 끝났는데 단말이 10분 안에 받아 가지 못함 → 단말은 404를 받고 다시 인사해 새 QR을 띄운다
            self.con.execute("UPDATE pending_devices SET status='expired' WHERE status='ready' AND token_plain IS NULL")
            self.con.execute("UPDATE pending_devices SET status='expired' WHERE status='waiting_store' AND created_at<?",
                             (now - self.PENDING_TTL_S,))

    def _new_setup_code(self) -> str:
        for _ in range(50):
            c = ''.join(secrets.choice(self.SETUP_CHARS) for _ in range(6))
            if not self.con.execute('SELECT 1 FROM pending_devices WHERE code=?', (c,)).fetchone():
                return c
        raise HubError(503, 'no_code', '연결 코드를 만들지 못함')

    def device_hello(self, device_id: str, claim: str, fw: str = '', display: bool = False) -> dict:
        """같은 단말·같은 claim이면 같은 코드. claim이 바뀌면(공장 초기화) 이 단말의 대기를 닫고 새 코드."""
        if not re.fullmatch(r'[a-z0-9-]{3,40}', device_id or ''):
            raise HubError(422, 'bad_device_id', '단말 id는 소문자·숫자·- 3~40자')
        if not re.fullmatch(r'[A-Za-z0-9]{10,64}', claim or ''):
            raise HubError(422, 'bad_claim', '연결 비밀값은 영문·숫자 10~64자')
        fw, ch = str(fw or '')[:40], _h(claim)
        with self.lock:
            self._expire_pending()
            now = self.now()
            r = self.con.execute("SELECT * FROM pending_devices WHERE device_id=? AND claim_hash=? AND "
                                 "(status IN ('waiting_store','ready') OR (status='delivered' AND token_plain IS NOT NULL)) "
                                 'ORDER BY created_at DESC LIMIT 1', (device_id, ch)).fetchone()
            if r:
                self.con.execute('UPDATE pending_devices SET seen_at=?, fw=?, display=? WHERE code=?',
                                 (now, fw, int(bool(display)), r['code']))
                return {'code': r['code'], 'status': r['status']}
            with self.tx():
                self.con.execute("UPDATE pending_devices SET token_plain=NULL, status=CASE WHEN status IN "
                                 "('waiting_store','ready') THEN 'expired' ELSE status END WHERE device_id=?", (device_id,))
                code = self._new_setup_code()
                self.con.execute('INSERT INTO pending_devices(device_id, claim_hash, code, fw, display, status, '
                                 'created_at, seen_at) VALUES(?,?,?,?,?,?,?,?)',
                                 (device_id, ch, code, fw, int(bool(display)), 'waiting_store', now, now))
                self.emit('device', None, {'status': 'waiting_store'})     # 공개 스트림이라 코드는 넣지 않는다
            return {'code': code, 'status': 'waiting_store'}

    def _pending(self, code: str):
        self._expire_pending()
        r = self.con.execute('SELECT * FROM pending_devices WHERE code=?', (str(code or '').strip().upper(),)).fetchone()
        if not r:
            raise HubError(404, 'unknown_setup_code', '연결 코드를 찾을 수 없음. 단말 화면의 QR을 다시 찍어 주세요')
        return r

    def _setup_open(self, code: str):
        r = self._pending(code)
        if r['status'] == 'expired':
            raise HubError(410, 'setup_expired', '연결 코드가 만료됨. 단말을 껐다 켜면 새 QR이 나와요')
        if r['status'] == 'delivered':
            raise HubError(409, 'setup_done', '이미 설정이 끝난 단말')
        return r

    def setup_info(self, code: str) -> dict:
        with self.lock:
            r = self._pending(code)
        return {'device_id': r['device_id'], 'fw': r['fw'], 'display': bool(r['display']), 'status': r['status']}

    def setup_status(self, code: str) -> dict:
        with self.lock:
            return {'status': self._pending(code)['status']}

    def _store_pos(self, a: Area, sid: str):
        i = a.index.get(sid)
        return (float(a.lat[i]), float(a.lon[i])) if i is not None else (None, None)

    def setup_store(self, code: str, store_code: str) -> dict:
        with self.lock:
            self._setup_open(code)
            s = self.store_by_token(str(store_code or '').strip())
            a = self.areas[s['area']]
            lat, lon = self._store_pos(a, s['id'])
            return {'store_id': s['id'], 'name': s['display_name'] or a.name_of(s['id']), 'area': s['area'],
                    'area_name': a.name, 'lat': lat, 'lon': lon, 'total': s['total_tables'], 'used': s['used_tables']}

    def setup_complete(self, code: str, store_code: str, lat, lon, accuracy_m, total: int | None,
                       used: int | None) -> dict:
        if total is None or not 1 <= total <= 500:
            raise HubError(422, 'bad_total', '전체 테이블 수는 1~500')
        used = 0 if used is None else used
        if not 0 <= used <= total:
            raise HubError(422, 'used_over_total', '사용 중은 0 이상, 전체 이하')
        lat, lon, acc = _num(lat), _num(lon), _num(accuracy_m)
        if (lat is None) != (lon is None) or (lat is not None and not (33 <= lat <= 39 and 124 <= lon <= 132)):
            raise HubError(422, 'bad_location', '위치가 대한민국 범위(위도 33~39, 경도 124~132) 밖')
        if acc is not None and acc < 0:
            acc = None
        with self.lock:
            p = self._setup_open(code)
            s = self.store_by_token(str(store_code or '').strip())
            a = self.areas[s['area']]
            if lat is None:                                   # 위치를 못 받음: 가게 목록 좌표
                lat, lon = self._store_pos(a, s['id'])
                acc = None
            self.set_tables(s['id'], used=used, total=total)
            tok = secrets.token_urlsafe(16)
            self.bind_device(p['device_id'], s['id'], tok)    # 늘 새 토큰 → last_seq=-1(단말도 seq를 0부터)
            now = self.now()
            with self.tx():
                self.con.execute('UPDATE devices SET lat=?, lon=?, loc_accuracy_m=?, loc_at=? WHERE id=?',
                                 (lat, lon, acc, now, p['device_id']))
                self.con.execute("UPDATE pending_devices SET status='ready', token_plain=?, ready_at=?, store_id=? "
                                 'WHERE code=?', (tok, now, s['id'], p['code']))
                self.emit('device', s['area'], {'status': 'ready'})
            return {'ok': True, 'store_id': s['id'], 'name': s['display_name'] or a.name_of(s['id'])}

    def _device_config(self, device_id: str) -> dict:
        d = self.con.execute('SELECT * FROM devices WHERE id=?', (device_id,)).fetchone()
        s = self.con.execute('SELECT * FROM stores WHERE id=?', (d['store_id'],)).fetchone()
        a = self.areas[s['area']]
        lat, lon = (d['lat'], d['lon']) if d['lat'] is not None else self._store_pos(a, s['id'])
        return {'store_id': s['id'], 'store_name': s['display_name'] or a.name_of(s['id']), 'lat': lat, 'lon': lon,
                'total': s['total_tables'], 'used': s['used_tables']}

    def device_config(self, device_id: str, claim: str = '', token: str = '') -> dict | None:
        """토큰이 있으면 연결 뒤 설정(토큰 없이). 없으면 claim으로: None = 아직 휴대폰에서 설정 중(202)."""
        with self.lock:
            if token:
                self._device(device_id, token)
                self.con.execute('UPDATE devices SET seen_at=? WHERE id=?', (self.now(), device_id))
                return self._device_config(device_id)
            self._expire_pending()
            p = self.con.execute("SELECT * FROM pending_devices WHERE device_id=? AND claim_hash=? AND status!='expired' "
                                 'ORDER BY created_at DESC LIMIT 1', (device_id, _h(claim or ''))).fetchone()
            if not claim or not p or (p['status'] != 'waiting_store' and not p['token_plain']):
                raise HubError(404, 'unknown_device', '모르는 단말이거나 연결이 만료됨')
            self.con.execute('UPDATE pending_devices SET seen_at=? WHERE code=?', (self.now(), p['code']))
            if p['status'] == 'waiting_store':
                return None
            if p['status'] == 'ready':
                with self.tx():
                    self.con.execute("UPDATE pending_devices SET status='delivered' WHERE code=?", (p['code'],))
                    area = self.con.execute('SELECT area FROM stores WHERE id=?', (p['store_id'],)).fetchone()
                    self.emit('device', area['area'] if area else None, {'status': 'delivered'})
            return self._device_config(device_id) | {'device_token': p['token_plain']}

    def device_report(self, token: str, body: str) -> dict:
        """CSV 한 줄(13칸) = 보낼 때의 값 전체. seq ≤ 마지막 seq면 반영하지 않는다(duplicate)."""
        rows = list(csv.reader(body.strip().splitlines() or ['']))
        if len(rows) != 1 or len(rows[0]) != len(self.REPORT_FIELDS):
            raise HubError(422, 'bad_csv', f'CSV 한 줄 {len(self.REPORT_FIELDS)}칸이어야 함')
        r = dict(zip(self.REPORT_FIELDS, (x.strip() for x in rows[0])))
        try:
            seq, used, total, turn = (int(r[k]) for k in ('seq', 'used', 'total', 'turnaway'))
            for k in ('free', 'rssi', 'uptime_s'):
                int(r[k])
            if not all(math.isfinite(float(r[k])) for k in ('lat', 'lon')):
                raise ValueError
        except ValueError:
            raise HubError(422, 'bad_csv_number', '숫자 칸이 숫자가 아님') from None
        with self.lock:
            dev = self._device(r['device_id'], token)          # 토큰의 단말과 device_id가 다르면 401
            dup = seq <= dev['last_seq']
            now = self.now()
            if not dup:                                        # seen_at은 아래 device_state가 적는다
                with self.tx():
                    self._apply_tables(dev['store_id'], used, None, total or None)   # total 0 = 단말에 아직 없음
                    self.con.execute('UPDATE devices SET last_seq=?, seen_at=?, turnaway=? WHERE id=?',
                                     (seq, now, turn, dev['id']))
                    self._emit_tables(dev['store_id'])
                path = self.reports_path()                     # 잠금 안에서 써서 동시 요청 줄이 섞이지 않게
                new = not os.path.exists(path) or os.path.getsize(path) == 0
                with open(path, 'a', newline='', encoding='utf-8') as f:
                    w = csv.writer(f)
                    if new:
                        w.writerow(['received_at', *self.REPORT_FIELDS, 'store_id_hub'])
                    w.writerow([_kst(now).isoformat(timespec='seconds'), *(r[k] for k in self.REPORT_FIELDS),
                                dev['store_id']])
            st = self.device_state(dev['id'], token)
        return {'store': st['store'], 'total': st['total'], 'used': st['used'],
                'free': (st['total'] or 0) - (st['used'] or 0), 'incoming': st['incoming'], 'wave_on': st['wave_on'],
                'duplicate': dup}

    def pending_devices(self) -> list:
        with self.lock:
            self._expire_pending()
            return [{'device_id': r['device_id'], 'code': r['code'], 'fw': r['fw'], 'display': bool(r['display']),
                     'status': r['status'], 'created_at': r['created_at'], 'seen_at': r['seen_at']}
                    for r in self.con.execute("SELECT * FROM pending_devices WHERE status IN ('waiting_store','ready') "
                                              'ORDER BY created_at DESC LIMIT 50')]

    def export_reports_csv(self) -> str:
        p = self.reports_path()
        if not os.path.exists(p):
            return ','.join(['received_at', *self.REPORT_FIELDS, 'store_id_hub']) + '\r\n'
        with self.lock, open(p, encoding='utf-8', newline='') as f:
            return f.read()

    def export_stores_csv(self) -> str:
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(['store_id', 'name', 'area', 'lat', 'lon', 'total', 'used', 'free', 'updated_at', 'device_id',
                    'device_seen_at', 'turnaway_total'])
        iso = lambda ts: _kst(ts).isoformat(timespec='seconds') if ts else ''
        with self.lock:
            devs = {d['store_id']: d for d in self.con.execute('SELECT * FROM devices ORDER BY seen_at')}  # 마지막 본 단말
            for s in self.con.execute('SELECT * FROM stores WHERE total_tables IS NOT NULL ORDER BY area, id'):
                a, d = self.areas.get(s['area']), devs.get(s['id'])
                lat, lon = (d['lat'], d['lon']) if d and d['lat'] is not None else (
                    self._store_pos(a, s['id']) if a else (None, None))
                w.writerow([s['id'], (s['display_name'] or a.name_of(s['id'])) if a else s['id'], s['area'],
                            '' if lat is None else lat, '' if lon is None else lon, s['total_tables'],
                            s['used_tables'] or 0, s['total_tables'] - (s['used_tables'] or 0), iso(s['used_at']),
                            d['id'] if d else '', iso(d['seen_at']) if d else '',
                            '' if not d or d['turnaway'] is None else d['turnaway']])
        return out.getvalue()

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
        a = self.area(area_key)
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
                float(f['pmin']) + float(f['pmax'])
            except (KeyError, ValueError, TypeError):
                continue
            if ft <= t0:            # 실측 시각보다 앞선 '예측'은 예측이 아니다
                continue
            if best is None or abs((ft - target).total_seconds()) < abs((best[0] - target).total_seconds()):
                best = (ft, (f['pmin'] + f['pmax']) / 2)
        if best is None:
            return {'people': None, 'reason': 'no_forecast', 'now': mid, 'time': pop['ppltn_time']}
        drop = max(0.0, mid - best[1])
        return {'people': _r(drop * self.cfg.alpha), 'now': mid, 'fcst_1h': best[1],
                'people_range': [_r(drop * 0.2), _r(drop * 0.4)], 'alpha_range': [0.2, 0.4],
                'fcst_time': best[0].strftime('%Y-%m-%d %H:%M'),
                'alpha': self.cfg.alpha, 'time': pop['ppltn_time'], 'congest': pop['congest']}

    def suggest_view(self, area_key: str) -> dict:
        """화면용 제안값. 라이브인데 마지막 실측이 30분 넘게 지났으면(수집이 멈춤) stale로 알린다."""
        s = self.suggest_people(area_key)
        if s.get('fcst_time'):
            # PRD: 1시간 뒤에 '가장 가까운' 예측을 쓴다. 그 예측이 1시간에서 20분 넘게 떨어져 있으면 알린다
            off = (datetime.strptime(s['fcst_time'], '%Y-%m-%d %H:%M')
                   - datetime.strptime(s['time'], '%Y-%m-%d %H:%M')).total_seconds() / 60 - 60
            s = s | {'fcst_off_min': int(off), 'fcst_far': abs(off) > 20}
        if s.get('time'):
            # 인구 급변: 직전 실측(30분 안)보다 50% 넘게 바뀌면 API 이상값일 수 있으니 알린다
            prev = self.con.execute('SELECT pmin, pmax, ppltn_time FROM population WHERE place=? AND ppltn_time<? '
                                    'ORDER BY ppltn_time DESC LIMIT 1',
                                    (self.area(area_key).event_place, s['time'])).fetchone()
            if prev and prev['pmin'] is not None and prev['pmax'] is not None:
                gap = (datetime.strptime(s['time'], '%Y-%m-%d %H:%M')
                       - datetime.strptime(prev['ppltn_time'], '%Y-%m-%d %H:%M')).total_seconds() / 60
                pv = (prev['pmin'] + prev['pmax']) / 2
                if gap <= 30 and pv > 0 and abs(s['now'] - pv) / pv > 0.5:
                    s = s | {'jump': True, 'prev': pv, 'prev_time': prev['ppltn_time']}
        if s.get('time') and not self.replay:
            age = (_kst(self.now()).replace(tzinfo=None) - datetime.strptime(s['time'], '%Y-%m-%d %H:%M')).total_seconds() / 60
            s = s | {'age_min': int(age), 'stale': age > 30}
        return s

    # ---------- 회차 ----------
    PRESETS = {
        # S2 심사위원 시연: docs/ENGINE.md 12장. 출구 하나(첫 출발 지점), 퇴장 5,000명
        's2': ({'booth': 0, 'virtual_part': 0, 'reward_mode': 'auto', 'loss_model': 'prd', 'alloc_mode': 'prd'},
               {'origin': 'first', 'people': 5000}),
        # 현장 투표 부스: S2와 같고 체험 부스만 켬
        'booth': ({'booth': 1, 'virtual_part': 0, 'reward_mode': 'auto', 'loss_model': 'prd', 'alloc_mode': 'prd'},
                  {'origin': 'first', 'people': 5000}),
        # S1 DDP 실측 기록: 가상 참여 20%, 퇴장 인원은 제안값
        's1': ({'booth': 0, 'virtual_part': 0.2, 'reward_mode': 'auto', 'loss_model': 'prd', 'alloc_mode': 'prd'},
               {'origin': 'first', 'people': None}),
    }

    def apply_preset(self, name: str, area_key: str) -> dict:
        """시연 상황에 맞는 설정을 한 번에(파라미터 여러 개를 손으로 맞추다 틀리는 일을 막는다)."""
        if name not in self.PRESETS:
            raise HubError(422, 'bad_preset', f'모르는 시연 설정: {name} ({", ".join(self.PRESETS)})')
        a = self.area(area_key)
        prm, wave = self.PRESETS[name]
        out = self.set_params(prm, reset=True)       # 리허설 중에 만진 다른 값(수락률·혼잡 기준 등)도 기본값으로
        return {'preset': name, 'params': out['values'],
                'origin': next(iter(a.origins)) if wave['origin'] == 'first' else wave['origin'],
                'people': wave['people']}

    def current_wave(self, area_key: str):
        return self.con.execute('SELECT * FROM waves WHERE area=? AND closed_at IS NULL ORDER BY id DESC LIMIT 1',
                                (area_key,)).fetchone()

    def start_wave(self, area_key: str, origin: str | None = None, people: int | None = None) -> dict:
        a = self.area(area_key)
        origin = origin or next(iter(a.origins))
        if origin != '*' and origin not in a.origins:
            raise HubError(404, 'unknown_origin', '모르는 출발 지점')
        if people is None:
            people = self.suggest_people(area_key).get('people')
            if people is None:
                raise HubError(409, 'no_demand', '퇴장 인원을 넣어 주세요(실시간 인구 없음)')
        if people < 0:
            raise HubError(422, 'bad_people', '퇴장 인원은 0 이상')
        if people > self.cfg.max_people:
            raise HubError(422, 'bad_people', f'퇴장 인원이 너무 큼({self.cfg.max_people:,}명 이하). 0을 하나 더 쳤는지 확인')
        if not self.time_ok():
            raise HubError(409, 'clock_not_set', '서버 시계가 맞지 않아 회차를 열 수 없음')
        t_start = time.perf_counter()                     # 효과 기준 시간 상한은 회차 전체 시간으로 센다
        with self.lock:
            self.expire()
            now = self.now()
            # 지난 회차에서 1순위만 잡혀 있던(아직 안 고른) 추천은 풀어 준다. 다시 들어오면 새 회차 추천을 받는다.
            # 이미 골라 코드를 받은 손님(chosen)은 그대로 둔다.
            for o in self.con.execute("SELECT * FROM offers WHERE area=? AND status='offered'", (area_key,)).fetchall():
                self._release(o, 'expired')
            with self.tx():
                self.con.execute('UPDATE waves SET closed_at=? WHERE area=? AND closed_at IS NULL', (now, area_key))
            size, free, part, _ = self.capacity(a)
            # 지난 회차에서 코드를 받고 오는 중인 손님(chosen, 15분 확정)이 앉을 자리는 이번 회차의 빈 테이블이 아니다.
            # 추천 때 쓰는 규칙(_room: 빈 테이블 − 오는 중)과 같게 해 배정 상한을 넘는 배정을 막는다(PRD F5). PRD_CHANGES 17
            for sid, n in self._enroute(area_key).items():
                i = a.index.get(sid)
                if i is not None:
                    free[i] = max(0, int(free[i]) - n)
            teams = _r(people / self.cfg.group)
            comply = _r(teams * self.cfg.comply)
            p = self.p if self.cfg.reward_mode == 'auto' else replace(self.p, thr=-1.0)
            sz = size.astype(float)
            rows = []                                          # (가게 i, 출발 지점, 배정, 단가, 거리)
            lf = self._loss_fn() or E.predict_loss
            if origin != '*':
                oids = [origin]
                d = a.dist[origin]
                w = E.plan_wave(teams, comply, sz, free, d, part, p, rounding='nearest', loss=self._loss_fn())
                on, loss_none = w.on, w.loss_none
                Dm = d[None, :]
                dem, com = np.array([teams]), np.array([comply])
                plan2, unmet2, cost2 = w.plan[None, :].copy(), np.array([w.unmet]), w.cost[None, :]
                P = E.natural_probs(sz, d, p)[None, :]
                avail = E.capacity(free, teams - comply, P[0], part, p.max_fill, 'nearest')[0] if on else None
            else:
                oids = list(a.origins)
                dem = self._split(teams, oids, a)
                com = self._split(comply, oids, a, weights=dem)
                Dm = np.vstack([a.dist[o] for o in oids])
                m = E.plan_wave_multi(dem, com, sz, free, Dm, part, p, rounding='nearest', loss=self._loss_fn())
                on, loss_none = m.on, m.loss_none
                plan2, unmet2, cost2 = m.plan.copy(), m.unmet.copy(), m.cost
                P = np.vstack([E.natural_probs(sz, Dm[k_], p) for k_ in range(len(oids))])
                avail = E.capacity_multi(free, dem - com, P, part, p.max_fill) if on else None
            org = dem - com
            improve = None
            if on and self.cfg.alloc_mode == 'effective':
                # 효과 기준: 보상 1원이 매출 min_return원 이상을 되찾지 못하는 배정은 빼고, 넘는 배정은 더한다
                plan2, unmet2, improve = E.improve_plan(plan2, unmet2, org, P, free, avail, cost2,
                                                        self.cfg.ticket_team, self.cfg.min_return, lf,
                                                        time_budget=max(0.05, self.cfg.opt_time_s
                                                                        - (time.perf_counter() - t_start)))
            if on and improve and plan2.sum() == 0:
                # 효과 기준이 배정을 모두 뺐다 = 이 회차는 보상을 줘도 이득이 없다. 보상 끈 회차로 저장해
                # 손님에게 자연 선택 3곳(보상 0원)을 보여 준다(보상은 켰는데 추천이 비는 일을 막음)
                on = False
                improve = improve | {'all_removed': True}
            loss_with = E._loss_after(lf, plan2, unmet2, org, P, free) if on else loss_none
            unmet = int(unmet2.sum())
            for k_, o in enumerate(oids):
                rows += [(i, o, int(plan2[k_, i]), float(cost2[k_, i]), float(Dm[k_, i])) for i in np.flatnonzero(plan2[k_])]
            mix = (dem[:, None] * P).sum(0) / max(teams, 1)
            rest = org + unmet2
            rmix = (rest[:, None] * P).sum(0) / max(rest.sum(), 1)
            after = free - plan2.sum(0)
            Dr = float(rest.sum())
            scen = {k: [E.predict_loss(teams, mix, free, k), E.predict_loss(Dr, rmix, after, k)] for k in (2, 3, 5)}
            scen['2s'] = [E.predict_loss_stochastic(teams, mix, free, parts=list(zip(dem, P))),
                          E.predict_loss_stochastic(Dr, rmix, after, parts=list(zip(rest, P)))]
            planned_cost = float(sum(n * c for _, _, n, c, _ in rows))
            extra = {'tries': {str(k): {'loss_none': v[0], 'loss_with': v[1]} for k, v in scen.items()},
                     'walk': {o: self.walk_src.get((area_key, o), 'straight') for o in a.origins}}
            if origin == '*':
                extra['split'] = {o: int(n) for o, n in zip(oids, dem)}
            if origin == '*' and int(part.sum()) < 10 * len(a.origins):
                extra['warnings'] = [f'참여 가게 {int(part.sum())}곳으로 출구 {len(a.origins)}곳을 나누면 배정이 이탈을 늘릴 수 있다. '
                                     '시연은 출구 하나로 연다']
            extra['alloc_mode'] = self.cfg.alloc_mode
            extra['loss_model'] = self.cfg.loss_model
            if improve:
                extra['improve'] = improve | {'min_return': self.cfg.min_return}
            with self.tx(durable=True):
                cur = self.con.execute(
                    'INSERT INTO waves(area, origin, started_at, people, teams, comply, reward_on, loss_none, '
                    'loss_with, unmet, planned_cost, params, extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (area_key, origin, now, people, teams, comply, int(on), loss_none, loss_with,
                     unmet, planned_cost, json.dumps(self.params()['values']), json.dumps(extra)))
                wid = cur.lastrowid
                self.con.executemany('INSERT INTO alloc(wave_id, store_id, origin, planned, remaining, cost, dist) '
                                     'VALUES(?,?,?,?,?,?,?)',
                                     [(wid, a.ids[i], o, n, n, c, dd) for i, o, n, c, dd in rows])
            dbm.backup(self.con, self.cfg.backup_dir, f'afterlight_wave{wid}.db')
            out = self.wave_summary(wid)
            # 로그·SSE에는 요약만(배정표 전체를 넣으면 상황판이 갱신마다 수백 줄을 다시 풀었다)
            self.emit('wave', area_key, {'id': out['id'], 'reward_on': out['reward_on'], 'people': out['people'],
                                         'origin': out['origin'], 'stores': len({x['store_id'] for x in out['alloc']}),
                                         'planned': sum(x['planned'] for x in out['alloc'])})
            return out

    def _loss_fn(self):
        return E.predict_loss_stochastic if self.cfg.loss_model == 'stochastic' else None

    def _split(self, total: int, oids: list, a: 'Area', weights=None) -> np.ndarray:
        """total을 출발 지점별로 나눈다. weights가 없으면 설정의 share(없으면 똑같이). 합은 정확히 total
        (최대 나머지 방식: 내림 뒤 남은 몫을 소수점이 큰 순서로 1씩)."""
        if weights is None:
            wts = np.array([float(a.origins[o].get('share', 1.0)) for o in oids])
        else:
            wts = np.asarray(weights, dtype=float)
        if wts.sum() <= 0:
            wts = np.ones(len(oids))
        raw = total * wts / wts.sum()
        out = np.floor(raw).astype(int)
        for k in np.argsort(-(raw - out), kind='stable')[:total - int(out.sum())]:
            out[k] += 1
        return out

    def _alloc_origin(self, wave_id, origin: str) -> str:
        """추천이 쓰는 배정표 줄의 출발 지점. 출구 하나로 연 회차는 그 출구 줄을 모든 QR이 같이 쓰고(예전과 같음),
        '모든 출구' 회차는 손님이 찍은 출구의 줄만 쓴다."""
        r = self.con.execute('SELECT origin FROM waves WHERE id=?', (wave_id,)).fetchone()
        return origin if r and r['origin'] == '*' else (r['origin'] if r else origin)

    def wave_summary(self, wid: int) -> dict:
        w = self.con.execute('SELECT * FROM waves WHERE id=?', (wid,)).fetchone()
        a = self.areas[w['area']]
        alloc = self.con.execute('SELECT * FROM alloc WHERE wave_id=? ORDER BY cost, dist', (wid,)).fetchall()
        # 가게 이름은 한 번에(배정 가게마다 따로 묻던 것: S1에서 회차·상황판 갱신마다 약 300번)
        shown = {r['id']: r['display_name'] for r in self.con.execute(
            'SELECT id, display_name FROM stores WHERE area=? AND display_name IS NOT NULL', (w['area'],))}
        nm = lambda sid: shown.get(sid) or a.name_of(sid)
        return {'id': wid, 'area': w['area'], 'origin': w['origin'], 'started_at': w['started_at'],
                'people': w['people'], 'teams': w['teams'], 'comply': w['comply'], 'reward_on': bool(w['reward_on']),
                'loss_none': w['loss_none'], 'loss_with': w['loss_with'], 'unmet': w['unmet'],
                'planned_cost': w['planned_cost'], 'closed': w['closed_at'] is not None,
                'alloc': [{'store_id': r['store_id'], 'origin': r['origin'], 'name': nm(r['store_id']),
                           'planned': r['planned'], 'remaining': r['remaining'], 'reward': r['cost'],
                           'dist': _r(r['dist'])} for r in alloc],
                'extra': json.loads(w['extra'] or '{}') if 'extra' in w.keys() else {}}

    def _name(self, a: Area, sid: str) -> str:
        r = self.con.execute('SELECT display_name FROM stores WHERE id=?', (sid,)).fetchone()
        return (r and r['display_name']) or a.name_of(sid)

    # ---------- 추천·선택 ----------
    def _store_card(self, a: Area, sid: str, origin: str, reward: float, free: int) -> dict:
        i = a.index[sid]
        d = float(a.dist[origin][i])
        return {'store_id': sid, 'name': self._name(a, sid), 'free': int(free), 'walk_min': max(1, _r(d / 67)),
                'dist': _r(d), 'reward': _r(reward), 'lat': float(a.lat[i]), 'lon': float(a.lon[i])}

    def _enroute(self, area_key: str) -> dict:
        """가게별 '오는 중' 손님 수: 1순위로 잡혀 있거나(offered) 코드를 받고 아직 안 온(chosen) 추천."""
        out = {}
        for r in self.con.execute(
                "SELECT CASE WHEN status='chosen' THEN chosen_store ELSE held_store END AS sid, COUNT(*) AS n "
                "FROM offers WHERE area=? AND status IN ('offered','chosen') GROUP BY sid", (area_key,)):
            if r['sid']:
                out[r['sid']] = r['n']
        return out

    def _room(self, a: Area, part, free, enroute: dict, sid: str, extra: int = 0) -> bool:
        """지금 이 가게로 한 팀 더 보내도 되나: 참여·영업 중이고, 빈 테이블 − 오는 중 손님 > 0.
        회차를 연 뒤 사장님이 만석·마감을 입력했으면 남은 배정이 있어도 보내지 않는다."""
        i = a.index.get(sid)
        if i is None:                                  # 가게 목록에서 빠진 가게(데이터 교체 뒤 지난 회차 배정)
            return False
        return bool(part[i]) and int(free[i]) - enroute.get(sid, 0) + extra > 0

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
            if w and not self.booth:
                # 이 회차에 이미 방문 확인을 받은 세션은 보상 화면을 다시 보여 준다(새로고침마다 새 자리를 2분 잡고
                # 보상을 또 받던 것). 부스 모드는 같은 폰으로 여러 번 체험하므로 예외
                done = self.con.execute("SELECT id FROM offers WHERE session=? AND wave_id=? AND status='visited' "
                                        'ORDER BY created_at DESC LIMIT 1', (session, w['id'])).fetchone()
                if done:
                    return self.offer_view(done['id'])
            size, free, part, _ = self.capacity(a)
            cards, held = [], None
            enroute = self._enroute(a.key)
            if w and w['reward_on']:
                ao = self._alloc_origin(w['id'], origin)
                rows = [r for r in self.con.execute('SELECT * FROM alloc WHERE wave_id=? AND origin=? AND remaining>0',
                                                    (w['id'], ao))
                        if self._room(a, part, free, enroute, r['store_id'])]
                if rows:
                    first = max(rows, key=lambda r: (r['remaining'], -r['cost'], -r['dist']))
                    rest = sorted((r for r in rows if r['store_id'] != first['store_id']),
                                  key=lambda r: (r['cost'], r['dist']))[:2]
                    for r in [first, *rest]:
                        cards.append(self._store_card(a, r['store_id'], origin, r['cost'],
                                                      free[a.index[r['store_id']]]))
                    held = first['store_id']
            if not cards and (not (w and w['reward_on']) or self.booth):
                # 보상 끈 회차, 또는 부스 모드에서 배정이 잠깐 동났을 때: 자연 선택 효용 상위 3곳(보상 0원)
                cand = np.array([i for i in np.flatnonzero(part & (free > 0))
                                 if self._room(a, part, free, enroute, a.ids[i])], dtype=int)
                if len(cand):
                    u = E.utility(size[cand].astype(float), a.dist[origin][cand], self.p)
                    for i in cand[np.argsort(-u)[:3]]:
                        cards.append(self._store_card(a, a.ids[i], origin, 0, free[i]))
            oid = secrets.token_urlsafe(9)
            on = bool(held) if cards else bool(w and w['reward_on'])   # 부스 대체 추천은 보상 없음
            with self.tx():
                if held:
                    self.con.execute('UPDATE alloc SET remaining=remaining-1 WHERE wave_id=? AND store_id=? AND origin=?',
                                     (w['id'], held, ao))
                self.con.execute(
                    'INSERT INTO offers(id, session, wave_id, area, origin, stores, reward_on, held_store, hold_until, '
                    'status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (oid, session, w['id'] if w else None, a.key, origin, json.dumps(cards, ensure_ascii=False),
                     int(on), held, now + self.cfg.hold_s if held else None,
                     'offered' if cards else 'empty', now))
                if cards:
                    self.emit('offer', a.key, {'offer_id': oid, 'held': held, 'wave_id': w['id'] if w else None})
            return self.offer_view(oid)

    def offer_view(self, oid: str) -> dict:
        o = self.con.execute('SELECT * FROM offers WHERE id=?', (oid,)).fetchone()
        if not o:
            raise HubError(404, 'unknown_offer', '모르는 추천')
        a = self.areas[o['area']]
        stores = json.loads(o['stores'])
        if o['status'] == 'offered':
            # 카드는 추천을 만든 때의 사진이다. 그 뒤 찬 가게는 '방금 찼어요'로 표시해 다시 누르지 않게 한다
            # (choose와 같은 기준: 참여·영업, 빈 테이블 − 오는 중 > 0, 보상 회차의 다른 가게는 배정 남음)
            _, free, part, _ = self.capacity(a)
            enroute = self._enroute(a.key)
            left = {}
            if o['reward_on']:
                ao = self._alloc_origin(o['wave_id'], o['origin'])
                left = {r['store_id']: r['remaining'] for r in self.con.execute(
                    'SELECT store_id, remaining FROM alloc WHERE wave_id=? AND origin=?', (o['wave_id'], ao))}
            for c in stores:
                sid, mine = c['store_id'], c['store_id'] == o['held_store']
                i = a.index.get(sid)
                room = int(free[i]) - enroute.get(sid, 0) + int(mine) if i is not None and part[i] else 0
                if o['reward_on'] and not mine and left.get(sid, 0) <= 0:
                    room = 0
                c['free'] = max(0, room)
                c['full'] = room <= 0
        return {'offer_id': o['id'], 'status': o['status'], 'reward_on': bool(o['reward_on']),
                'area_name': a.name, 'origin_name': a.origins.get(o['origin'], {}).get('name', o['origin']),   # 데이터 교체로 출구가 바뀐 지난 추천
                'stores': stores, 'hold_until': o['hold_until'], 'chosen_store': o['chosen_store'],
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
            a = self.areas[o['area']]
            _, free, part, _ = self.capacity(a)
            mine = 1 if store_id == o['held_store'] else 0        # 내가 잡아 둔 자리는 '오는 중'에서 빼고 본다
            if not self._room(a, part, free, self._enroute(a.key), store_id, extra=mine):
                raise HubError(409, 'taken', '방금 자리가 찼어요. 다른 가게를 골라 주세요')
            now = self.now()
            with self.tx():
                if o['reward_on'] and store_id != o['held_store']:
                    ao = self._alloc_origin(o['wave_id'], o['origin'])
                    took = self.con.execute('UPDATE alloc SET remaining=remaining-1 WHERE wave_id=? AND store_id=? '
                                            'AND origin=? AND remaining>0', (o['wave_id'], store_id, ao)).rowcount
                    if not took:
                        raise HubError(409, 'taken', '방금 자리가 찼어요. 다른 가게를 골라 주세요')
                    self.con.execute('UPDATE alloc SET remaining=remaining+1 WHERE wave_id=? AND store_id=? AND origin=?',
                                     (o['wave_id'], o['held_store'], ao))
                self.con.execute("UPDATE offers SET status='chosen', chosen_store=?, held_store=?, code=?, "
                                 'code_until=?, reward=? WHERE id=?',
                                 (store_id, store_id if o['reward_on'] else None, self._new_code(),
                                  now + (self.cfg.booth_code_ttl_s if self.booth else self.cfg.code_ttl_s),
                                  cards[store_id]['reward'] if o['reward_on'] else 0, oid))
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
                self.con.execute('UPDATE alloc SET remaining=remaining+1 WHERE wave_id=? AND store_id=? AND origin=?',
                                 (o['wave_id'], o['held_store'], self._alloc_origin(o['wave_id'], o['origin'])))
            self.con.execute('UPDATE offers SET status=?, done_at=? WHERE id=?', (status, self.now(), o['id']))

    def expire(self) -> int:
        now = self.now()
        with self.lock:
            # 잡기 없는 추천(보상 끈 회차·부스 대체)은 10분 뒤 만료: 다시 들어오면 새 추천(새 배정)을 받는다
            rows = self.con.execute("SELECT * FROM offers WHERE (status='offered' AND hold_until IS NOT NULL "
                                    "AND hold_until<?) OR (status='offered' AND hold_until IS NULL AND created_at<?) "
                                    "OR (status='chosen' AND code_until<?)",
                                    (now, now - self.cfg.nohold_ttl_s, now)).fetchall()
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
            with self.tx(durable=True):
                self.con.execute('UPDATE offers SET status=?, done_at=? WHERE id=?',
                                 ('visited' if result == 'seated' else 'full', now, o['id']))
                if self.booth and o['reward_on'] and o['held_store'] and result == 'seated':
                    # 부스 모드: 손님이 먹고 나간 것으로 보고 그 자리를 회차 배정으로 돌려놓는다.
                    # 자리 없어 돌려보낸(full) 가게는 돌려놓지 않는다(다음 손님도 같은 만석 가게로 가지 않게)
                    self.con.execute('UPDATE alloc SET remaining=remaining+1 WHERE wave_id=? AND store_id=? AND origin=?',
                                     (o['wave_id'], o['held_store'], self._alloc_origin(o['wave_id'], o['origin'])))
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
        teams = max(w['teams'], 1)
        gain = (w['loss_none'] - w['loss_with']) * self.cfg.ticket_team    # 되찾은 팀 × 팀(결제 1건)당 매출
        done = st.get('visited', 0) + st.get('full', 0)
        # 범위: 손님이 자리 없을 때 몇 번 다시 고르나(근거 없는 가정)에 따라 2번(기준·예선과 같음)·3번·5번
        rng = {}
        try:
            for k, v in json.loads(w['extra'] or '{}').get('tries', {}).items():
                gk = (v['loss_none'] - v['loss_with']) * self.cfg.ticket_team
                rng[k] = {'loss_rate_none': v['loss_none'] / teams, 'loss_rate_with': v['loss_with'] / teams,
                          'recovered': v['loss_none'] - v['loss_with'],
                          'sales_per_won': gk / w['planned_cost'] if w['planned_cost'] else None}
        except (TypeError, ValueError, KeyError, IndexError):
            rng = {}
        spw = [x['sales_per_won'] for x in rng.values() if x['sales_per_won'] is not None]
        rec = [x['recovered'] for x in rng.values()]
        # 실측 수락률: 추천을 받고(가게 3곳) 끝난 사람 중 가게를 고른 비율. 가정값(수락률)과 나란히 보여 준다
        dec = self.con.execute("SELECT COUNT(*) AS n, SUM(chosen_store IS NOT NULL) AS c FROM offers "
                               "WHERE wave_id=? AND status NOT IN ('empty','offered')", (w['id'],)).fetchone()
        return {'wave': w['id'], 'reward_on': bool(w['reward_on']), 'people': w['people'], 'teams': w['teams'],
                'loss_rate_none': w['loss_none'] / teams, 'loss_rate_with': w['loss_with'] / teams,
                'far_share': far / len(chose) if chose else None,
                'full_rate': st.get('full', 0) / done if done else None,
                'reward_paid': paid, 'planned_cost': w['planned_cost'],
                # 1원당 값을 읽는 법: 모델에서 안내 수락률(comply)은 보상액과 무관한 고정 가정이라, 되찾은 팀은
                # 보상 단가를 바꿔도 그대로고 보상비만 바뀐다. 그래서 이 값은 보상의 효과가 아니라 정한 단가로
                # 정해진다(실측: 5원/m 4.98원, 2.5원/m 9.96원). 되찾은 팀·증분 매출을 따로 낸다. PRD_CHANGES 22
                'recovered_teams': w['loss_none'] - w['loss_with'], 'gain': gain,
                'recovered_range': [min(rec), max(rec)] if rec else None,
                'sales_per_won': gain / w['planned_cost'] if w['planned_cost'] else None,
                'visits': st.get('visited', 0), 'offers': len(rows), 'status': st,
                'range': rng, 'sales_per_won_range': [min(spw), max(spw)] if spw else None,
                'accept_measured': (dec['c'] or 0) / dec['n'] if dec['n'] else None, 'accept_n': dec['n'],
                'accept_assumed': self.cfg.comply, 'booth': self.booth}

    def board_stores(self, area_key: str) -> dict:
        a = self.area(area_key)
        o = next(iter(a.origins))
        return {'area': area_key, 'name': a.name, 'origins': list(a.origins.values()),
                'walk': self.cfg.walk, 'far_m': self.cfg.far_m,
                'stores': [{'id': a.ids[i], 'name': a.names[i], 'lat': float(a.lat[i]), 'lon': float(a.lon[i]),
                            'dist': round(float(a.dist[o][i]))} for i in range(len(a.ids))]}

    def map_view(self, area_key: str, origin: str | None = None, top: int = 10) -> dict:
        """추천 지역 지도(/map, 토큰 없음). 지금 시민 화면이 추천할 가게를 offers()와 같은 규칙으로 줄 세운다:
        보상 켠 회차는 남은 배정(remaining) 큰 순, 아니면 효용 순. 상황판에 이미 공개된 값과 단말이 보낸 위치만
        쓴다(단말 id·토큰·연결 코드는 넣지 않는다). docs/HUB_OUTPUTS.md 8절"""
        a = self.area(area_key)
        if origin not in a.origins:
            origin = next(iter(a.origins))
        with self.lock:
            size, free, part, fresh = self.capacity(a)
            enroute = self._enroute(a.key)
            w = self.current_wave(a.key)
            left = lambda sid: max(0, int(free[a.index[sid]]) - enroute.get(sid, 0))
            if w and w['reward_on']:
                basis = 'alloc'
                rows = [r for r in self.con.execute('SELECT * FROM alloc WHERE wave_id=? AND origin=? AND remaining>0',
                                                    (w['id'], self._alloc_origin(w['id'], origin)))
                        if self._room(a, part, free, enroute, r['store_id'])]
                rows.sort(key=lambda r: (-r['remaining'], r['cost'], r['dist']))
                rec = [self._store_card(a, r['store_id'], origin, r['cost'], left(r['store_id']))
                       | {'remaining': r['remaining']} for r in rows[:top]]
            else:
                basis = 'utility'
                cand = np.array([i for i in np.flatnonzero(part & (free > 0))
                                 if self._room(a, part, free, enroute, a.ids[i])], dtype=int)
                rec = []
                if len(cand):
                    u = E.utility(size[cand].astype(float), a.dist[origin][cand], self.p)
                    rec = [self._store_card(a, a.ids[i], origin, 0, left(a.ids[i])) for i in cand[np.argsort(-u)[:top]]]
            gps = [{'store_id': r['store_id'], 'lat': r['lat'], 'lon': r['lon'], 'acc_m': r['loc_accuracy_m']}
                   for r in self.con.execute('SELECT d.store_id, d.lat, d.lon, d.loc_accuracy_m FROM devices d '
                                             'JOIN stores s ON s.id=d.store_id WHERE s.area=? AND d.lat IS NOT NULL',
                                             (a.key,))]
            return {'area': a.key, 'name': a.name, 'origin': origin, 'basis': basis, 'far_m': self.cfg.far_m,
                    'radius_m': self.cfg.far_m / self.cfg.walk,      # 도보 500m ≈ 직선 반경(상황판 원과 같음)
                    'wave': {'id': w['id'], 'reward_on': bool(w['reward_on']), 'people': w['people']} if w else None,
                    'recommend': rec, 'stores': self._live(a, size, free, part, fresh, w), 'gps': gps,
                    'now': self.now()}

    def _live(self, a: Area, size, free, part, fresh, w) -> dict:
        """상황판·지도 가게 점 상태: 참여·입력 있는 가게와 이번 회차 배정 가게."""
        alloc = {}
        if w:
            for r in self.con.execute('SELECT store_id, SUM(planned) AS planned, SUM(remaining) AS remaining '
                                      'FROM alloc WHERE wave_id=? GROUP BY store_id', (w['id'],)):
                alloc[r['store_id']] = (r['planned'], r['remaining'])
        virt = self.virtual_mask(a) if self.cfg.virtual_part > 0 else np.zeros(len(size), bool)
        live = {}
        for i in np.flatnonzero(part | fresh):
            live[a.ids[i]] = {'size': int(size[i]), 'free': int(free[i]), 'part': bool(part[i]),
                              'fresh': bool(fresh[i]), 'virtual': bool(virt[i] and part[i] and not fresh[i])}
        for sid, (pl, rem) in alloc.items():
            if sid not in a.index:
                continue
            i = a.index[sid]
            live.setdefault(sid, {'size': int(size[i]), 'free': int(free[i]), 'part': True, 'fresh': bool(fresh[i]),
                                  'virtual': bool(virt[i])})
            live[sid] |= {'planned': pl, 'remaining': rem}
        return live

    def board_state(self, area_key: str) -> dict:
        a = self.area(area_key)
        size, free, part, fresh = self.capacity(a)
        w = self.current_wave(area_key)
        live = self._live(a, size, free, part, fresh, w)
        moves = []
        if w:
            for r in self.con.execute("SELECT chosen_store, status, origin FROM offers WHERE wave_id=? AND "
                                      "status IN ('chosen','visited','full')", (w['id'],)):
                if r['chosen_store'] not in a.index:
                    continue
                i = a.index[r['chosen_store']]
                moves.append({'store_id': r['chosen_store'], 'status': r['status'], 'origin': r['origin'],
                              'lat': float(a.lat[i]), 'lon': float(a.lon[i])})
        log = [dict(r) | {'payload': json.loads(r['payload'])} for r in self.con.execute(
            'SELECT id, ts, type, payload FROM events WHERE area=? ORDER BY id DESC LIMIT 30', (area_key,))]
        return {'area': area_key, 'now': self.now(), 'wave': self.wave_summary(w['id']) if w else None,
                'kpi': self.kpis(area_key), 'stores': live, 'suggest': self.suggest_view(area_key),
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

    def area(self, key: str) -> 'Area':
        a = self.areas.get(key)
        if not a:
            raise HubError(404, 'unknown_area', f'모르는 지역: {key} (있는 지역: {", ".join(self.areas)})')
        return a

    def start_replay(self, rec_start: str, speed: float = 1.0) -> dict:
        from .collector import norm_time
        t = norm_time(rec_start)
        if not t:
            raise HubError(422, 'bad_time', f'재생 시작 시각을 읽을 수 없음: {rec_start} (예: 2026-12-18 22:50)')
        rec_start = t
        try:
            speed = float(speed)
        except (TypeError, ValueError):
            speed = float('nan')
        if not (0 < speed <= 120):
            raise HubError(422, 'bad_speed', '재생 속도는 0보다 크고 120 이하')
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
                'time_ok': self.time_ok(), 'time_synced': self._ntp_synced(), 'clock_offset': self.clock_offset,
                'disk_ms': round(self.disk_ms(), 1),
                'last_collect': last, 'areas': {k: len(a.ids) for k, a in self.areas.items()},
                'replay': self.replay_info()}
