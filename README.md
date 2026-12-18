# AFTERLIGHT 본선 시제품

> **v4**: 허브(라즈베리파이) · ESP8266 가게 단말 · 휴대폰 설정 화면 · 추천 지역 지도를 한 폴더로 합친 판. 설치·연결 순서는 [`V4_연동_안내.md`](V4_연동_안내.md)

행사 퇴장 인파를 골목 가게의 빈 테이블만큼 나눠 보내고, 효과를 '보상 1원당 증분 매출'로 재는 실시간 배분 허브.
2026 서울 야간경제 활성화 해커톤(Dopamine Seoul 24) 본선용, Team PJ.

기준 문서는 [docs/PRD.md](docs/PRD.md)(12/17 동결본)다. 코드와 문서가 다르면 코드를 고친다.

## 구성

| 경로 | 내용 |
| --- | --- |
| `afterlight/` | 허브 프로그램: 배분 엔진, API·원장·SSE, 수집기, 웹 화면 3개(시민·사장님·상황판) |
| `firmware/esp32_terminal/` | ESP32 가게 단말(+/− 버튼, LED) |
| `firmware/esp8266_store_node/` | ESP8266 가게 단말(키패드, OLED QR 연결, CSV 보고) |
| `deploy/` | 라즈베리파이 설치 스크립트, systemd 서비스, 키오스크, 터널 설정 |
| `demo/` | 장비 없이 링크 하나로 돌리는 가상 시연: 허브 코드를 브라우저 안 파이썬으로 그대로 실행, 단말·폰 통신만 소프트웨어로([demo/README.md](demo/README.md)) |
| `tools/` | 받은 데이터 한 번에 넣기(load_data), 가게 목록 만들기, 시연 가게 등록, 부하 테스트(T6), sim2 대조(T1) |
| `tests/` | 자동 테스트 T1~T5, T7 |
| `data/` | 가게 목록(stores.json, areas.json), 인허가 원본(raw/), 수집 원본(rec/) |

## 한 번에 실행 (라즈베리파이)

```bash
python3 main.py              # 준비(.venv·패키지) → 전체 검증 → result.md → 허브 실행(서버·수집기·터널·키오스크)
python3 main.py --check      # 검증만(result.md)
python3 main.py --run        # 검증 없이 실행만
python3 main.py --check --soak 240   # T12 4시간 연속 가동까지
python3 main.py --install    # 전원만 꽂으면 켜지게(systemd)
```

검증은 임시 DB·다른 포트에서 해서 실제 DB와 돌고 있는 서비스는 건드리지 않는다. 기록은 `verify_logs/`.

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

받은 파일을 이름·형식 그대로 `data/inbox/`에 넣고(폴더·zip째로 넣어도 된다) 두 줄이면 된다.

```bash
python tools/load_data.py            # 1. 시험: 무슨 파일인지 가려 읽고 점검까지. 실제 데이터는 그대로
python tools/load_data.py --apply    # 2. 반영: 지금 데이터를 data/backup/<시각>/에 보관한 뒤 바꾼다
python tools/load_data.py --restore  #    되돌리기(마지막 보관본)
```

- 종류는 내용으로 가린다: 음식점 인허가(관리번호 열) → 가게 목록·도보 거리, 실시간 인구 녹화(json·jsonl·xml·AREA_NM 열) → DB에 더함, 상권 추정매출(21~24시 매출 열) → 밤 영업 비율. 인허가 파일이 어느 구 것인지는 주소로 정하고, 같은 구 예전 파일은 보관함으로 옮긴다.
- 임시 폴더에서 다 만들고 `check_data.py`로 점검한 뒤에만 반영한다. 점검에 ✗가 있으면 반영하지 않는다(알고 넘어가려면 `--apply --force`). 등록한 참여 가게가 새 가게 목록에서 빠지면 ✗로 알려 준다.
- 가게 목록이 바뀌었으면 반영 뒤 허브 서버를 다시 켠다(인구 녹화만이면 그대로).
- 좌표계 판별이 틀리면 `--crs 성동구=EPSG:5181`. 성수 행사장 좌표를 알면 `config/areas.json` seongsu.center에 [경도, 위도]. '설정에 없는 장소'가 나오면 `config/areas.json` `"_place_alias"`에 `{"받은 이름": "설정 이름"}`.
- 새 가게의 실제 도보 거리는 노트북에 `pip install osmnx`가 있을 때 계산한다(없으면 직선 × 1.3).

