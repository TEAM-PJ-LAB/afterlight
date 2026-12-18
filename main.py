#!/usr/bin/env python3
"""AFTERLIGHT 한 번에 실행: 준비 → 전체 검증 → result.md → 허브 실행.

    python3 main.py              # 전부(파이에서 이것 하나만 치면 된다)
    python3 main.py --check      # 검증만 하고 result.md를 쓴 뒤 끝낸다
    python3 main.py --run        # 검증 없이 허브만 실행
    python3 main.py --soak 240   # 연속 가동 시험 시간(분). 기본 10분, PRD T12 전체는 240
    python3 main.py --quick      # 빠른 확인(연속 가동 2분)
    python3 main.py --install    # 전원만 꽂으면 켜지게 systemd에 설치(sudo deploy/install.sh)

검증은 임시 DB와 다른 포트에서 한다. 실제 DB(data/afterlight.db)와 실행 중인 서비스는 건드리지 않는다.
처음 실행하면 .venv를 만들고 필요한 패키지를 설치한다(인터넷 필요).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
# USB(exFAT·FAT)에는 가상환경을 못 만들 수 있어 AFTERLIGHT_VENV로 다른 곳을 쓸 수 있다(start.sh가 알아서 정함)
VENV = os.path.abspath(os.path.expanduser(os.environ.get('AFTERLIGHT_VENV') or os.path.join(ROOT, '.venv')))
VPY = os.path.join(VENV, 'bin', 'python')
HOME_VENV = os.path.join(os.path.expanduser('~'), '.afterlight-venv')
RESULT = os.path.join(ROOT, 'result.md')
ENV_FILE = '/etc/afterlight.env'
REQ_CORE = ['fastapi>=0.110', 'uvicorn[standard]>=0.29', 'numpy>=1.26', 'segno>=1.6', 'httpx>=0.27', 'pytest>=8.0']
REQ_OPTIONAL = ['scipy>=1.11', 'networkx>=3.2', 'pandas>=2.1', 'pyproj>=3.6']   # 없으면 그 테스트만 건너뜀


def say(msg: str = '') -> None:
    print(msg, flush=True)


# ====================================================================== 1. 준비(가상환경)
def bootstrap(args) -> None:
    """.venv의 파이썬으로 다시 실행한다. 없으면 만들고 패키지를 설치한다."""
    global VENV, VPY                                   # 함수 맨 앞에 둬야 한다(쓰고 나서 선언하면 SyntaxError)
    want = hashlib.sha1(json.dumps([REQ_CORE, REQ_OPTIONAL]).encode()).hexdigest()
    if os.path.abspath(sys.prefix) == os.path.abspath(VENV):
        st = os.path.join(VENV, '.afterlight_req')     # 가상환경 안이어도 패키지 설치가 끝난 경우만 바로 진행
        if os.path.exists(st) and open(st).read().strip() == want:   # (install.sh의 .venv엔 httpx 등이 없다)
            return
    if sys.version_info < (3, 10):
        sys.exit(f'파이썬 3.10 이상이 필요합니다(지금 {platform.python_version()}).')
    if os.path.exists(VPY) and subprocess.run([VPY, '-c', 'pass'], capture_output=True).returncode != 0:
        say(f'[준비] 다른 컴퓨터에서 만든 가상환경이라 쓸 수 없어 다시 만듭니다: {VENV}')
        shutil.rmtree(VENV, ignore_errors=True)
    if not os.path.exists(VPY):
        say(f'[준비] 파이썬 가상환경을 만듭니다: {VENV}')
        r = subprocess.run([sys.executable, '-m', 'venv', VENV])
        if r.returncode != 0 and VENV != HOME_VENV:       # USB 파일시스템이 링크를 못 만들 때 등
            shutil.rmtree(VENV, ignore_errors=True)
            VENV, VPY = HOME_VENV, os.path.join(HOME_VENV, 'bin', 'python')
            os.environ['AFTERLIGHT_VENV'] = VENV           # 다시 실행될 main.py도 같은 곳을 쓰게
            say(f'[준비] 이 위치엔 못 만들어 대신 여기에 만듭니다: {VENV}')
            shutil.rmtree(VENV, ignore_errors=True)
            r = subprocess.run([sys.executable, '-m', 'venv', VENV])
        if r.returncode != 0:
            sys.exit('가상환경을 만들지 못했습니다. 먼저: sudo apt install -y python3-venv python3-pip')
    stamp = os.path.join(VENV, '.afterlight_req')
    want = hashlib.sha1(json.dumps([REQ_CORE, REQ_OPTIONAL]).encode()).hexdigest()
    have = open(stamp).read().strip() if os.path.exists(stamp) else ''
    if have != want:
        say('[준비] 필요한 패키지를 설치합니다(처음 한 번, 몇 분 걸릴 수 있음)')
        pip = [VPY, '-m', 'pip', 'install', '--disable-pip-version-check', '-q']
        subprocess.run(pip + ['--upgrade', 'pip'])
        if subprocess.run(pip + REQ_CORE).returncode != 0:
            sys.exit('필수 패키지를 설치하지 못했습니다. 인터넷 연결을 확인하고 다시 실행하세요.')
        for p in REQ_OPTIONAL:                       # 검증 보조용. 실패해도 계속(그 테스트만 건너뜀)
            if subprocess.run(pip + [p]).returncode != 0:
                say(f'  (선택 패키지 {p} 설치 실패: 그 테스트만 건너뜁니다)')
        with open(stamp, 'w') as f:
            f.write(want)
    os.execv(VPY, [VPY, os.path.abspath(__file__)] + sys.argv[1:])


# ====================================================================== 공통 도구
def load_env_file() -> dict:
    out = {}
    try:
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def sh(cmd: list, timeout: float = 15) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:  # noqa: BLE001
        return ''


def free_port() -> int:
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def port_busy(port: int) -> bool:
    s = socket.socket()
    s.settimeout(0.5)
    try:
        return s.connect_ex(('127.0.0.1', port)) == 0
    finally:
        s.close()


def is_pi() -> bool:
    try:
        return 'raspberry' in open('/proc/device-tree/model').read().lower()
    except OSError:
        return False


def pi_model() -> str:
    try:
        return open('/proc/device-tree/model').read().strip('\x00 \n')
    except OSError:
        return f'{platform.system()} {platform.machine()} (라즈베리파이 아님)'


def cpu_temp() -> float | None:
    try:
        return int(open('/sys/class/thermal/thermal_zone0/temp').read()) / 1000
    except (OSError, ValueError):
        return None


def throttled() -> str | None:
    out = sh(['vcgencmd', 'get_throttled'])
    return out.split('=', 1)[1] if '=' in out else None


def rss_mb(pid: int) -> float | None:
    try:
        for line in open(f'/proc/{pid}/status'):
            if line.startswith('VmRSS:'):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    out = sh(['ps', '-o', 'rss=', '-p', str(pid)])
    return int(out) / 1024 if out.isdigit() else None


def mem_total_mb() -> float | None:
    try:
        for line in open('/proc/meminfo'):
            if line.startswith('MemTotal:'):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    out = sh(['sysctl', '-n', 'hw.memsize'])
    return int(out) / 1048576 if out.isdigit() else None


# ====================================================================== 검증 결과 모음
class Report:
    def __init__(self):
        self.rows = []          # (구분, PRD 항목, 이름, 상태, 값, 기준)
        self.details = []       # (제목, 본문)
        self.started = datetime.now()

    def add(self, group: str, prd: str, name: str, status: str, value: str = '', crit: str = '') -> None:
        icon = {'pass': '✅', 'fail': '❌', 'warn': '⚠️', 'skip': '➖'}[status]
        self.rows.append((group, prd, name, status, value, crit))
        say(f'  {icon} {name}: {value}')

    def check(self, group, prd, name, ok, value='', crit='', warn_only=False):
        self.add(group, prd, name, 'pass' if ok else ('warn' if warn_only else 'fail'), value, crit)
        return ok

    def detail(self, title: str, body: str) -> None:
        self.details.append((title, body))

    def count(self, st: str) -> int:
        return sum(1 for r in self.rows if r[3] == st)


# ====================================================================== 검증용 서버
class Server:
    """임시 DB로 uvicorn을 띄운다. 실제 DB·설정은 쓰지 않는다."""

    def __init__(self, work: str, port: int, admin: str):
        self.work, self.port, self.admin = work, port, admin
        self.base = f'http://127.0.0.1:{port}'
        self.proc = None
        self.log = open(os.path.join(work, 'server.log'), 'ab')

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith('AFTERLIGHT_')}
        env.update({'AFTERLIGHT_DB_PATH': os.path.join(self.work, 'verify.db'),
                    'AFTERLIGHT_PARAMS_PATH': os.path.join(self.work, 'params.json'),
                    'AFTERLIGHT_REC_DIR': os.path.join(self.work, 'rec'),
                    'AFTERLIGHT_ADMIN_TOKEN': self.admin,
                    'AFTERLIGHT_TUNNEL_METRICS': 'http://127.0.0.1:9',   # 실제 터널 주소를 끌어오지 않게
                    'PYTHONUNBUFFERED': '1'})
        return env

    def start(self, timeout: float = 120) -> float | None:
        """띄우고 /api/health가 정상이 될 때까지 걸린 초. 실패하면 None."""
        t = time.perf_counter()
        self.proc = subprocess.Popen([VPY, '-m', 'uvicorn', 'afterlight.api:app', '--host', '127.0.0.1',
                                      '--port', str(self.port), '--proxy-headers', '--forwarded-allow-ips', '127.0.0.1'],
                                     cwd=ROOT, env=self.env(), stdout=self.log, stderr=subprocess.STDOUT)
        import httpx
        while time.perf_counter() - t < timeout:
            if self.proc.poll() is not None:
                return None
            try:
                if httpx.get(self.base + '/api/health', timeout=2).json().get('ok'):
                    return time.perf_counter() - t
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.2)
        return None

    def kill(self, hard: bool = True) -> None:
        if self.proc and self.proc.poll() is None:
            (self.proc.kill if hard else self.proc.terminate)()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def tail(self, n: int = 40) -> str:
        try:
            with open(os.path.join(self.work, 'server.log'), 'rb') as f:
                return b''.join(f.readlines()[-n:]).decode(errors='replace')
        except OSError:
            return ''


# ====================================================================== 2. 검증
def check_environment(rp: Report) -> None:
    say('\n[1/8] 기기·환경')
    g = '환경'
    rp.add(g, '-', '기기', 'pass', pi_model())
    rp.add(g, '-', '파이썬', 'pass', platform.python_version())
    mem = mem_total_mb()
    if mem:
        rp.check(g, '-', '메모리', mem >= 1800, f'{mem / 1024:.1f}GB', '2GB 이상 권장', warn_only=True)
    du = shutil.disk_usage(ROOT)
    rp.check(g, '-', '남은 저장 공간', du.free > 2 * 1024 ** 3, f'{du.free / 1024 ** 3:.1f}GB', '2GB 이상')
    t = cpu_temp()
    if t is not None:
        rp.check(g, 'T12', 'CPU 온도(지금)', t < 80, f'{t:.1f}°C', '80°C 미만')
    th = throttled()
    if th is not None:
        rp.check(g, 'T12', '스로틀링·저전압 기록', th == '0x0', th,
                 '0x0 (아니면 전원 어댑터·쿨러 확인)')
    elif is_pi():
        rp.add(g, 'T12', '스로틀링·저전압 기록', 'warn', 'vcgencmd 없음', '0x0')
    # 시계: PRD 'Pi 4면 RTC가 없으므로 NTP가 맞은 뒤 회차를 연다'
    ntp = sh(['timedatectl', 'show', '-p', 'NTPSynchronized', '--value'])
    if ntp:
        rp.check(g, '-', '시계 동기화(NTP)', ntp == 'yes', ntp, 'yes (아니면 회차가 안 열릴 수 있음)')
    rp.check(g, '-', '시계', datetime.now() >= datetime(2026, 12, 17), datetime.now().strftime('%Y-%m-%d %H:%M'),
             '2026-12-17 이후')

    # 필요한 파일
    for rel, need in [('data/stores.json', True), ('data/areas.json', True), ('config/areas.json', True),
                      ('data/walk.json', False), ('data/afterlight.db', False), ('data/secrets.json', False)]:
        ok = os.path.exists(os.path.join(ROOT, rel))
        why = {'data/walk.json': '없으면 직선×1.3 거리', 'data/afterlight.db': '노트북에서 녹화 인구·등록 가게를 복사',
               'data/secrets.json': '노트북과 같은 관리 토큰을 쓰려면 복사'}.get(rel, '필수')
        rp.check(g, '-', f'파일 {rel}', ok, '있음' if ok else '없음', why, warn_only=not need)
    raw = [f for f in os.listdir(os.path.join(ROOT, 'data', 'raw'))] if os.path.isdir(os.path.join(ROOT, 'data', 'raw')) else []
    if not any(f.endswith('.csv') for f in raw):
        rp.add(g, 'T1', '인허가 원본(data/raw/*.csv)', 'warn', '없음', 'T1 일부 테스트가 건너뜀(허브 운영에는 필요 없음)')

    # 실제 DB: 복사본으로 무결성·원장
    db = os.path.join(ROOT, 'data', 'afterlight.db')
    if os.path.exists(db):
        try:
            src = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=10)
            dst = sqlite3.connect(':memory:')
            src.backup(dst)
            src.close()
            ic = dst.execute('PRAGMA integrity_check').fetchone()[0]
            n = {t: dst.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
                 for t in ('stores', 'population', 'ledger', 'waves')
                 if dst.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone()}
            reg = dst.execute('SELECT COUNT(*) FROM stores WHERE total_tables IS NOT NULL').fetchone()[0] \
                if 'stores' in n else 0
            dst.close()
            rp.check(g, 'T13', '실제 DB 무결성', ic == 'ok', ic, 'ok')
            rp.add(g, '-', '실제 DB 내용', 'pass',
                   f"등록 가게 {reg}곳, 녹화 인구 {n.get('population', 0):,}건, 원장 {n.get('ledger', 0)}건, 회차 {n.get('waves', 0)}개")
        except Exception as e:  # noqa: BLE001
            rp.add(g, 'T13', '실제 DB 무결성', 'fail', repr(e)[:120], 'ok')

    # 운영 준비(경고만)
    envf = load_env_file()
    key = envf.get('SEOUL_API_KEY') or os.environ.get('SEOUL_API_KEY', '')
    rp.check(g, '-', '서울 API 키(SEOUL_API_KEY)', bool(key), '있음' if key else '없음',
             f'{ENV_FILE}에 넣으면 실시간 인구 수집', warn_only=True)
    if platform.system() == 'Linux':
        cf = shutil.which('cloudflared')
        rp.check(g, '-', '공개 주소용 cloudflared', bool(cf), cf or '없음', 'QR 공개 주소(없으면 같은 와이파이에서만)',
                 warn_only=True)
        br = shutil.which('chromium') or shutil.which('chromium-browser')
        rp.check(g, '-', '상황판 키오스크용 chromium', bool(br), br or '없음', '모니터 전체 화면', warn_only=True)
        svc = sh(['systemctl', 'is-active', 'afterlight-server'])
        rp.add(g, '-', '자동 시작 서비스(systemd)', 'pass' if svc == 'active' else 'warn', svc or '설치 안 됨',
               '전원만 꽂으면 켜지려면: python3 main.py --install')


def run_pytest(rp: Report, work: str) -> None:
    say('\n[2/8] 자동 테스트 T1~T5, T7 (파이에서 5~15분)')
    log = os.path.join(work, 'pytest.log')
    t = time.perf_counter()
    env = {k: v for k, v in os.environ.items() if not k.startswith('AFTERLIGHT_')}
    with open(log, 'w') as f:
        r = subprocess.run([VPY, '-m', 'pytest', '-q', '-rs', '-p', 'no:cacheprovider', 'tests'],
                           cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT)
    took = time.perf_counter() - t
    text = open(log, errors='replace').read()
    summary = next((ln.strip('= ').strip() for ln in reversed(text.splitlines())
                    if ' passed' in ln or ' failed' in ln or ' error' in ln), '결과를 읽지 못함')
    rp.check('자동 테스트', 'T1~T5,T7', 'pytest 전체', r.returncode == 0, f'{summary} ({took:.0f}초)', '실패 0')
    skips = [ln for ln in text.splitlines() if ln.startswith('SKIPPED')]
    if skips:
        rp.detail('건너뛴 테스트', '\n'.join(f'- {s}' for s in skips[:30]))
    if r.returncode != 0:
        fails = [ln for ln in text.splitlines() if ln.startswith(('FAILED', 'ERROR'))]
        rp.detail('실패한 테스트', '\n'.join(f'- {s}' for s in fails[:40]) + f'\n\n전체 기록: `{os.path.relpath(log, ROOT)}`')


def verify_server(rp: Report, work: str, soak_min: float) -> None:
    import httpx
    admin = 'verify-' + hashlib.sha1(os.urandom(16)).hexdigest()[:20]
    srv = Server(work, free_port(), admin)
    A = {'X-Admin-Token': admin}
    g = '허브'
    try:
        # ---------------------------------------------------------- 기동
        say('\n[3/8] 허브 서버 기동·화면')
        t = srv.start()
        if t is None:
            rp.add(g, 'T13', '서버 기동', 'fail', '뜨지 않음', '90초 안에 /api/health 정상')
            rp.detail('서버 기동 실패 기록', '```\n' + srv.tail() + '\n```')
            return
        rp.check(g, 'T13', '서버 기동 → /api/health 정상', t < 90, f'{t:.1f}초', '90초 미만(부팅 포함 기준)')
        c = httpx.Client(base_url=srv.base, timeout=30)
        h = c.get('/api/health').json()
        rp.check(g, '-', '서버 시계로 회차 열기 가능', h.get('time_ok'), str(h.get('kst')), '2026-12-17 이후')
        dm = h.get('disk_ms') or 0
        rp.check(g, 'T6', 'SD 확정 쓰기 시간', dm <= 20, f'{dm}ms', '20ms 이하(넘으면 DB를 USB SSD로)', warn_only=True)
        rp.add(g, '-', '지역별 가게 수', 'pass', ', '.join(f'{k} {v:,}곳' for k, v in (h.get('areas') or {}).items()))
        pages = {'/': '첫 화면', '/c?o=ddp': '시민 화면', '/board?area=ddp': '상황판', '/api/qr.svg?d=test': 'QR 이미지'}
        bad = []
        for p in pages:
            r = c.get(p, follow_redirects=True)
            if r.status_code != 200:
                bad.append(f'{p} → {r.status_code}')
        rp.check(g, 'T10', '웹 화면 응답(시민·상황판·QR)', not bad, '모두 200' if not bad else ', '.join(bad), '200')

        # ---------------------------------------------------------- S2 시연 한 바퀴
        say('\n[4/8] S2 시연 한 바퀴(가게 5곳 → 회차 → 시민 5명 → 방문 확인 → 지급)')
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        from demo_seed import spread_pick
        stores = c.get('/api/board/stores', params={'area': 'ddp'}).json()['stores']
        pick = spread_pick(stores, 900, 5, 30)
        tokens = {}
        for s in pick:
            r = c.post(f"/api/admin/stores/{s['id']}/register", headers=A,
                       json={'total': 10, 'used': 7, 'open_from': '00:00', 'open_to': '23:59'})
            r.raise_for_status()
            tokens[s['id']] = r.json()['token']
        rp.check('S2 시연', 'F4', '시연 가게 등록(도보 900m, 10·7)', len(tokens) == 5,
                 f"{len(tokens)}곳: " + ', '.join(f"{s['name']} {s['dist']:.0f}m" for s in pick), '5곳')
        dev_id, dev_tok = 'esp32-verify', 'verify-device-token-0001'
        r = c.post('/api/admin/devices', headers=A, json={'device_id': dev_id, 'store_id': pick[0]['id'], 'token': dev_tok})
        rp.check('S2 시연', 'F9', '단말 연결(토큰 고정)', r.status_code == 200, f'{r.status_code}', '200')

        t = time.perf_counter()
        r = c.post('/api/admin/waves', headers=A, json={'area': 'ddp', 'origin': 'ddp', 'people': 5000})
        wt = time.perf_counter() - t
        if r.status_code != 200:
            rp.add('S2 시연', 'F5', '회차 열기', 'fail', f'{r.status_code} {r.text[:120]}', '200')
            return
        w = r.json()
        planned = sum(x['planned'] for x in w['alloc'])
        nstores = len({x['store_id'] for x in w['alloc'] if x['planned'] > 0})
        rp.check('S2 시연', 'F5', '회차 배분(퇴장 5,000명)', w['reward_on'] and planned >= 5 and nstores >= 5,
                 f"보상 {'켬' if w['reward_on'] else '끔'}, 배정 {planned}팀 / {nstores}곳, 계산 {wt:.2f}초",
                 '보상 켬, 5곳 이상 배정')
        rp.check('S2 시연', 'T6', '회차 계산 시간', wt < 3, f'{wt:.2f}초', '3초 미만')

        firsts, codes, errs = [], [], []
        citizens = []
        for i in range(5):
            cc = httpx.Client(base_url=srv.base, timeout=30, headers={'CF-Connecting-IP': f'10.9.0.{i + 1}'})
            cc.post('/api/session').raise_for_status()
            o = cc.get('/api/offers', params={'origin': 'ddp'}).json()
            citizens.append((cc, o))
            if o.get('status') == 'offered' and o.get('stores'):
                firsts.append(o['stores'][0]['store_id'])
            else:
                errs.append(f'시민{i + 1}: {o.get("status")}')
        rp.check('S2 시연', 'F6', '동시 QR 5명의 1순위가 모두 다름', len(set(firsts)) == 5 and not errs,
                 f'서로 다른 1순위 {len(set(firsts))}곳' + (f' / {errs}' if errs else ''), '5곳')
        paid = 0
        for cc, o in citizens:
            if o.get('status') != 'offered':
                continue
            r = cc.post(f"/api/offers/{o['offer_id']}/choose", json={'store_id': o['stores'][0]['store_id']})
            if r.status_code != 200 or not r.json().get('code'):
                errs.append(f'선택 {r.status_code}')
                continue
            ch = r.json()
            codes.append(ch['code'])
            v = c.post('/api/store/visits', headers={'X-Store-Token': tokens.get(ch['chosen_store'], '')},
                       json={'code': ch['code'], 'result': 'seated'})
            if v.status_code == 200:
                me = cc.get('/api/me').json()
                if (me.get('wallet') or {}).get('balance', 0) > 0:
                    paid += 1
            else:
                errs.append(f'방문 확인 {v.status_code} {v.text[:60]}')
            cc.close()
        rp.check('S2 시연', 'F7', '6자리 코드 발급', len(codes) == 5 and all(len(x) == 6 for x in codes),
                 f'{len(codes)}개', '5개')
        rp.check('S2 시연', 'F8', '사장님 방문 확인 → 모의화폐 지급', paid == 5,
                 f'{paid}명 지급' + (f' / {errs[:3]}' if errs else ''), '5명')
        rep = c.get('/api/admin/report', headers=A, params={'wave_id': w['id']})
        rp.check('S2 시연', 'F10', '회차 성과 보고', rep.status_code == 200, f'{rep.status_code}', '200')

        # ---------------------------------------------------------- 단말
        say('\n[5/8] ESP32 단말 통신 규칙(소프트웨어 시뮬레이션)')
        D = {'X-Device-Token': dev_tok}
        g9 = 'T9 단말(모의)'

        def press(delta, seq, hdr=D):
            t0 = time.perf_counter()
            r = c.post('/api/device/tables', headers=hdr, json={'device_id': dev_id, 'delta': delta, 'seq': seq})
            return r, time.perf_counter() - t0

        u0 = c.get('/api/device/state', headers=D, params={'device_id': dev_id}).json()['used']
        r1, l1 = press(-1, 1001)
        r2, l2 = press(-1, 1001)           # 응답을 못 받은 단말이 같은 seq로 다시 보냄
        u1 = c.get('/api/device/state', headers=D, params={'device_id': dev_id}).json()['used']
        rp.check(g9, 'T9', '− 누름 반영', r1.status_code == 200 and not r1.json().get('duplicate'),
                 f'{u0} → {u1}', '1 줄어듦')
        rp.check(g9, 'T9', '같은 seq 재전송 = 중복 반영 0', r2.status_code == 200 and r2.json().get('duplicate') and u1 == u0 - 1,
                 f"duplicate={r2.json().get('duplicate') if r2.status_code == 200 else r2.status_code}, 사용 중 {u1}",
                 '한 번만 반영')
        lats, derr = [l1, l2], []
        for s in range(1002, 1022):          # 와이파이가 돌아온 뒤 밀린 누름 20개를 순서대로 다시 보냄
            r, lat = press(1 if s % 2 else -1, s)
            lats.append(lat)
            if r.status_code != 200:
                derr.append(f'seq {s} {r.status_code}')
        u2 = c.get('/api/device/state', headers=D, params={'device_id': dev_id}).json()['used']
        rp.check(g9, 'T9', '밀린 누름 20개 재전송(+10, −10)', not derr and u2 == u1,
                 f'오류 {len(derr)}, 사용 중 {u1} → {u2}', '오류 0, 합계 그대로')
        rp.check(g9, 'T9', '서버 반영 시간(최대)', max(lats) < 1, f'{max(lats) * 1000:.0f}ms', '1초 이내')
        r, _ = press(1, 1)                # 펌웨어를 다시 올려 seq가 1부터 다시 시작
        rp.check(g9, 'T9', '펌웨어 재설치 뒤 seq 1부터 받아줌', r.status_code == 200 and not r.json().get('duplicate'),
                 f'{r.status_code}', '200, 반영')
        r, _ = press(1, 2, {'X-Device-Token': 'wrong-token-xxxxxxxx'})
        rp.check(g9, 'T9', '틀린 토큰 거절', r.status_code == 401, f'{r.status_code}', '401(LED 빠르게 깜빡)')

        # ---------------------------------------------------------- 부하
        say('\n[6/8] 동시 접속 100명 부하 시험(T6)')
        log = os.path.join(work, 'loadtest.log')
        with open(log, 'w') as f:
            lr = subprocess.run([VPY, os.path.join(ROOT, 'tools', 'loadtest.py'), srv.base, '--users', '100',
                                 '--admin', admin, '--people', '3000', '--device', dev_id, '--device-token', dev_tok],
                                cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, timeout=600)
        out = open(log).read()
        js = next((json.loads(ln) for ln in out.splitlines() if ln.startswith('{')), {})
        rp.check('T6 부하', 'T6', '추천 응답 p95(100명 동시)', lr.returncode == 0,
                 f"p95 {js.get('p95_s')}초, 최대 {js.get('max_s')}초, 오류 {js.get('errors')}, 단말 최대 {js.get('device_max_s')}초",
                 'p95 1초 이내, 오류 0')
        if lr.returncode != 0:
            rp.detail('부하 시험 기록', '```\n' + out[-3000:] + '\n```')

        # ---------------------------------------------------------- 재시작
        say('\n[7/8] 갑작스런 종료 뒤 재시작 3번(원장 보존)')
        dbp = os.path.join(work, 'verify.db')

        def ledger():
            con = sqlite3.connect(dbp, timeout=10)
            try:
                return con.execute('SELECT COUNT(*), COALESCE(SUM(amount),0) FROM ledger').fetchone()
            finally:
                con.close()

        c.close()
        times, lost = [], []
        for k in range(3):
            before = ledger()
            srv.kill(hard=True)              # 전원 뽑기에 가까운 강제 종료(SIGKILL)
            t = srv.start()
            if t is None:
                times.append(None)
                break
            times.append(t)
            after = ledger()
            if after != before:
                lost.append(f'{before} → {after}')
        ok = len(times) == 3 and None not in times
        rp.check('T13 재시작', 'T13', '강제 종료 → 재기동 3번',
                 ok and max(times) < 90, ', '.join(f'{x:.1f}초' if x else '실패' for x in times), '매번 90초 안에 정상')
        rp.check('T13 재시작', 'T13', '원장(모의화폐) 손실', ok and not lost, '0건' if not lost else '; '.join(lost), '0')
        if not ok:
            rp.detail('재시작 실패 기록', '```\n' + srv.tail() + '\n```')
            return

        # ---------------------------------------------------------- 연속 가동
        soak(rp, srv, admin, dev_id, dev_tok, soak_min)
    except Exception:  # noqa: BLE001
        rp.add(g, '-', '검증 진행', 'fail', '예기치 못한 오류(아래 상세)')
        rp.detail('예기치 못한 오류', '```\n' + traceback.format_exc()[-3000:] + '\n```\n서버 기록:\n```\n' + srv.tail() + '\n```')
    finally:
        srv.kill(hard=False)


def soak(rp: Report, srv: Server, admin: str, dev_id: str, dev_tok: str, minutes: float) -> None:
    import httpx
    say(f'\n[8/8] 연속 가동 {minutes:g}분(30초마다 회차 + 시민 20명 + 단말 누름)')
    g = 'T12 연속 가동'
    c = httpx.Client(base_url=srv.base, timeout=30, headers={'X-Admin-Token': admin})
    end = time.time() + minutes * 60
    samples, errors, temps, ths = [], [], [], set()
    seq, n, i = 5000, 0, 0
    while time.time() < end:
        n += 1
        try:
            r = c.post('/api/admin/waves', json={'area': 'ddp', 'origin': 'ddp', 'people': 3000 + (n % 5) * 500})
            if r.status_code != 200:
                errors.append(f'회차 {r.status_code}')
            for _ in range(20):
                i += 1
                with httpx.Client(base_url=srv.base, timeout=30,
                                  headers={'CF-Connecting-IP': f'10.8.{i // 250 % 250}.{i % 250 + 1}'}) as cc:
                    cc.post('/api/session')
                    o = cc.get('/api/offers', params={'origin': 'ddp'})
                    if o.status_code != 200:
                        errors.append(f'추천 {o.status_code}')
                    elif o.json().get('status') == 'offered':
                        cc.post(f"/api/offers/{o.json()['offer_id']}/choose",
                                json={'store_id': o.json()['stores'][0]['store_id']})
            for d in (1, -1):
                seq += 1
                r = c.post('/api/device/tables', headers={'X-Device-Token': dev_tok},
                           json={'device_id': dev_id, 'delta': d, 'seq': seq})
                if r.status_code != 200:
                    errors.append(f'단말 {r.status_code}')
            if c.get('/api/health').status_code != 200:
                errors.append('health')
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e)[:80])
        if srv.proc.poll() is not None:
            errors.append('서버가 죽음')
            break
        samples.append(rss_mb(srv.proc.pid) or 0)
        tt = cpu_temp()
        if tt is not None:
            temps.append(tt)
        th = throttled()
        if th is not None:
            ths.add(th)
        left = end - time.time()
        say(f'  … {n}번째, 메모리 {samples[-1]:.0f}MB' + (f', {temps[-1]:.0f}°C' if temps else '') +
            f', 남은 {max(0, left) / 60:.1f}분')
        time.sleep(max(0, min(30, left)))
    c.close()
    rp.check(g, 'T12', '오류·서버 중단', not errors, f'{n}바퀴, 오류 {len(errors)}' + (f' {errors[:3]}' if errors else ''), '0')
    if len(samples) >= 6:
        k = len(samples) // 3
        mid, last = sum(samples[k:2 * k]) / k, sum(samples[-k:]) / k
        grow = last - mid
        rp.check(g, 'T12', '서버 메모리가 계속 늘지 않음', grow < 30,
                 f'처음 {samples[0]:.0f}MB → 중간 {mid:.0f}MB → 끝 {last:.0f}MB', '중간→끝 증가 30MB 미만')
    else:
        rp.add(g, 'T12', '서버 메모리 추이', 'warn', f'표본 {len(samples)}개(짧음)', '3분 이상 돌려야 판단')
    if temps:
        rp.check(g, 'T12', 'CPU 최고 온도', max(temps) < 80, f'{max(temps):.1f}°C', '80°C 미만')
    if ths:
        rp.check(g, 'T12', '스로틀링·저전압', ths == {'0x0'}, ', '.join(sorted(ths)), '0x0')
    if minutes < 240:
        rp.add(g, 'T12', 'PRD 기준 4시간', 'warn', f'{minutes:g}분만 돌림(축소판)', '전체: python3 main.py --check --soak 240')


def collector_once(rp: Report, work: str) -> None:
    envf = load_env_file()
    key = envf.get('SEOUL_API_KEY') or os.environ.get('SEOUL_API_KEY', '')
    if not key:
        rp.add('수집기', '-', '실시간 인구 1회 수집', 'skip', 'API 키 없음', '')
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith('AFTERLIGHT_')}
    env.update({'SEOUL_API_KEY': key, 'AFTERLIGHT_DB_PATH': os.path.join(work, 'collect.db')})
    try:
        r = subprocess.run([VPY, '-m', 'afterlight.collector', 'once'], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=120)
        con = sqlite3.connect(os.path.join(work, 'collect.db'))
        n = con.execute('SELECT COUNT(*) FROM population').fetchone()[0]
        con.close()
        rp.check('수집기', '-', '서울 실시간 인구 1회 수집', r.returncode == 0 and n > 0, f'{n}건',
                 '1건 이상(인터넷·API 키 확인)')
        if r.returncode != 0 or n == 0:
            rp.detail('수집기 기록', '```\n' + (r.stdout + r.stderr)[-2000:] + '\n```')
    except Exception as e:  # noqa: BLE001
        rp.add('수집기', '-', '서울 실시간 인구 1회 수집', 'fail', repr(e)[:120], '')


MANUAL = """## 사람이 직접 해야 하는 검증

