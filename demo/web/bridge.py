"""AFTERLIGHT 가상 허브.

라즈베리파이에서 도는 afterlight 패키지(FastAPI 앱·허브·엔진·DB)를 고치지 않고 그대로 실행한다.
바뀌는 것은 두 가지뿐이다.
  1) 네트워크: uvicorn(HTTP) 대신 ASGI 호출로 요청을 넘긴다(가상 네트워크가 지연·끊김을 흉내 낸다).
  2) 스레드: 브라우저(Pyodide)에는 스레드가 없어, FastAPI가 동기 엔드포인트를 스레드로 넘기는 대신 그 자리에서 부른다.
"""
import asyncio
import json
import os
import sys

ROOT = os.environ.get('AL_ROOT', '/al')


def install(bundle_json: str):
    """{경로: 내용} 묶음을 ROOT 아래에 쓴다(파이썬 라이브러리·afterlight 코드·데이터)."""
    files = json.loads(bundle_json)['files']
    for path, text in files.items():
        p = os.path.join(ROOT, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            f.write(text)
    for d in (os.path.join(ROOT, 'lib'), os.path.join(ROOT, 'app')):
        if d not in sys.path:
            sys.path.insert(0, d)
    return len(files)


def _no_threads():
    import starlette.concurrency as sc
    import fastapi.routing as fr
    import fastapi.dependencies.utils as fu

    async def direct(func, *a, **k):
        return func(*a, **k)
    sc.run_in_threadpool = fr.run_in_threadpool = fu.run_in_threadpool = direct


class VirtualPi:
    def __init__(self, admin_token: str, session_key: str, public_url: str, browser: bool = True, origins: str = 'ddp'):
        # origins='ddp': 라즈베리파이 시연 설정(deploy/set-demo-env.sh의 AFTERLIGHT_ORIGINS=ddp)과 같게 출구는 DDP 하나
        self.admin, self.skey, self.public, self.browser, self.origins = admin_token, session_key, public_url, browser, origins
        self.app = self.hub = None
        self.gone = {}

    async def boot(self, population_json: str = '[]'):
        os.environ['AFTERLIGHT_NO_APP'] = '1'
        if self.browser:
            _no_threads()
            os.makedirs('/run/systemd/timesync', exist_ok=True)       # 브라우저 시계 = 인터넷 시각(NTP와 같은 뜻)
            open('/run/systemd/timesync/synchronized', 'w').close()
        from afterlight import api
        from afterlight.config import Settings
        data = os.path.join(ROOT, 'app', 'data')
        cfg = Settings(data_dir=data, db_path=os.path.join(data, 'afterlight.db'), rec_dir=os.path.join(data, 'rec'),
                       admin_token=self.admin, session_key=self.skey, public_url=self.public,
                       params_path=os.path.join(data, 'params.json'), origins=self.origins)
        self.app = api.create_app(cfg)
        self.hub = self.app.state.hub
        rows = json.loads(population_json)
        if rows:
            with self.hub.tx():
                self.hub.con.executemany('INSERT OR REPLACE INTO population(place, ppltn_time, ts, pmin, pmax, congest, fcst) '
                                         'VALUES(?,?,?,?,?,?,?)', rows)
        self._life = asyncio.Queue()
        started = asyncio.get_running_loop().create_future()

        async def receive():
            return await self._life.get()

        async def send(m):
            if m['type'].startswith('lifespan.startup') and not started.done():
                started.set_result(m['type'])
        await self._life.put({'type': 'lifespan.startup'})
        self._life_task = asyncio.ensure_future(self.app({'type': 'lifespan', 'asgi': {'version': '3.0'}, 'state': {}}, receive, send))
        return await started

    async def shutdown(self):
        """전원 뽑기: 열린 스트림을 닫고 lifespan을 끝낸다. DB 파일은 그대로 남는다."""
        for f in list(self.gone.values()):
            if not f.done():
                f.set_result(True)
        await self._life.put({'type': 'lifespan.shutdown'})
        try:
            await asyncio.wait_for(self._life_task, 3)
        except Exception:  # noqa: BLE001
            pass
        self.hub.con.execute('PRAGMA wal_checkpoint')

    def disconnect(self, rid: str):
        f = self.gone.get(rid)
        if f and not f.done():
            f.set_result(True)

    async def request(self, rid, ip, method, path, query, headers_json, body, start, chunk):
        headers = [(k.lower().encode('latin-1'), v.encode('latin-1')) for k, v in json.loads(headers_json)]
        scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'method': method, 'scheme': 'http',
                 'path': path, 'raw_path': path.encode(), 'query_string': query.encode(), 'root_path': '',
                 'headers': headers, 'client': (ip, 50000), 'server': ('afterlight.local', 8000), 'state': {}}
        gone = asyncio.get_running_loop().create_future()
        self.gone[rid] = gone
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': (body or '').encode(), 'more_body': False}
            await gone
            return {'type': 'http.disconnect'}

        async def send(m):
            if m['type'] == 'http.response.start':
                start(m['status'], json.dumps([[k.decode('latin-1'), v.decode('latin-1')] for k, v in m.get('headers', [])]))
            elif m['type'] == 'http.response.body':
                chunk(m.get('body', b'').decode('utf-8', 'replace'), bool(m.get('more_body')))
        try:
            await self.app(scope, receive, send)
        finally:
            self.gone.pop(rid, None)

    def stats(self) -> str:
        c = self.hub.con
        q = lambda s: c.execute(s).fetchone()[0]
        return json.dumps({'stores_registered': q('SELECT COUNT(*) FROM stores WHERE total_tables IS NOT NULL'),
                           'devices': q('SELECT COUNT(*) FROM devices'), 'waves': q('SELECT COUNT(*) FROM waves'),
                           'offers': q('SELECT COUNT(*) FROM offers'), 'ledger': q('SELECT COUNT(*) FROM ledger'),
                           'paid': q('SELECT COALESCE(SUM(amount),0) FROM ledger'), 'events': q('SELECT COUNT(*) FROM events'),
                           'population': q('SELECT COUNT(*) FROM population'), 'python': sys.version.split()[0],
                           'pending': q("SELECT COUNT(*) FROM pending_devices WHERE status IN ('waiting_store','ready')"),
                           'reports': self._report_rows()})

    def _report_rows(self) -> int:
        p = self.hub.reports_path()
        if not os.path.exists(p):
            return 0
        with open(p, encoding='utf-8') as f:
            return max(0, sum(1 for _ in f) - 1)          # 머리줄 빼고


def qr_matrix(text: str) -> str:
    """가상 ESP8266 OLED용 QR(오류 정정 L, 가장 작은 판). 펌웨어 drawQR과 같은 규칙: 용량표로 판을 고른다.
    QR 계산은 단말(QRCode 라이브러리)이 하는 일이라 허브와 상관없이 이 페이지의 파이썬으로 만든다."""
    import segno
    q = segno.make(text, error='l', micro=False, boost_error=False)
    return json.dumps({'version': q.version, 'rows': [''.join('1' if c else '0' for c in row) for row in q.matrix]})