개별 도구(`prep_stores.py`, `python -m afterlight.collector import`, `night_open.py`, `walk_dist.py`, `check_data.py`, `backtest.py --hours 21-24`)도 그대로 쓸 수 있다.

`check_data.py`의 시험 회차에서 "보상은 켜지는데 추천할 가게가 없다"가 나오면, 시민 화면에 가게가 안 뜬다. 가게가 적은 지역에서는 안내를 따르지 않는 손님 몫(예약)이 빈 테이블을 다 차지하기 때문이다. 퇴장 인원을 바꾸거나 시연 가게를 더 등록해 ✓가 될 때까지 맞춘다.

## 라즈베리파이 허브

1. Raspberry Pi OS 64-bit(데스크톱)를 굽고, 이 폴더를 `~/afterlight`로 복사한다. `data/afterlight.db`(녹화 인구·등록 가게)와 `data/secrets.json`(같은 관리 토큰)은 git에 없으니 같이 복사한다. 노트북 서버를 끈 뒤에:
   `rsync -av --exclude .venv --exclude .aura --exclude data/osm --exclude data/backup --exclude data/raw --exclude __pycache__ ./ pi@afterlight.local:~/afterlight/`
2. `cd ~/afterlight && sudo deploy/install.sh`
3. `/etc/afterlight.env`에 `SEOUL_API_KEY`를 넣고 `sudo systemctl restart afterlight-collector`.
4. 고정 주소를 쓰려면 `deploy/cloudflared-config.example.yml`대로 이름 있는 터널을 만들어 `/etc/cloudflared/config.yml`에 두고 `AFTERLIGHT_PUBLIC_URL`을 적는다. 없으면 임시 터널 주소가 자동으로 쓰인다(`deploy/tunnel-url.sh`로 확인).

전원을 꽂으면 서버·수집기·터널이 뜨고, 모니터에 상황판이 전체 화면으로 열린다.

## 가상 시연 (장비 없이)

공개 시연 링크: https://team-pj-lab.github.io/afterlight/ — `python demo/build.py --check`로 다시 만들고 대조한다. 자세한 것은 [demo/README.md](demo/README.md).

## S2 시연 준비

```bash
python tools/demo_seed.py http://localhost:8000 <관리 토큰> --device esp32-01     # 기본: 도보 900m 가게 5곳, 전체 10·사용 중 7
python tools/check_data.py --area ddp --people 5000                               # S2 점검: 네 방식 모두 ✓이면 준비 끝
```

콘솔에서 출발 지점 **DDP(출구 하나)**, 퇴장 인원 **5,000명**으로 "회차 종료"를 누른다. 가게 5곳에 배정 10팀이 생기고, 동시에 QR을 찍은 5명의 1순위가 모두 갈린다.
보상 1원당 증분 매출은 모델 추정 4.6~5.0원(다시 고르는 횟수를 5번으로 두면 2.47원). 이 조건은 실제 도보 거리에서 좋게 나오도록 고른 시연 조건이다(PRD의 650m·10·8·3,000명은 1.2원 안팎, docs/ENGINE.md 12장). **실측값이 아니며 근거 없는 가정(λ·점유율·34,671원·보상 단가)으로 0.2~9원까지 움직인다(ENGINE 13장).** 되찾는 팀은 약 4.3팀(예측 이탈 440팀의 1%)이다.
시연 점검은 출구 DDP 하나로만 했으므로 그대로 출구 하나로 연다.

## 저사양(라즈베리파이 4 상당) 실험

```bash
tools/lowspec/run_t6.sh          # Debian 12 + 파이썬 3.11, CPU 1코어의 1/8, 메모리 1GB, SD 확정 쓰기 15ms에서 100명 동시 접속(T6)
tools/lowspec/run_t6.sh worst    # 1/12 코어, 40ms
```

12/18 실측(맥북 M5 + docker): 파이 4 상당 T6 p95 0.33~0.55초, 최악 0.37~0.68초, 오류 0. 12/19 다시 잼(colima VM): 파이 4 상당 0.51~0.62초, 최악 0.91초(기준 1초에 가까움), 오류 0. 같은 환경에서 마지막 커밋도 최악 0.90~0.94초라 코드가 느려진 것이 아니라 측정 환경 차이다. 실제 파이에서 한 번 더 잴 것. S2 회차 0.10초, 무거운 선택 기능을 모두 겹친 회차 0.95초.
CPU 1/8은 파이썬 반복 계산이 맥보다 13배 느린 정도로 맞췄다(파이 4는 대략 10~12배). 실제 파이에서 한 번 더 잴 것.

