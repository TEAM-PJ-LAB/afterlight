"""SQLite 저장소. WAL. 기본은 synchronous=NORMAL이고, 지급·회차·가게 등록처럼 잃으면 안 되는 묶음은
Hub.tx(durable=True)가 그 순간만 FULL로 확정 기록한다(WAL에서는 앞선 기록까지 함께 디스크로 간다)."""
from __future__ import annotations

import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS stores(
  id TEXT PRIMARY KEY, area TEXT NOT NULL, participating INTEGER NOT NULL DEFAULT 0,
  open_from TEXT, open_to TEXT, total_tables INTEGER, used_tables INTEGER, used_at REAL,
  demo_used INTEGER, token_hash TEXT UNIQUE, display_name TEXT);
CREATE TABLE IF NOT EXISTS devices(
  id TEXT PRIMARY KEY, token_hash TEXT NOT NULL, store_id TEXT NOT NULL REFERENCES stores(id),
  last_seq INTEGER NOT NULL DEFAULT -1, seen_at REAL);
CREATE TABLE IF NOT EXISTS waves(
  id INTEGER PRIMARY KEY AUTOINCREMENT, area TEXT NOT NULL, origin TEXT NOT NULL, started_at REAL,
  people INTEGER, teams INTEGER, comply INTEGER, reward_on INTEGER, loss_none REAL, loss_with REAL,
  unmet INTEGER, planned_cost REAL, params TEXT, closed_at REAL);
CREATE TABLE IF NOT EXISTS alloc(
  wave_id INTEGER NOT NULL, store_id TEXT NOT NULL, origin TEXT NOT NULL DEFAULT '', planned INTEGER NOT NULL,
  remaining INTEGER NOT NULL, cost REAL NOT NULL, dist REAL NOT NULL, PRIMARY KEY(wave_id, store_id, origin));
CREATE TABLE IF NOT EXISTS offers(
  id TEXT PRIMARY KEY, session TEXT NOT NULL, wave_id INTEGER, area TEXT NOT NULL, origin TEXT NOT NULL,
  stores TEXT NOT NULL, reward_on INTEGER NOT NULL, held_store TEXT, hold_until REAL, chosen_store TEXT,
  code TEXT, code_until REAL, status TEXT NOT NULL, reward REAL NOT NULL DEFAULT 0, created_at REAL, done_at REAL);
CREATE UNIQUE INDEX IF NOT EXISTS offers_live_code ON offers(code) WHERE status = 'chosen';
CREATE INDEX IF NOT EXISTS offers_session ON offers(session, status);
CREATE INDEX IF NOT EXISTS offers_wave ON offers(wave_id, status);
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, offer_id TEXT NOT NULL UNIQUE,
  store_id TEXT NOT NULL, wave_id INTEGER, amount REAL NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, type TEXT NOT NULL, area TEXT, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS population(
  place TEXT NOT NULL, ppltn_time TEXT NOT NULL, ts REAL NOT NULL, pmin INTEGER, pmax INTEGER,
  congest TEXT, fcst TEXT, PRIMARY KEY(place, ppltn_time));
CREATE TABLE IF NOT EXISTS pending_devices(
  device_id TEXT NOT NULL, claim_hash TEXT NOT NULL, code TEXT NOT NULL UNIQUE, fw TEXT, display INTEGER,
  status TEXT NOT NULL, token_plain TEXT, ready_at REAL, created_at REAL NOT NULL, seen_at REAL, store_id TEXT);
