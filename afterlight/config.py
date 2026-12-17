"""설정. 값은 환경변수 AFTERLIGHT_<이름>으로 덮어쓴다 (예: AFTERLIGHT_ALPHA=0.25).

가정값(assumption)은 PRD '파라미터' 표와 같다. 근거가 없는 값은 주석에 '가정'이라 적었다.
"""
from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field, fields

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class Settings:
    data_dir: str = os.path.join(ROOT, 'data')
    db_path: str = os.path.join(ROOT, 'data', 'afterlight.db')
    rec_dir: str = os.path.join(ROOT, 'data', 'rec')
    backup_dir: str = ''                 # 회차마다 DB를 복사할 곳(USB 메모리). 비우면 안 한다
    public_url: str = ''                 # QR에 넣을 고정 공개 주소(터널). 비우면 임시 터널 주소, 그것도 없으면 요청 주소
    tunnel_metrics: str = 'http://127.0.0.1:20241'  # cloudflared 지표 서버(임시 터널 주소 확인용)
    admin_token: str = ''                # 비우면 data/secrets.json에 만들어 둔다
    params_path: str = ''                # 콘솔에서 바꾼 파라미터. 비우면 data/params.json
    min_clock: str = '2026-12-17 00:00'  # 서버 시계가 이보다 이르면(KST) 회차를 열지 않는다

    # 엔진 (sim2.py와 같은 값)
    lam: float = 250.0
    k: float = 5.0
    d0: float = 300.0
    cap: float = 5000.0
    max_fill: float = 0.7
    thr: float = 0.01
    walk: float = 1.3

    # 가게 추정 (sim2.py와 같은 값)
    seat_per_m2: float = 0.4
    seat_min: int = 6
    seat_max: int = 120
    occ: float = 0.6                     # 입력 없는 가게의 기존 손님 점유율
    seats_per_table: int = 4             # 가정
    input_ttl_s: int = 900               # 사장님 입력 유효 15분 (가정)

    # 수요
    group: float = 2.0                   # 평균 일행 g (가정, 성수 사장님 답으로 고친다)
    comply: float = 0.5                  # 안내 수락률 (가정)
    alpha: float = 0.3                   # 퇴장 인원 중 근처에서 먹고 갈 비율 (가정, 근거 수치 없음)
    reward_mode: str = 'auto'            # auto(혼잡 연동) 또는 always(분산 모드)
    alloc_mode: str = 'prd'              # 배분: prd(싼 가게부터 상한까지) / effective(보상 1원당 min_return원 이상 되찾는 배정만)
    opt_time_s: float = 0.8              # 효과 기준 탐색의 비상 시간 상한(초). 평소에는 탐색 횟수로 멈춰 기기가 달라도 같은 결과
    min_return: float = 1.1              # 효과 기준의 문턱: 보상 1원 + 수수료 10% = 고객이 실제 내는 1.1원
    loss_model: str = 'prd'              # 이탈 계산: prd(PRD 식, 평균 수요) / stochastic(손님 수 흔들림까지 반영한 기대값)
    virtual_part: float = 0.0            # 가상 참여율. S1 실측 기록 때만 0.2
    ticket: float = 34671 / 2            # 1인 객단가(원), 기획안

    # 운영
    hold_s: int = 120                    # 추천 1순위 임시 잡기
    nohold_ttl_s: int = 600              # 잡기 없는 추천(보상 끈 회차)이 살아 있는 시간
    code_ttl_s: int = 900                # 코드 유효 15분
    booth: float = 0.0                   # 체험 부스 모드(1=켬): 방문 확인된 자리를 회차 배정으로 돌려놓아
                                         # 참가자 수십 명이 한 회차에서 계속 체험. 코드 3분, 배정이 동나도 빈 화면 대신 근처 가게
    booth_code_ttl_s: int = 180
    use_walk_net: bool = True            # data/walk.json(도로망 도보 거리)이 있으면 쓴다. False면 직선 × 1.3
    max_people: int = 200000             # 회차 퇴장 인원 상한(오타 방지. 서울라이트 DDP 최대 실측이 수만 명대)
    far_m: float = 500.0                 # 분산률 기준 거리
    rate_per_10s: int = 600              # IP당 공개 요청 한도. 행사장 와이파이는 참가자 전원이 공인 IP 하나라 넉넉히(84명 동시 QR)
    collector_url: str = 'http://openapi.seoul.go.kr:8088/{key}/json/citydata_ppltn/1/5/{place}'
    seoul_key: str = ''
    collect_every_s: int = 300
    collect_other_every: int = 3         # 행사장이 아닌 장소는 3번에 한 번(15분). 하루 호출 수를 1,000회 아래로

    def __post_init__(self):
        for f in fields(self):
            v = os.environ.get('AFTERLIGHT_' + f.name.upper())
            if v is not None and v.strip() != '':           # 빈 값(/etc/afterlight.env의 'X=')은 기본값을 쓴다
                cur = getattr(self, f.name)
                if isinstance(cur, bool):                # bool('False')는 True라서 따로 읽는다
                    setattr(self, f.name, v.strip().lower() in ('1', 'true', 'yes', 'on', '예'))
                else:
                    setattr(self, f.name, type(cur)(v))
        if not self.seoul_key:
            self.seoul_key = os.environ.get('SEOUL_API_KEY', '')
        if not self.params_path:
            self.params_path = os.path.join(self.data_dir, 'params.json')
        if not self.admin_token:
            self.admin_token = self._secret('admin_token')

    def _secret(self, name: str) -> str:
        path = os.path.join(self.data_dir, 'secrets.json')
        os.makedirs(self.data_dir, exist_ok=True)
        s = json.load(open(path)) if os.path.exists(path) else {}
        if name not in s:
            s[name] = secrets.token_urlsafe(18)
            with open(path, 'w') as f:
                json.dump(s, f)
            os.chmod(path, 0o600)
        return s[name]