## 검증

| ID | 명령 |
| --- | --- |
| T1~T5, T7 | `python -m pytest -q` (T1은 data/raw의 인허가 CSV가 있어야 돈다) |
| T6 | `python tools/loadtest.py http://localhost:8000 --users 100 --admin <관리 토큰> --device esp32-01 --device-token <기기 토큰>` |
| T8~T13 | PRD 검증 계획대로 허브·단말·실제 폰으로 |

## ESP32 단말

`firmware/esp32_terminal/config.example.h`를 `config.h`로 복사해 Wi-Fi, 기기 id, 기기 토큰, 공개 주소를 채우고 Arduino IDE(보드: ESP32 Dev Module)로 올린다. 버튼은 18번(+)·19번(−) 핀과 GND 사이, LED는 2번 핀. 콘솔 "단말 연결"에서 같은 기기 id와 토큰을 넣으면 그 토큰으로 묶인다(토큰을 비우면: 이미 연결한 단말은 토큰을 그대로 두고 가게만 바꾸고, 처음이면 새 토큰을 만들어 한 번 보여 준다).

## ESP8266 단말 (QR 연결)

펌웨어를 고치지 않고 휴대폰 QR로 가게에 묶는 단말. 통신 규약은 [docs/DEVICE_SETUP_API.md](docs/DEVICE_SETUP_API.md)(허브가 이 문서에 맞춤), 허브가 내놓는 값은 [docs/HUB_OUTPUTS.md](docs/HUB_OUTPUTS.md).

1. 펌웨어 올리기: [firmware/esp8266_store_node/README.md](firmware/esp8266_store_node/README.md) (Arduino IDE, Generic ESP8266 Module)
2. 가게를 먼저 등록한다(콘솔 "찾기 / 등록 가게" → 등록). 나오는 사장님 링크 `/o/<가게 코드>`의 뒤 글자가 **가게 코드**다
3. 단말을 켜면 설정용 Wi-Fi `AFTERLIGHT-XXXX` → 휴대폰으로 가게 Wi-Fi·허브 주소를 넣는다
4. 단말이 허브에 인사(`POST /api/device/hello`)하고 설정 주소 `https://<공개 주소>/S/<코드>`를 OLED QR로 띄운다
5. 휴대폰으로 QR → `/setup` 화면에서 가게 코드 → 위치(현재 위치 가져오기 또는 지도에서 핀) → 전체·사용 중 테이블 → 완료. "단말이 설정을 받았어요"가 뜨면 끝
6. 그 뒤 단말은 값이 바뀔 때마다 `POST /api/device/report`(CSV 한 줄)로 보내고, 허브는 `data/device_reports.csv`에 쌓는다(git에 없음)

- 위치(GPS)는 https에서만 받는다. 터널 없이 같은 망 http로 열면 지도에서 핀으로 찍는다
- **대기 단말 콘솔**: 상황판 운영자 콘솔(`/board?area=ddp&k=<관리 토큰>`) 맨 아래 "대기 단말". OLED가 없는 단말(가게 B)은 여기 뜬 QR을 휴대폰으로 찍어 5단계를 한다
- 내보내기(운영자 토큰): `GET /api/export/device_reports.csv`, `GET /api/export/stores.csv`. 다른 기기에서 받기 예시 `python tools/receiver_example.py pull https://<허브 주소> --admin <관리 토큰>`
- 추천 지역 지도: `/map?area=ddp&origin=ddp` (토큰 없음. 지금 시민 화면이 추천할 가게·빈자리·배정·단말 위치)
- 기존 ESP32 단말(`POST /api/device/tables`)은 그대로 쓴다

## 데이터 출처

서울 열린데이터광장: 실시간 인구데이터(OA-21778), 실시간 도시데이터(OA-21285), 일반음식점 인허가 정보(OA-16094), 행정동 단위 생활인구(OA-14991), 수도권 생활이동(OA-22298), 상권분석서비스 추정매출(OA-15572). 공공누리 1유형(출처표시). 지도: © OpenStreetMap contributors.
