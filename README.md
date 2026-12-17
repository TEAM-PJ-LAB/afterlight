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
python tools/demo_seed.py http://localhost:8000 <관리 토큰> --device esp32-01     # 기본: 도보 900m 가게 5곳, 전체 10·사용 중 7
python tools/check_data.py --area ddp --people 5000                               # S2 점검: 네 방식 모두 ✓이면 준비 끝
```

콘솔에서 출발 지점 **DDP(출구 하나)**, 퇴장 인원 **5,000명**으로 "회차 종료"를 누른다. 가게 5곳에 배정 10팀이 생기고, 동시에 QR을 찍은 5명의 1순위가 모두 갈린다.
보상 1원당 증분 매출은 4.6~5.0원(가장 비관적인 가정에서도 2.47원). 실제 도보 거리로 다시 맞춘 조건이다(PRD의 650m·10·8·3,000명은 직선 × 1.3 기준이라 1.2원 안팎이 나온다, docs/ENGINE.md 12장).
'모든 출구'로 열지 않는다(시연 가게 5곳으로는 출구별로 나누면 배정이 이탈을 늘린다).

## 저사양(라즈베리파이 4 상당) 실험

```bash
tools/lowspec/run_t6.sh          # Debian 12 + 파이썬 3.11, CPU 1코어의 1/8, 메모리 1GB, SD 확정 쓰기 15ms에서 100명 동시 접속(T6)
tools/lowspec/run_t6.sh worst    # 1/12 코어, 40ms
```

12/18 실측(맥북 M5 + docker): 파이 4 상당 T6 p95 0.33~0.55초, 최악 0.37~0.68초, 오류 0. S2 회차 0.10초, 무거운 선택 기능을 모두 겹친 회차 0.95초.
CPU 1/8은 파이썬 반복 계산이 맥보다 13배 느린 정도로 맞췄다(파이 4는 대략 10~12배). 실제 파이에서 한 번 더 잴 것.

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
