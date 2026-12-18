"""허브 HTTP 서버 (FastAPI). 화면 3개, 가게 단말, 운영자가 모두 이 API 하나를 쓴다.

    uvicorn afterlight.api:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import signal
import time
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from contextlib import asynccontextmanager

from fastapi import Body, Depends, FastAPI, Header, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .hub import Hub, HubError

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')
COOKIE = 'al_sid'


class Broker:
    """SSE 구독자에게 이벤트를 나눠 준다. 느린 구독자는 넘치는 이벤트를 버린다."""

    def __init__(self):
        self.subs: set[asyncio.Queue] = set()
        self.closing = False
        self.loop: asyncio.AbstractEventLoop | None = None   # lifespan에서 정함

    def publish(self, type_: str, area: str | None, payload: dict):
        """허브 이벤트를 구독자에게. 회차 시작·가게 등록처럼 스레드에서 처리한 요청도 여기로 오는데,
        asyncio 큐는 스레드 안전하지 않으므로 그때는 이벤트 루프에 넘겨서 넣는다."""
        msg = json.dumps({'type': type_, 'area': area, 'data': payload, 'ts': time.time()}, ensure_ascii=False)
        loop = self.loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is None or running is loop or loop.is_closed():
            self._put(msg)
        else:
            loop.call_soon_threadsafe(self._put, msg)

    def close(self):
        """서버가 꺼질 때: 열린 스트림에 끝 신호를 넣는다. 안 그러면 uvicorn이 스트림이 끝나기를 계속 기다린다."""
        self.closing = True
        for q in list(self.subs):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass

    def _put(self, msg: str):
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass


def create_app(cfg: Settings | None = None, hub: Hub | None = None) -> FastAPI:
    cfg = cfg or Settings()
    hub = hub or Hub(cfg)
    broker = Broker()
    hub.sinks.append(broker.publish)

    @asynccontextmanager
    async def lifespan(_app):
        async def loop():
            while True:
                await asyncio.sleep(5)
                try:
                    if hub.expire():
                        broker.publish('expire', None, {})
                except Exception:  # noqa: BLE001
                    pass
        task = asyncio.create_task(loop())
        broker.loop = asyncio.get_running_loop()
        # uvicorn은 종료 신호를 받으면 열린 연결이 끝나기를 기다린 뒤에야 lifespan 종료를 부른다. SSE는 스스로
        # 끝나지 않으므로, uvicorn의 신호 처리기 앞에 스트림을 닫는 처리기를 끼운다(원래 처리기는 그대로 부른다).
        aloop = asyncio.get_running_loop()
        prev = {}

        def _closer(signum, frame):
            aloop.call_soon_threadsafe(broker.close)
            p = prev.get(signum)
            if callable(p):
                p(signum, frame)
            elif p == signal.SIG_DFL:              # uvicorn 밖에서 켠 경우: 원래 동작(종료)대로
                signal.signal(signum, signal.SIG_DFL)
                os.kill(os.getpid(), signum)
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                prev[sig] = signal.getsignal(sig)
                signal.signal(sig, _closer)
            except (ValueError, OSError):          # 주 스레드가 아니면(테스트 클라이언트) 건너뛴다
                prev.pop(sig, None)
        yield
        broker.close()
        task.cancel()
        for sig, p in prev.items():
            try:
                signal.signal(sig, p)
            except (ValueError, OSError, TypeError):
                pass

    app = FastAPI(title='AFTERLIGHT hub', docs_url='/api/docs', openapi_url='/api/openapi.json', lifespan=lifespan)
    app.state.hub, app.state.cfg, app.state.broker = hub, cfg, broker
    hits: dict[str, deque] = defaultdict(deque)
    hello_hits: dict[str, deque] = defaultdict(deque)

    @app.exception_handler(HubError)
    async def _hub_error(_req: Request, e: HubError):
        return JSONResponse({'error': e.code, 'message': e.msg}, status_code=e.status)

    def _over(book: dict, req: Request, window: float, limit: int) -> bool:
        peer = req.client.host if req.client else '?'
        # 손님 IP 헤더는 같은 기기의 터널(cloudflared → 127.0.0.1)이 붙인 것만 믿는다. 같은 망의 다른 기기가
        # 헤더를 위조해 요청 한도를 피하지 못하게.
        if peer in ('127.0.0.1', '::1', 'localhost', 'testclient'):
            ip = req.headers.get('cf-connecting-ip') or req.headers.get('x-forwarded-for', '').split(',')[0].strip() or peer
        else:
            ip = peer
        q, now = book[ip], time.monotonic()
        while q and now - q[0] > window:
            q.popleft()
        if len(book) > 5000:                     # 밤새 접속한 IP 기록이 쌓이지 않게 빈 기록은 지운다
            for k in [k for k, v in book.items() if not v or now - v[-1] > window]:
                book.pop(k, None)
            q = book[ip]
        if len(q) >= limit:
            return True
        q.append(now)
        return False

    @app.middleware('http')
    async def _limit(req: Request, call_next):
        p = req.url.path
        if ((p.startswith('/api/offers') or p == '/api/session') and _over(hits, req, 10, cfg.rate_per_10s)) or \
                (p == '/api/device/hello' and _over(hello_hits, req, 60, 30)):     # 단말 인사: IP당 분당 30회
            return JSONResponse({'error': 'rate_limited', 'message': '잠시 후 다시 시도'}, status_code=429)
        return await call_next(req)

    # ---------- 인증 ----------
    def admin(x_admin_token: str = Header(''), k: str = Query('')):
        if not secrets.compare_digest(x_admin_token or k, cfg.admin_token):
            raise HubError(401, 'bad_admin_token', '운영자 토큰이 맞지 않음')

    async def store(x_store_token: str = Header('')):
        return hub.store_by_token(x_store_token)

    # ---------- 공통 ----------
    @app.get('/api/health')
    def health():
        return hub.health()

    @app.get('/favicon.ico', include_in_schema=False)
    def favicon():                                 # 브라우저가 저절로 찾는 아이콘: 404 대신 빈 응답(키오스크 콘솔·로그 깨끗하게)
        return Response(status_code=204)

    @app.get('/api/qr.svg')
    def qr(d: str = Query(..., max_length=300)):
        import segno
        buf = io.BytesIO()
        segno.make(d, error='m').save(buf, kind='svg', scale=8, border=2, dark='#0b1020')
        return Response(buf.getvalue(), media_type='image/svg+xml')

    # ---------- 시민 ----------
    # 시민 요청은 가장 많이 몰린다(100명 동시). 파이에서는 웹 프레임워크의 요청 처리(스레드 넘기기, 응답 JSON 변환)가
    # 계산보다 훨씬 비싸서(저사양 실측: 허브 계산은 7%), 이 다섯 개는 이벤트 루프에서 바로 처리하고 JSON을 바로 보낸다.
    # 디스크 확정 기록이 없는 짧은 작업이라 루프를 오래 막지 않는다(지급·회차 같은 확정 기록은 그대로 스레드).
    # 세션 쿠키는 허브가 서명해서 준다. 쿠키를 버리거나 아무 값을 만들어 보내는 요청이 추천마다 새 손님이 되어
    # 1순위 자리를 2분씩 잡아 배정을 비우지 못하게, 추천(/api/offers)은 허브가 준 세션에만 새로 만든다.
    # 서명 키는 운영자 토큰(data/secrets.json에 남음)에서 만들어 허브를 다시 켜도 손님 세션이 이어진다.
    # 서명 키는 관리자 토큰과 따로 data/secrets.json에 둔다: 관리자 토큰을 바꿔도(유출 등) 시민의 코드가 사라지지 않게
    skey = hashlib.sha256(b'al_sid:' + cfg.cookie_key().encode()).digest()

    def _sign(tok: str) -> str:
        return tok + '.' + hmac.new(skey, tok.encode(), hashlib.sha256).hexdigest()[:24]

    def _sid(req: Request) -> tuple[str, bool]:
        sid = req.cookies.get(COOKIE)
        if (sid and len(sid) <= 64 and sid.isascii() and '.' in sid      # 비ASCII는 compare_digest가 TypeError
                and hmac.compare_digest(_sign(sid.rsplit('.', 1)[0]), sid)):
            return sid, False
        return _sign(secrets.token_urlsafe(16)), True

    def _reply(content, sid: str, new: bool, status: int = 200) -> JSONResponse:
        r = JSONResponse(content, status_code=status)
        if new:
            r.set_cookie(COOKIE, sid, max_age=86400, httponly=True, samesite='lax')
        return r

    @app.post('/api/session')
    async def new_session(req: Request):
        sid, new = _sid(req)
        return _reply({'session': 'ok'}, sid, new)

    @app.get('/api/offers')
    async def get_offers(req: Request, origin: str = Query(..., max_length=40)):
        sid, new = _sid(req)
        if new:                                    # 쿠키를 받은 뒤 다시 요청하면 된다(시민 화면은 저절로 한 번 더)
            hub.area_of_origin(origin)             # 없는 출구는 그대로 404
            return _reply({'error': 'no_session', 'message': '쿠키(사이트 데이터)를 허용한 뒤 다시 열어 주세요'},
                          sid, new, status=428)
        return _reply(hub.offers(sid, origin), sid, new)

    @app.post('/api/offers/{oid}/choose')
    async def choose(oid: str, req: Request, body: dict = Body(...)):
        sid, new = _sid(req)
        return _reply(hub.choose(sid, oid, str(body.get('store_id', ''))), sid, new)

    @app.post('/api/offers/{oid}/cancel')
    async def cancel(oid: str, req: Request):
        sid, new = _sid(req)
        return _reply(hub.cancel(sid, oid), sid, new)

    @app.get('/api/me')
    async def me(req: Request):
        sid, new = _sid(req)
        r = hub.con.execute('SELECT id FROM offers WHERE session=? ORDER BY created_at DESC LIMIT 1', (sid,)).fetchone()
        return _reply({'offer': hub.offer_view(r['id']) if r else None, 'wallet': hub.wallet(sid)}, sid, new)

    # ---------- 사장님 ----------
    @app.get('/api/store/me')
    async def store_me(s=Depends(store)):
        a = hub.areas[s['area']]
        incoming = hub.con.execute("SELECT COUNT(*) FROM offers WHERE chosen_store=? AND status='chosen'",
                                   (s['id'],)).fetchone()[0]
        visits = hub.con.execute("SELECT COUNT(*) FROM offers WHERE chosen_store=? AND status='visited'",
                                 (s['id'],)).fetchone()[0]
        return {'store_id': s['id'], 'name': s['display_name'] or a.name_of(s['id']), 'area': s['area'],
                'total': s['total_tables'], 'used': s['used_tables'], 'open_from': s['open_from'],
                'open_to': s['open_to'], 'incoming': incoming, 'visits': visits}

    @app.post('/api/store/tables')
    async def store_tables(body: dict = Body(...), s=Depends(store)):
        return hub.set_tables(s['id'], used=_int(body.get('used')), delta=_int(body.get('delta')),
                              total=_int(body.get('total')))

    # 지급은 확정 기록(디스크 동기화)이라 이벤트 루프를 막지 않게 스레드에서 처리한다(async가 아님)
    @app.post('/api/store/visits')
    def store_visit(body: dict = Body(...), s=Depends(store)):
        return hub.confirm_visit(s['id'], str(body.get('code', '')).strip(), str(body.get('result', 'seated')))

    # ---------- 가게 단말(ESP32) ----------
    # 가게 단말·사장님 요청은 async로 받아 스레드 대기열을 건너뛴다: 붐빌 때도 1초 안에 반영(F8·F9)
    @app.post('/api/device/tables')
    async def device_tables(body: dict = Body(...), x_device_token: str = Header('')):
        # 숫자를 통째로: {"used": 7} / {"total": 10} / 둘 다. 없으면 예전처럼 +1/−1(delta·seq)
        if body.get('used') is not None or body.get('total') is not None:
            return hub.device_set(str(body.get('device_id', '')), x_device_token,
                                  _int(body.get('used')), _int(body.get('total')))
        return hub.device_tables(str(body.get('device_id', '')), x_device_token, _int(body.get('delta')) or 0,
                                 _int(body.get('seq')) or 0)

    @app.get('/api/device/state')
    async def device_state(req: Request, device_id: str = Query(...), x_device_token: str = Header('')):
        return hub.device_state(device_id, x_device_token) | {'public_base': _base(cfg, req)}

    # ---------- 가게 단말(ESP8266, QR 연결) docs/DEVICE_SETUP_API.md ----------
    @app.post('/api/device/hello')
    async def device_hello(req: Request, body: dict = Body(...)):
        r = hub.device_hello(str(body.get('device_id', '')), str(body.get('claim', '')), str(body.get('fw') or ''),
                             bool(body.get('display')))
        return {'setup_url': f"{_setup_base(cfg, req)}/S/{r['code']}", 'public_base': _base(cfg, req),
                'paired': r['status'] != 'waiting_store'}

    @app.get('/api/device/config')
    async def device_config(req: Request, device_id: str = Query(..., max_length=40), claim: str = Query('', max_length=64),
                            x_device_token: str = Header('')):
        c = hub.device_config(device_id, claim, x_device_token)
        if c is None:
            return JSONResponse({'status': 'pending'}, status_code=202)
        return c | {'public_base': _base(cfg, req)}

    @app.post('/api/device/report')
    async def device_report(req: Request, x_device_token: str = Header('')):
        raw = await req.body()
        if len(raw) > 1000:
            raise HubError(422, 'bad_csv', 'CSV 한 줄이 너무 김')
        return hub.device_report(x_device_token, raw.decode('utf-8', 'replace')) | {'public_base': _base(cfg, req)}

    @app.get('/api/setup/{code}')
    async def setup_info(code: str):
        return hub.setup_info(code)

    @app.post('/api/setup/{code}/store')
    async def setup_store(code: str, body: dict = Body(...)):
        return hub.setup_store(code, str(body.get('store_code', '')))

    @app.post('/api/setup/{code}/complete')                      # 단말 연결은 확정 기록이라 스레드에서
    def setup_complete(code: str, body: dict = Body(...)):
        return hub.setup_complete(code, str(body.get('store_code', '')), body.get('lat'), body.get('lon'),
                                  body.get('accuracy_m'), _int(body.get('total')), _int(body.get('used')))

    @app.get('/api/setup/{code}/status')
    async def setup_status(code: str):
        return hub.setup_status(code)

    @app.get('/api/export/device_reports.csv', dependencies=[Depends(admin)])
    def export_reports():
        return Response(hub.export_reports_csv(), media_type='text/csv; charset=utf-8')

    @app.get('/api/export/stores.csv', dependencies=[Depends(admin)])
    def export_stores():
        return Response(hub.export_stores_csv(), media_type='text/csv; charset=utf-8')

    @app.get('/api/admin/pending_devices', dependencies=[Depends(admin)])
    def admin_pending(req: Request):
        base, rows = _setup_base(cfg, req), hub.pending_devices()
        for r in rows:
            r['setup_url'] = f"{base}/S/{r.pop('code')}"
        return rows

    # ---------- 운영자 ----------
    @app.get('/api/admin/stores', dependencies=[Depends(admin)])
    def admin_stores(area: str, q: str = Query('', max_length=40), limit: int = Query(30, ge=1, le=200)):
        a = hub.area(area)
        o = next(iter(a.origins))
        rows = {r['id']: r for r in hub.con.execute('SELECT * FROM stores WHERE area=? AND total_tables IS NOT NULL',
                                                    (area,))}
        idx = [i for i, n in enumerate(a.names) if q in n] if q else [a.index[s] for s in rows if s in a.index]
        idx = sorted(idx, key=lambda i: a.dist[o][i])[:limit]
        return [{'id': a.ids[i], 'name': a.names[i], 'dist': round(float(a.dist[o][i])),
                 'tables_est': int(a.tables_est[i]),
                 'registered': a.ids[i] in rows,
                 'total': rows[a.ids[i]]['total_tables'] if a.ids[i] in rows else None,
                 'used': rows[a.ids[i]]['used_tables'] if a.ids[i] in rows else None} for i in idx]

    @app.post('/api/admin/stores/{store_id}/register', dependencies=[Depends(admin)])
    def admin_register(store_id: str, req: Request, body: dict = Body(...)):
        r = hub.register_store(store_id, _int(body.get('total')) or 0, body.get('open_from') or '00:00',
                               body.get('open_to') or '23:59', bool(body.get('participating', True)),
                               _int(body.get('used')), body.get('name'))
        return r | {'owner_url': f"{_base(cfg, req)}/o/{r['token']}"}

    @app.post('/api/admin/stores/{store_id}/tables', dependencies=[Depends(admin)])
    def admin_tables(store_id: str, body: dict = Body(...)):
        return hub.set_tables(store_id, used=_int(body.get('used')), delta=_int(body.get('delta')),
                              total=_int(body.get('total')))

    @app.post('/api/admin/devices', dependencies=[Depends(admin)])
    def admin_device(body: dict = Body(...)):
        dev, sid = str(body.get('device_id', '')).strip(), str(body.get('store_id', '')).strip()
        if not dev or len(dev) > 40:
            raise HubError(422, 'bad_device_id', '단말 id는 1~40자')
        tok = body.get('token')
        return hub.bind_device(dev, sid, str(tok).strip() if tok else None)

    @app.get('/api/admin/suggest', dependencies=[Depends(admin)])
    def admin_suggest(area: str):
        return hub.suggest_view(area)

    @app.post('/api/admin/waves', dependencies=[Depends(admin)])
    def admin_wave(body: dict = Body(...)):
        return hub.start_wave(str(body.get('area', '')), body.get('origin'), _int(body.get('people')))

    @app.post('/api/admin/clock', dependencies=[Depends(admin)])
    def admin_clock(body: dict = Body(...)):
        return hub.set_clock(body.get('now'))

    @app.post('/api/admin/preset', dependencies=[Depends(admin)])
    def admin_preset(body: dict = Body(...)):
        return hub.apply_preset(str(body.get('name', '')), str(body.get('area', '')))

    @app.get('/api/admin/params', dependencies=[Depends(admin)])
    def admin_params():
        return hub.params()

    @app.patch('/api/admin/params', dependencies=[Depends(admin)])
    def admin_set_params(body: dict = Body(...)):
        body = dict(body)
        reset = bool(body.pop('reset', False))
        return hub.set_params(body, reset=reset)

    @app.get('/api/admin/report', dependencies=[Depends(admin)])
    def admin_report(wave_id: int):
        return hub.report(wave_id)

    @app.post('/api/admin/replay', dependencies=[Depends(admin)])
    def admin_replay(body: dict = Body(...)):
        return hub.start_replay(str(body.get('start', '')), body.get('speed', 1))

    @app.delete('/api/admin/replay', dependencies=[Depends(admin)])
    def admin_replay_stop():
        return hub.stop_replay()

    @app.post('/api/admin/reset', dependencies=[Depends(admin)])
    def admin_reset():
        return hub.reset_demo()

    @app.get('/api/admin/qr-links', dependencies=[Depends(admin)])
    def admin_links(req: Request):
        base = _base(cfg, req)
        return [{'origin': o, 'area': k, 'url': f'{base}/c?o={o}'} for k, a in hub.areas.items() for o in a.origins]

    # ---------- 상황판 ----------
    @app.get('/api/board/qr')
    def board_qr(area: str, req: Request):
        """상황판 구석에 띄울 시민용 QR 주소(토큰 없음). 공개 주소가 있으면 그것, 없으면 같은 와이파이의 허브 주소.
        임시 터널 주소는 켤 때마다 바뀌므로 인쇄한 QR 대신 이 화면을 찍게 한다."""
        a = hub.area(area)
        base, kind = _citizen_base(cfg, req)
        return {'base': base, 'kind': kind, 'origins': [{'id': o, 'name': v['name'], 'url': f'{base}/c?o={o}'}
                                                         for o, v in a.origins.items()]}


    @app.get('/api/board/stores')
    def board_stores(area: str):
        return hub.board_stores(area)

    @app.get('/api/board/state')
    def board_state(area: str):
        return hub.board_state(area)

    @app.get('/api/map/state')
    def map_state(area: str, origin: str = Query('', max_length=40)):
        return hub.map_view(area, origin or None)

    @app.get('/api/stream')
    async def stream(req: Request):
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        broker.subs.add(q)

        async def gen():
            try:
                yield 'retry: 3000\n\n'
                while not broker.closing:
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15)
                        if msg is None:                # 서버 종료: 브라우저는 retry 3초 뒤 다시 붙는다
                            break
                        yield f'data: {msg}\n\n'
                    except asyncio.TimeoutError:
                        if await req.is_disconnected():
                            break
                        yield ': ping\n\n'
            finally:
                broker.subs.discard(q)
        return StreamingResponse(gen(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    # ---------- 화면 ----------
    app.mount('/static', StaticFiles(directory=WEB), name='static')

    @app.get('/')
    def root():
        o = next(iter(next(iter(hub.areas.values())).origins))
        return RedirectResponse(f'/c?o={o}')

    @app.get('/c')
    def citizen_page():
        return FileResponse(os.path.join(WEB, 'citizen.html'))

    @app.get('/o/{token}')
    def owner_page(token: str):
        return FileResponse(os.path.join(WEB, 'owner.html'))

    @app.get('/board')
    def board_page():
        return FileResponse(os.path.join(WEB, 'board.html'))

    @app.get('/S/{code}')
    @app.get('/s/{code}')
    def setup_short(code: str):                    # 단말 QR(대문자 영숫자) → 설정 화면
        return RedirectResponse('/setup?code=' + urllib.parse.quote(code.upper()), status_code=302)

    @app.get('/setup')
    def setup_page():
        return FileResponse(os.path.join(WEB, 'setup.html'))

    @app.get('/map')
    def map_page():
        return FileResponse(os.path.join(WEB, 'map.html'))

    return app


def _int(v):
    """사람이 친 숫자를 정수로. '3,000' '3000명' ' 3000 ' 3000.0 은 받고, 2.5·'abc'·True는 거절(422)."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise HubError(422, 'bad_number', f'숫자가 아님: {v}')
    if isinstance(v, int):
        return v
    s = re.sub(r'[,\s]|명|개|팀|테이블|석', '', str(v)) if isinstance(v, str) else v
    try:
        f = float(s)
    except (TypeError, ValueError):
        raise HubError(422, 'bad_number', f'숫자가 아님: {v}') from None
    if not math.isfinite(f) or f != int(f):
        raise HubError(422, 'bad_number', f'정수가 아님: {v}')
    return int(f)


