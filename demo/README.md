# AFTERLIGHT 가상 시연 (장비 없이 링크 하나로)

라즈베리파이 허브의 실제 코드(`afterlight/` 패키지와 FastAPI 앱)를 브라우저 안 파이썬(Pyodide 0.27.7, 파이썬 3.12)으로 그대로 돌리고, 허브·가게 단말(ESP32)·손님 폰·사장님 폰 사이의 통신만 소프트웨어로 바꾼 시연 페이지다.

- 공개 시연 링크(로그인 없이 누구나): https://team-pj-lab.github.io/afterlight/ (`gh-pages` 브랜치)
- claude.ai 아티팩트: https://claude.ai/artifact/TzsYJmrqNSfRMsJGFGS64x (비공개, 공유는 claude.ai에서 켠다)
- 화면의 **▶ S2 자동 시연**을 누르면 아래 7단계가 약 26초 동안 실제 화면 버튼을 눌러 가며 진행된다.

| 단계 | 내용 | PRD |
| --- | --- | --- |
| 1 | 운영자 콘솔에서 S2 시연 설정(출구 DDP 하나, 퇴장 5,000명) | |
| 2 | 회차 종료 → 배분: 가게 5곳에 10팀 배정 | F5 |
| 3 | 손님 5명이 동시에 QR(LTE → 터널 → 허브) | F6 |
| 4 | 1순위 5명 모두 다른 가게, 6자리 방문 코드 | F6·F7 |
| 5 | 사장님이 코드 확인 → 모의화폐 지급 5건 | F8 |
| 6 | 가게 단말 − 버튼 → 상황판 반영 | F9 |
| 7 | 와이파이 끊긴 동안 누른 3번이 다시 연결되면 빠짐없이·중복 없이 반영 | T9 |

허브 카드의 **전원 뽑기**로 T13(전원이 빠졌다 다시 켜져도 원장·등록 가게·단말이 그대로)도 보여 줄 수 있다.

## 구성

| 경로 | 내용 |
| --- | --- |
| `web/index.html` | 시연 화면: 가상 라즈베리파이(Pyodide), 가상 네트워크, 손님 폰 5대·사장님 폰·ESP32 단말, S2 자동 시연 |
| `web/bridge.py` | 가상 허브: `afterlight.api.create_app()`을 그대로 만들고 HTTP 대신 ASGI로 요청을 넘긴다 |
| `web/vnet.js` | 화면 쪽 통신 부품: 화면의 `fetch`·`EventSource`·QR 이미지를 가상 네트워크로 보낸다 |
| `web/streets.js` | 바탕 지도 타일 대신 OSM 도보망 선 |
| `data/` | 녹화 인구(12/18 14:00~12/19 03:00, DDP 일대 4곳)와 DDP 도로선. `--refresh-data`로 다시 뽑는다 |
| `build.py` | 저장소 코드·데이터로 `dist/`(올릴 파일 전부)를 만든다 |
| `check/` | 대조(`scenario.py`·`pyodide_run.js`)와 브라우저 검증(`serve.py`·`e2e.js`) |

화면 3개(`afterlight/web/*.html`)는 복사할 때 `vnet.js` 한 줄을 끼우고 경로만 바꾼다(사장님 화면은 토큰을 주소의 `?t=`에서 읽는 한 줄). 허브 코드는 한 글자도 고치지 않는다.

## 만들기

```bash
python demo/build.py            # demo/dist/ (파일 31개, 약 30MB)
python demo/build.py --check    # + 같은 S2를 이 파이썬과 Pyodide(Node)에서 돌려 결과 대조 (fastapi·numpy, node 필요)
```

`dist/`를 정적 호스팅(아티팩트, GitHub Pages 등)에 그대로 올리면 된다. GitHub Pages는 `dist/` 내용을 `gh-pages` 브랜치 맨 위에 두면 된다(`.nojekyll` 포함). 상황판 QR은 `*.github.io`에서 열면 그 주소(`…/c?o=ddp` → `c/index.html`이 시연 첫 화면으로 돌림), 그 밖에서는 아티팩트 링크를 담는다. 받은 파일(Pyodide 배포판, fastapi·starlette·segno 휠)은 임시 폴더에서 쓰고 지운다.
Pyodide 스크립트는 jsDelivr CDN에서 받고, Pyodide가 `fetch`로 받는 wasm·표준 라이브러리·패키지는 `dist/pyo/`(base64 텍스트)에서 준다. 아티팩트 페이지는 외부 주소로 `fetch`를 못 하기 때문이다(스크립트만 됨). 패키지는 배포판 잠금 파일의 sha256과 대조한 것만 쓴다.

브라우저 검증(아티팩트와 같은 보안 규칙):

```bash
python demo/check/serve.py &    # http://127.0.0.1:8765/index.html
npx playwright install chromium && node demo/check/e2e.js
```

## 무엇이 진짜이고 무엇을 흉내 냈나

| | 내용 |
| --- | --- |
| 그대로 | `hub.py`·`engine.py`·`api.py`·`db.py`·`config.py` 원본, 화면 3개, 배분 계산, SQLite 원장, 세션 쿠키 서명, 단말 토큰·seq 중복 처리 |
| 바꾼 것 | HTTP → 가상 네트워크(지연 가정: 와이파이 3~15ms, LTE·터널 35~90ms). 웹 서버 스레드 → 바로 호출(브라우저에는 스레드가 없다). ESP32 펌웨어 → 같은 규칙의 자바스크립트(seq 플래시 저장, 대기열 32개, 5초 재시도, 2초 시간 제한, 같은 망 실패 시 공개 주소, LED 1번·3번·1초 간격·빠르게). 지도 타일 → OSM 도보망 선. 실시간 인구 수집 → 12/18 19:00부터 녹화 재생 |
| 못 하는 것 | 서울 실시간 API 호출, 실제 폰 카메라·QR, 여러 사람이 한 허브에 접속(허브는 브라우저마다 하나). 보상 1원당 증분 매출·되찾은 팀은 실측이 아닌 모델 추정 |

## 검증 결과 (2026-12-19)

| 항목 | 결과 |
| --- | --- |
| 네이티브 파이썬(fastapi 0.168·numpy 2.5) ↔ Pyodide(fastapi 0.115·numpy 2.0) 대조 | 같음 (가게 5곳·배정 10팀/5곳·1순위 5명 모두 다름·지급 5건 14,997원·예측 이탈 440.16→435.86팀·1원당 4.98원) |
| 노트북 `result.md` S2와 대조 | 같은 5곳(평양집·신당동떡볶이 삼대할먼네·진할매 원조닭집·종호네콩비지·인생 닭강정), 배정 10팀/5곳 |
| Chrome + 아티팩트와 같은 CSP | 부팅 7.9초, S2 8/8 (25.7초), 허브 전원 뽑기 중 단말 누름 3번 → 다시 켠 뒤 대기열 0, 페이지 오류 0 |
| 아티팩트 뷰어 환경 | 부팅 7.2초, S2 8/8 (26.1초) |

데이터 출처: 서울 열린데이터광장 실시간 인구데이터(OA-21778)·일반음식점 인허가(OA-16094), 공공누리 1유형. 지도: © OpenStreetMap contributors. Pyodide(MPL-2.0)와 함께 담는 패키지의 라이선스·소스 주소는 `dist/pyo/NOTICE.txt`, Leaflet(BSD-2)은 `dist/vendor/leaflet/LICENSE.txt`, FastAPI(MIT)·Starlette·segno(BSD-3)는 `libs.json`의 `lib/_licenses/`에 담긴다.