아래는 손으로 하거나 실제 기기·폰이 있어야 해서 자동으로 할 수 없다. 해 보고 결과를 여기에 적는다.

| PRD | 할 일 | 통과 기준 | 결과 |
| --- | --- | --- | --- |
| T9 | 실제 ESP32: `firmware/esp32_terminal/config.h`에 와이파이·`DEVICE_ID`·`DEVICE_TOKEN`·`HUB_IP`(이 파이 IP)를 넣고 올린다. 콘솔 '단말 연결'에서 같은 id·토큰으로 묶는다. +/− 누르기, 공유기 끄고 누른 뒤 다시 켜기, 단말 전원 껐다 켜기 | 상황판 반영 1초 이내, 끊긴 동안 누른 것 빠짐없이 반영, 중복 0, LED 1번(성공)/3번(실패) | |
| T13 | 파이 전원을 뽑았다 꽂기 10번(`--install` 뒤) | 매번 90초 안에 /api/health 정상, 원장 손실 0 | |
| T12 | 출발 전 4시간 이상 켜 두기: `python3 main.py --check --soak 240` | 재시작 0, 스로틀링 0x0, 메모리 계속 늘지 않음 | |
| T8 | 예비 본체(또는 노트북)로 바꿔 끼우고 같은 QR로 S2 | 3분 안에 복구 | |
| T10 | 아이폰 Safari·안드로이드 Chrome으로 QR → 가게 선택 → 코드 → 보상 | 깨짐·멈춤 0 | |
| T11 | 발표 + 시연 처음부터 끝까지 | 3번 연속 성공 | |
"""


def write_result(rp: Report, work: str, args) -> None:
    git = sh(['git', '-C', ROOT, 'rev-parse', '--short', 'HEAD'])
    dirty = sh(['git', '-C', ROOT, 'status', '--porcelain'])
    nf, nw, np_ = rp.count('fail'), rp.count('warn'), rp.count('pass')
    verdict = '❌ 실패 항목이 있다' if nf else ('⚠️ 통과(확인할 경고 있음)' if nw else '✅ 모두 통과')
    took = (datetime.now() - rp.started).total_seconds() / 60
    L = [f'# AFTERLIGHT 허브 검증 결과', '',
         f'- 판정: **{verdict}** — 통과 {np_}, 실패 {nf}, 경고 {nw}',
         f'- 시각: {rp.started:%Y-%m-%d %H:%M} ~ {datetime.now():%H:%M} ({took:.0f}분)',
         f'- 기기: {pi_model()}, 파이썬 {platform.python_version()}',
         f"- 코드: {git or '(git 없음)'}{' + 커밋 안 한 변경' if dirty else ''}",
         f'- 명령: `python3 main.py {" ".join(sys.argv[1:])}`'.rstrip(),
         f'- 기록 폴더: `{os.path.relpath(work, ROOT)}/`',
         '', '검증은 임시 DB와 다른 포트에서 했다. 실제 DB(data/afterlight.db)와 실행 중인 서비스는 건드리지 않았다.', '']
    if nf:
        L += ['## 실패', '']
        L += [f'- ❌ **{r[2]}** ({r[1]}): {r[4]} — 기준: {r[5]}' for r in rp.rows if r[3] == 'fail']
        L.append('')
    if nw:
        L += ['## 경고(시연은 되지만 확인할 것)', '']
        L += [f'- ⚠️ **{r[2]}**: {r[4]} — {r[5]}' for r in rp.rows if r[3] == 'warn']
        L.append('')
    L += ['## 자동 검증 전체', '', '| 구분 | PRD | 항목 | 결과 | 값 | 기준 |', '| --- | --- | --- | --- | --- | --- |']
    icon = {'pass': '✅', 'fail': '❌', 'warn': '⚠️', 'skip': '➖'}
    for g, prd, name, st, val, crit in rp.rows:
        cell = lambda s: str(s).replace('|', '/').replace('\n', ' ')
        L.append(f'| {g} | {prd} | {cell(name)} | {icon[st]} | {cell(val)} | {cell(crit)} |')
    L += ['', MANUAL]
    for title, body in rp.details:
        L += [f'## {title}', '', body, '']
    with open(RESULT, 'w') as f:
        f.write('\n'.join(L))
    say(f'\n결과: {verdict} (통과 {np_}, 실패 {nf}, 경고 {nw})')
    say(f'→ {RESULT}')


def verify(args) -> bool:
    work = os.path.join(ROOT, 'verify_logs', datetime.now().strftime('%Y%m%d-%H%M%S'))
    os.makedirs(os.path.join(work, 'rec'), exist_ok=True)
    rp = Report()
    say(f'=== AFTERLIGHT 전체 검증 시작 (기록: {os.path.relpath(work, ROOT)}) ===')
    soak_min = 2 if args.quick and args.soak is None else (args.soak if args.soak is not None else 10)
    steps = [lambda: check_environment(rp), lambda: run_pytest(rp, work),
             lambda: verify_server(rp, work, soak_min), lambda: collector_once(rp, work)]
    if args.skip_tests:
        steps[1] = lambda: rp.add('자동 테스트', 'T1~T5,T7', 'pytest 전체', 'skip', '--skip-tests', '')
    try:
        for s in steps:
            try:
                s()
            except Exception:  # noqa: BLE001
                rp.add('검증', '-', '검증 단계', 'fail', '예기치 못한 오류')
                rp.detail('예기치 못한 오류', '```\n' + traceback.format_exc()[-3000:] + '\n```')
    except KeyboardInterrupt:
        rp.add('검증', '-', '중단', 'fail', 'Ctrl+C로 중간에 멈춤')
    finally:
        write_result(rp, work, args)
        for fn in ('verify.db', 'verify.db-wal', 'verify.db-shm', 'collect.db', 'collect.db-wal', 'collect.db-shm'):
            try:
                os.remove(os.path.join(work, fn))
            except OSError:
                pass
    return rp.count('fail') == 0


# ====================================================================== 3. 실행
def run_hub(args) -> int:
    import httpx
    envf = load_env_file()
    env = dict(os.environ)
    env.update({k: v for k, v in envf.items() if v})
    env['PYTHONUNBUFFERED'] = '1'
    port = 8000
    logs = os.path.join(ROOT, 'verify_logs')
    os.makedirs(logs, exist_ok=True)

    if platform.system() == 'Linux' and sh(['systemctl', 'is-active', 'afterlight-server']) == 'active':
        say('\n허브가 이미 자동 시작 서비스(systemd)로 돌고 있습니다. 새로 띄우지 않습니다.')
        show_urls(port)
        return 0
    if port_busy(port):
        say(f'\n{port}번 포트를 이미 다른 프로그램이 쓰고 있습니다. 끄고 다시 실행하세요.')
        show_urls(port)
        return 1

    procs: dict[str, subprocess.Popen] = {}
    specs = {'서버': [VPY, '-m', 'uvicorn', 'afterlight.api:app', '--host', '0.0.0.0', '--port', str(port),
                     '--proxy-headers', '--forwarded-allow-ips', '127.0.0.1', '--timeout-graceful-shutdown', '5']}
    if env.get('SEOUL_API_KEY'):
        specs['수집기'] = [VPY, '-m', 'afterlight.collector']
    cf = shutil.which('cloudflared')
    if cf and sh(['systemctl', 'is-active', 'cloudflared']) != 'active' and not port_busy(20241):
        if os.path.exists('/etc/cloudflared/config.yml'):
            specs['터널'] = [cf, '--no-autoupdate', '--metrics', '127.0.0.1:20241', '--config',
                           '/etc/cloudflared/config.yml', 'tunnel', 'run']
        else:
            specs['터널'] = [cf, '--no-autoupdate', '--metrics', '127.0.0.1:20241', 'tunnel', '--url', f'http://localhost:{port}']

    def start(name):
        f = open(os.path.join(logs, f'run-{name}.log'), 'ab')
        procs[name] = subprocess.Popen(specs[name], cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT)

    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    say('\n=== AFTERLIGHT 허브 실행 ===')
    for n in specs:
        start(n)
        say(f'  ▶ {n} 시작')
    if 'SEOUL_API_KEY' not in env or not env['SEOUL_API_KEY']:
        say(f'  (수집기 꺼짐: {ENV_FILE}에 SEOUL_API_KEY가 없음)')
    for _ in range(300):
        try:
            if httpx.get(f'http://127.0.0.1:{port}/api/health', timeout=2).json().get('ok'):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.3)
    if not args.no_kiosk and (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY')) and \
            (shutil.which('chromium') or shutil.which('chromium-browser')):
        specs['키오스크'] = ['sh', os.path.join(ROOT, 'deploy', 'kiosk.sh')]
        start('키오스크')
        say('  ▶ 상황판 키오스크 시작')
    if '터널' in specs:                      # 임시 터널 주소가 나올 때까지 최대 20초
        for _ in range(40):
            try:
                if httpx.get('http://127.0.0.1:20241/quicktunnel', timeout=1).json().get('hostname'):
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)
    show_urls(port)
    say('\n끄려면 Ctrl+C. 서버가 죽으면 저절로 다시 띄웁니다.')
    try:
        while not stopping:
            for n, p in list(procs.items()):
                if p.poll() is not None and n != '키오스크':
                    say(f'  ! {n}이(가) 멈춰서 다시 띄웁니다(코드 {p.returncode}, 기록 verify_logs/run-{n}.log)')
                    time.sleep(2)
                    start(n)
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    say('\n끄는 중…')
    for p in procs.values():
        if p.poll() is None:
            p.terminate()
    for p in procs.values():
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
    return 0


def show_urls(port: int) -> None:
    import httpx
    tok = ''
    try:
        tok = json.load(open(os.path.join(ROOT, 'data', 'secrets.json'))).get('admin_token', '')
    except Exception:  # noqa: BLE001
        pass
    tok = load_env_file().get('AFTERLIGHT_ADMIN_TOKEN') or tok
    pub = load_env_file().get('AFTERLIGHT_PUBLIC_URL', '')
    if not pub:
        try:
            pub = httpx.get('http://127.0.0.1:20241/quicktunnel', timeout=2).json().get('hostname', '')
            pub = f'https://{pub}' if pub else ''
        except Exception:  # noqa: BLE001
            pass
    ip = sh(['hostname', '-I']).split()[0] if sh(['hostname', '-I']) else '127.0.0.1'
    local = f'http://{ip}:{port}'
    say('')
    say(f'  상황판(운영자 콘솔): {local}/board?area=ddp&k={tok}')
    say(f'  시민 화면(같은 망):  {local}/c?o=ddp')
    say(f'  공개 주소(QR):       {pub + "/c?o=ddp" if pub else "없음(cloudflared 터널이 켜지면 생김)"}')
    say(f'  ESP32 config.h:      HUB_IP "{ip}", HUB_PORT {port}')
    say(f'  ESP8266 가게 단말:   설정 화면 "허브 같은 망 주소" = {local} (펌웨어 기본값 http://172.30.1.61:{port})')
    say(f'  추천 지역 지도:      {local}/map?area=ddp')
    tun = ''
    try:
        h = httpx.get('http://127.0.0.1:20241/quicktunnel', timeout=2).json().get('hostname', '')
        tun = f'https://{h}' if h else ''
    except Exception:  # noqa: BLE001
        pass
    setup = load_env_file().get('AFTERLIGHT_SETUP_URL') or (pub if pub.startswith('https://') else tun)
    say(f'  단말 설정 QR:        {setup + "/S/<코드> (https라 휴대폰 GPS 사용)" if setup else "http 고정 IP(터널 꺼짐 → 휴대폰 GPS 대신 지도 핀)"}')
    if pub.startswith('http://') and f'//{ip}:' not in pub:
        say(f'  ! 공개 주소({pub})의 IP가 이 기기 IP({ip})와 다릅니다. 고정 IP 설정을 확인하세요'
            f'(sudo bash deploy/set-demo-env.sh {ip} 로 맞출 수 있음)')
    say(f'  관리 토큰:           {tok or "(data/secrets.json 확인)"}')


def install() -> int:
    if platform.system() != 'Linux':
        say('--install은 라즈베리파이(리눅스)에서만 됩니다.')
        return 1
    say('sudo로 deploy/install.sh를 실행합니다(서버·수집기·터널·키오스크 자동 시작).')
    return subprocess.run(['sudo', 'bash', os.path.join(ROOT, 'deploy', 'install.sh')]).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description='AFTERLIGHT: 준비 → 전체 검증 → result.md → 허브 실행')
    ap.add_argument('--check', action='store_true', help='검증만 하고 끝낸다')
    ap.add_argument('--run', action='store_true', help='검증 없이 허브만 실행')
    ap.add_argument('--soak', type=float, default=None, help='연속 가동 시험 시간(분). 기본 10, PRD T12 전체는 240')
    ap.add_argument('--quick', action='store_true', help='빠른 확인(연속 가동 2분)')
    ap.add_argument('--skip-tests', action='store_true', help='pytest를 건너뛴다')
    ap.add_argument('--no-kiosk', action='store_true', help='상황판 전체 화면을 띄우지 않는다')
    ap.add_argument('--install', action='store_true', help='전원만 꽂으면 켜지게 systemd에 설치')
    args = ap.parse_args()
    bootstrap(args)
    os.chdir(ROOT)
    if args.install:
        return install()
    ok = True
    if not args.run:
        ok = verify(args)
    if args.check:
        return 0 if ok else 1
    if not ok:
        say('\n⚠️ 실패한 검증이 있습니다(result.md). 그래도 허브는 실행합니다.')
    return run_hub(args)


if __name__ == '__main__':
    sys.exit(main())