_tunnel = {'t': 0.0, 'url': ''}


def _quick_tunnel_url(cfg: Settings) -> str:
    """임시 터널이면 cloudflared 지표 서버(/quicktunnel)에서 지금 주소를 읽는다. 60초 동안 기억한다."""
    if time.monotonic() - _tunnel['t'] < 60:
        return _tunnel['url']
    url = ''
    try:
        with urllib.request.urlopen(cfg.tunnel_metrics.rstrip('/') + '/quicktunnel', timeout=0.5) as r:
            host = json.loads(r.read()).get('hostname') or ''
            url = f'https://{host}' if host else ''
    except Exception:  # noqa: BLE001
        pass
    _tunnel.update(t=time.monotonic(), url=url)
    return url


def _lan_ip() -> str:
    """이 기기의 같은 망 주소(패킷은 보내지 않는다)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(('10.255.255.255', 1))
            return s.getsockname()[0]
    except OSError:
        return ''


def _citizen_base(cfg: Settings, req: Request) -> tuple[str, str]:
    if cfg.public_url:
        return cfg.public_url.rstrip('/'), 'fixed'
    t = _quick_tunnel_url(cfg)
    if t:
        return t, 'tunnel'
    host = req.url.hostname or ''
    if host in ('localhost', '127.0.0.1', '::1', 'testserver'):
        ip = _lan_ip()
        if ip:
            return f'http://{ip}:{req.url.port or 8000}', 'lan'
    return str(req.base_url).rstrip('/'), 'lan'


def _base(cfg: Settings, req: Request) -> str:
    if cfg.public_url:
        return cfg.public_url.rstrip('/')
    return _quick_tunnel_url(cfg) or str(req.base_url).rstrip('/')


def _setup_base(cfg: Settings, req: Request) -> str:
    """단말 설정 QR(/S/코드) 주소. 휴대폰 브라우저는 https에서만 GPS를 주므로 https를 먼저 쓴다:
    AFTERLIGHT_SETUP_URL → https 공개 주소 → 임시 터널(cloudflared) → 공개 주소(http 고정 IP면 지도 핀으로 위치).
    단말 ↔ 허브 통신(public_base)과 시민·사장님 QR은 그대로 공개 주소를 쓴다."""
    if cfg.setup_url:
        return cfg.setup_url.rstrip('/')
    if cfg.public_url.startswith('https://'):
        return cfg.public_url.rstrip('/')
    return _quick_tunnel_url(cfg) or _base(cfg, req)


app = create_app() if os.environ.get('AFTERLIGHT_NO_APP') != '1' else None