CREATE INDEX IF NOT EXISTS pending_devices_dev ON pending_devices(device_id, claim_hash);
"""


def connect(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA synchronous=NORMAL')        # 확정 기록은 Hub.tx(durable=True)
    con.execute('PRAGMA foreign_keys=ON')
    con.executescript(SCHEMA)
    if 'params' not in {r[1] for r in con.execute('PRAGMA table_info(waves)')}:
        con.execute('ALTER TABLE waves ADD COLUMN params TEXT')
    if 'extra' not in {r[1] for r in con.execute('PRAGMA table_info(waves)')}:
        con.execute('ALTER TABLE waves ADD COLUMN extra TEXT')          # 범위 계산(시도 횟수별) 등
    dev_cols = {r[1] for r in con.execute('PRAGMA table_info(devices)')}
    for col, typ in (('lat', 'REAL'), ('lon', 'REAL'), ('loc_accuracy_m', 'REAL'), ('loc_at', 'REAL'),
                     ('turnaway', 'INTEGER')):           # ESP8266 단말: 설정 때 받은 위치, 돌려보낸 누적 횟수
        if col not in dev_cols:
            con.execute(f'ALTER TABLE devices ADD COLUMN {col} {typ}')
    if 'origin' not in {r[1] for r in con.execute('PRAGMA table_info(alloc)')}:
        # 예전 DB: 배정표에 출발 지점 열이 없었다. 출구 여러 곳 배분을 위해 (회차, 가게, 출발 지점)으로 다시 만든다
        con.executescript('''
            BEGIN;
            CREATE TABLE alloc_new(
              wave_id INTEGER NOT NULL, store_id TEXT NOT NULL, origin TEXT NOT NULL DEFAULT '',
              planned INTEGER NOT NULL, remaining INTEGER NOT NULL, cost REAL NOT NULL, dist REAL NOT NULL,
              PRIMARY KEY(wave_id, store_id, origin));
            INSERT INTO alloc_new SELECT a.wave_id, a.store_id, COALESCE(w.origin, ''), a.planned, a.remaining,
                   a.cost, a.dist FROM alloc a LEFT JOIN waves w ON w.id = a.wave_id;
            DROP TABLE alloc;
            ALTER TABLE alloc_new RENAME TO alloc;
            COMMIT;''')
    return con


class Result:
    """잠금 안에서 다 읽어 둔 결과. sqlite3.Cursor처럼 쓴다."""
    __slots__ = ('rows', 'rowcount', 'lastrowid')

    def __init__(self, cur: sqlite3.Cursor):
        self.rows = cur.fetchall() if cur.description else []
        self.rowcount, self.lastrowid = cur.rowcount, cur.lastrowid

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class LockedCon:
    """여러 스레드(웹 요청)가 연결 하나를 같이 쓰므로, 모든 호출을 한 잠금으로 줄 세운다."""

    def __init__(self, con: sqlite3.Connection, lock):
        self.raw, self.lock = con, lock

    def execute(self, sql: str, params=()) -> Result:
        with self.lock:
            return Result(self.raw.execute(sql, params))

    def executemany(self, sql: str, seq) -> Result:
        with self.lock:
            return Result(self.raw.executemany(sql, seq))

    def backup(self, target, **kw):
        with self.lock:
            return self.raw.backup(target, **kw)


def backup(con: sqlite3.Connection, dest_dir: str, name: str) -> str | None:
    """회차마다 USB 메모리 등으로 통째 복사. 실패해도 서비스는 계속한다."""
    if not dest_dir:
        return None
    try:
        os.makedirs(dest_dir, exist_ok=True)
        path = os.path.join(dest_dir, name)
        dst = sqlite3.connect(path)
        with dst:
            con.backup(dst)
        dst.close()
        _prune(dest_dir, keep=40)
        return path
    except Exception:  # noqa: BLE001
        return None


def _prune(dest_dir: str, keep: int):
    """밤새 회차를 많이 돌려도 USB가 차지 않게, 회차 백업은 최근 keep개만 남긴다."""
    files = sorted((f for f in os.listdir(dest_dir) if f.startswith('afterlight_wave') and f.endswith('.db')),
                   key=lambda f: os.path.getmtime(os.path.join(dest_dir, f)))
    for f in files[:-keep]:
        try:
            os.remove(os.path.join(dest_dir, f))
        except OSError:
            pass
