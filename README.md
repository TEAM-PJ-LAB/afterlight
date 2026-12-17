# AFTERLIGHT 본선 시제품

행사 퇴장 인파를 골목 가게의 빈 테이블만큼 나눠 보내고, 효과를 '보상 1원당 증분 매출'로 재는 실시간 배분 허브.
2026 서울 야간경제 활성화 해커톤(Dopamine Seoul 24) 본선용, Team PJ.

기준 문서는 [docs/PRD.md](docs/PRD.md)(12/17 동결본)다. 코드와 문서가 다르면 코드를 고친다.

## 구성

| 경로 | 내용 |
| --- | --- |
| `afterlight/` | 허브 프로그램: 배분 엔진, API·원장·SSE, 수집기, 웹 화면 3개(시민·사장님·상황판) |
| `firmware/esp32_terminal/` | ESP32 가게 단말(+/− 버튼, LED) |
| `deploy/` | 라즈베리파이 설치 스크립트, systemd 서비스, 키오스크, 터널 설정 |
| `tools/` | 가게 목록 만들기, 시연 가게 등록, 부하 테스트(T6), sim2 대조(T1) |
| `tests/` | 자동 테스트 T1~T5, T7 |
| `data/` | 가게 목록(stores.json, areas.json), 인허가 원본(raw/), 수집 원본(rec/) |

## 노트북에서 바로 돌리기

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q                     # 자동 테스트
uvicorn afterlight.api:app --host 0.0.0.0 --port 8000
```

- 관리 토큰: 처음 실행 때 `data/secrets.json`에 생긴다.
- 시민 화면 `http://<허브>:8000/c?o=ddp`, 상황판 `http://<허브>:8000/board?area=ddp`, 운영자 콘솔은 상황판 주소에 `&k=<관리 토큰>`.
- 가게 목록을 다시 만들려면 `data/raw/일반음식점_<구>.csv`(서울 열린데이터광장 OA-16094)를 넣고 `python tools/prep_stores.py`.

## 데이터를 받으면

형식이 예상과 달라도 읽힌다(인코딩, 열 이름, 좌표계, 시각 표기, 장소 이름 띄어쓰기, json·jsonl·xml·csv·gz·zip). 읽지 못하면 이유를 출력하고 기존 데이터는 건드리지 않는다.

```bash
# 1. 성동구 인허가: data/raw/에 넣는다(이름에 '성동구'가 있거나, 서울 전체 파일이면 주소로 거른다)
python tools/prep_stores.py                    # [seongsu] 반경 안 가게 N곳이 나오면 성공
#    좌표계 판별이 틀리면: --crs 성동구=EPSG:5181. 행사장 좌표를 알면 config/areas.json seongsu.center에 [경도, 위도]

# 2. 실시간 인구 녹화분(정우진 수집기): 먼저 시험으로 읽어 보고 넣는다
python -m afterlight.collector import 받은폴더 --dry
python -m afterlight.collector import 받은폴더
#    '설정에 없는 장소'가 나오면 config/areas.json "_place_alias"에 {"받은 이름": "설정 이름"} 추가 후 다시 import

# 3. 점검: 가게 수, 장소별 인구 기간·빈 구간, 퇴장 인원 제안, DB 복사본에서 시험 회차까지
python tools/check_data.py                     # ✗가 없으면 준비됨
python tools/check_data.py --area seongsu --people 3000

# 4. 퇴장 인원 제안이 녹화분에서 얼마나 맞았는지(서울시 예측 오차, 제안 인원 오차 ±N명)
python tools/backtest.py --hours 21-24
```

`check_data.py`의 시험 회차에서 "보상은 켜지는데 추천할 가게가 없다"가 나오면, 시민 화면에 가게가 안 뜬다. 가게가 적은 지역에서는 안내를 따르지 않는 손님 몫(예약)이 빈 테이블을 다 차지하기 때문이다. 퇴장 인원을 바꾸거나 시연 가게를 더 등록해 ✓가 될 때까지 맞춘다.

## 라즈베리파이 허브

