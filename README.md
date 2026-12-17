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