1. Raspberry Pi OS 64-bit(데스크톱)를 굽고, 이 폴더를 `~/afterlight`로 복사한다.
2. `cd ~/afterlight && sudo deploy/install.sh`
3. `/etc/afterlight.env`에 `SEOUL_API_KEY`를 넣고 `sudo systemctl restart afterlight-collector`.
4. 고정 주소를 쓰려면 `deploy/cloudflared-config.example.yml`대로 이름 있는 터널을 만들어 `/etc/cloudflared/config.yml`에 두고 `AFTERLIGHT_PUBLIC_URL`을 적는다. 없으면 임시 터널 주소가 자동으로 쓰인다(`deploy/tunnel-url.sh`로 확인).

전원을 꽂으면 서버·수집기·터널이 뜨고, 모니터에 상황판이 전체 화면으로 열린다.

## S2 시연 준비

```bash
python tools/demo_seed.py http://localhost:8000 <관리 토큰> --n 5 --dist 650 --total 10 --used 8 --device esp32-01
```

시연 가게 5곳(빈 테이블 2개씩)이 등록되고 사장님 링크와 단말 토큰이 나온다. 콘솔에서 퇴장 인원 3,000명으로 "회차 종료"를 누르면 가게마다 배정이 1개씩 생겨, 동시에 QR을 찍은 5명의 1순위가 모두 갈린다.

### 계산 근거 데이터(노트북에서, 선택)

```bash
pip install osmnx                       # 노트북에만
python tools/walk_dist.py               # 출구→가게 실제 도보 거리(OpenStreetMap) → data/walk.json
python tools/night_open.py 추정매출.csv  # 업태별 밤(21~24시) 영업 비율(OA-15572) → data/night_open.json
```

둘 다 없으면 PRD 기본(직선 × 1.3, 모든 가게 영업)으로 돈다. DDP 도보 거리는 이미 들어 있다(도로망 ÷ 직선 중앙 1.19~1.32, PRD 1.3과 맞음).
콘솔 출발 지점에서 **모든 출구**를 고르면 퇴장 인원을 출구별로 나눠 최소비용유량으로 한 번에 배분한다(자리가 모자라면 출구별 수요 비율로 먼저 나눔).
상황판 '보상 1원당 증분 매출' 아래의 범위는 손님이 자리 없을 때 2번(기준)·3번·5번 다시 고른다고 볼 때 값이다.

### 현장 투표 부스(참가자 체험)

S2 조건(가게 5곳 × 배정 1개)은 6번째 사람부터 시민 화면이 빈다. 부스에서는 콘솔 파라미터 **체험 부스 = 1**로 켠다.
방문 확인된 자리가 회차 배정으로 돌아와 한 회차에서 몇십 명이든 끝까지 체험하고, 상황판 방문 수·보상비가 계속 오른다.
코드는 3분이면 풀리고, 동시에 몰려 배정이 잠깐 동나면 빈 화면 대신 근처 가게 3곳(보상 0원)을 보여 준다. 심사위원 발표(S2) 때는 0으로 둔다.

## 검증

| ID | 명령 |
| --- | --- |
| T1~T5, T7 | `python -m pytest -q` (T1은 data/raw의 인허가 CSV가 있어야 돈다) |
| T6 | `python tools/loadtest.py http://localhost:8000 --users 100 --admin <관리 토큰> --device esp32-01 --device-token <기기 토큰>` |
| T8~T13 | PRD 검증 계획대로 허브·단말·실제 폰으로 |

## ESP32 단말

`firmware/esp32_terminal/config.example.h`를 `config.h`로 복사해 Wi-Fi, 기기 id, 기기 토큰(콘솔의 "단말 연결"), 공개 주소를 채우고 Arduino IDE(보드: ESP32 Dev Module)로 올린다. 버튼은 18번(+)·19번(−) 핀과 GND 사이, LED는 2번 핀.

## 데이터 출처

서울 열린데이터광장: 실시간 인구데이터(OA-21778), 실시간 도시데이터(OA-21285), 일반음식점 인허가 정보(OA-16094), 행정동 단위 생활인구(OA-14991), 수도권 생활이동(OA-22298), 상권분석서비스 추정매출(OA-15572). 공공누리 1유형(출처표시). 지도: © OpenStreetMap contributors.
