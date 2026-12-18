# AFTERLIGHT 가상 시연 (장비 없이 링크 하나로)

라즈베리파이 허브의 실제 코드(v4: `afterlight/` 패키지와 FastAPI 앱)를 브라우저 안 파이썬(Pyodide 0.27.7, 파이썬 3.12)으로 그대로 돌리고, 허브·ESP8266 가게 단말·사장님 폰·손님 폰 사이의 통신만 소프트웨어로 바꾼 시연 페이지다.

- 공개 시연 링크(로그인 없이 누구나): https://team-pj-lab.github.io/afterlight/ (`gh-pages` 브랜치)
- 현장 허브 고정 링크: 추천 지도 https://team-pj-lab.github.io/afterlight/map/ · 손님 화면 https://team-pj-lab.github.io/afterlight/go/ → `live.json`의 터널 주소(라즈베리파이 `cloudflared`)로 보낸다. 터널을 다시 켜 주소가 바뀌면 `live.json`만 고친다
- claude.ai 아티팩트: https://claude.ai/artifact/TzsYJmrqNSfRMsJGFGS64x (비공개, 공유는 claude.ai에서 켠다)
- 화면의 **▶ 자동 시연**을 누르면 아래 15단계가 실제 화면 버튼과 단말 키를 눌러 가며 진행된다.

| 단계 | 내용 | 근거 |
| --- | --- | --- |
| 1 | 새 단말: 설정 Wi-Fi + OLED Wi-Fi QR(1/3) → 사장님 폰이 붙으면 설정 화면(192.168.4.1) | 펌웨어 `startPortal` |
| 2 | 가게 Wi-Fi·비밀번호 입력(허브 같은 망 주소는 파이 고정 IP `172.30.1.61:8000`이 미리 채워짐) | `config.h` |
| 3 | `POST /api/device/hello` → 연결 코드 → OLED에 https 설정 QR(3/3, `/S/코드`) | 규약 3-1 |
| 4 | 3/3 QR → 허브 `/setup`, 가게 코드 자동 채움(사장님 화면을 연 폰) | 규약 3-3 |
| 5 | 휴대폰 GPS(https에서만)로 단말 위치 | 규약 3-3 |
| 6 | 테이블 수 → 완료 → 단말이 3초마다 `config` 확인, 토큰 받음 → CSV `paired` | 규약 3-4·3-5 |
| 7 | `#` (손님 들어옴) → CSV 한 줄 → 허브 파일·상황판·지도·수신 기기(다른 Wi-Fi) | 규약 3-5·3-7 |
| 8~12 | S2: 운영자 설정 → 회차 배분(5곳 10팀) → 손님 5명 QR → 1순위 모두 다름·방문 코드 → 사장님 확인·지급 5건 | F5~F8 |
| 13 | 단말이 허브 값(방문 확인으로 늘어난 사용 중)을 맞춘 뒤 `*` (손님 나감) → CSV → 상황판 반영 | F9 |
| 14 | 가게 Wi-Fi가 끊긴 동안 `# # *` → 다시 연결되면 마지막 값 한 줄(중복 없음) | T9 |
| 15 | `0` 3초 → 테이블 수 다시 넣기(전체 12) → CSV `set` | 펌웨어 `onLongKey` |

단말 카드의 **OLED 빼기**는 OLED 없는 단말(설정 주소를 운영자 콘솔 '대기 단말' QR로)을, **초기화(*+# 5초)**는 공장 초기화를 보여 준다. 허브 카드의 **전원 뽑기**로 T13(전원이 빠졌다 다시 켜져도 원장·등록 가게·단말·CSV 파일이 그대로, 단말은 2초→30초 재시도 뒤 마지막 값 한 줄)도 보여 줄 수 있다.

## 구성

| 경로 | 내용 |
| --- | --- |
| `web/index.html` | 시연 화면: 가상 라즈베리파이(Pyodide), 가상 네트워크, 모니터(상황판 ↔ 추천 지도), 손님 폰 5대·사장님 폰·ESP8266 단말(OLED 128×64, 4×4 키패드 S1~S16, 넷째 열 미연결, 시리얼 모니터), 허브 CSV 기록·수신 기기 패널, 자동 시연 15단계 |
| `web/portal.html` | 단말 설정 Wi-Fi(192.168.4.1)에서 펌웨어가 보여 주는 화면과 같은 화면 |
| `web/live/`, `web/live.json` | 고정 링크 `map/`·`go/` → 현장 허브 터널 주소 |
| `web/bridge.py` | 가상 허브: `afterlight.api.create_app()`을 그대로 만들고(`origins='ddp'`, 파이 시연 설정과 같게) HTTP 대신 ASGI로 요청을 넘긴다. 단말 OLED QR 행렬(segno, 오류 정정 L) |
| `web/vnet.js` | 화면 쪽 통신 부품: 화면의 `fetch`·`EventSource`·QR 이미지를 가상 네트워크로 보낸다. 휴대폰 GPS(https에서만)·막힌 localStorage 대신 |
| `web/streets.js` | 바탕 지도 타일 대신 OSM 도보망 선, Leaflet 기본 핀(PNG) 대신 SVG 핀 |
| `data/` | 녹화 인구(12/18 14:00~12/19 03:00, DDP 일대 4곳)와 DDP 도로선. `--refresh-data`로 다시 뽑는다 |
| `build.py` | 저장소 코드·데이터로 `dist/`(올릴 파일 전부)를 만든다 |
| `check/` | 대조(`scenario.py`·`pyodide_run.js`)와 브라우저 검증(`serve.py`·`e2e.js`) |

화면 5개(`afterlight/web/*.html`: 상황판·손님·사장님·단말 설정·추천 지도. 추천 지도는 고정 링크 `map/`과 겹치지 않게 `areamap.html`로)는 복사할 때 `vnet.js` 한 줄을 끼우고 경로만 바꾼다(사장님 화면은 토큰을 주소의 `?t=`에서 읽는 한 줄). 허브 코드는 한 글자도 고치지 않는다.

## 만들기

```bash
python demo/build.py            # demo/dist/ (파일 38개, 약 30MB)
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
| 그대로 | v4 `hub.py`·`engine.py`·`api.py`·`db.py`·`config.py` 원본, 화면 5개, 배분 계산, SQLite 원장, 세션 쿠키 서명, 단말 QR 연결(연결 코드·claim·토큰 10분)·CSV 13칸 보고·seq 중복 처리·CSV 내보내기 |
| 바꾼 것 | HTTP → 가상 네트워크(지연 가정: 같은 망 3~15ms, LTE·터널 35~110ms). 웹 서버 스레드 → 바로 호출(브라우저에는 스레드가 없다). ESP8266 펌웨어(v1.0.2) → 같은 규칙의 자바스크립트(설정 Wi-Fi·OLED QR·같은 망 먼저 → 공개 주소, hello 5초·config 3초·state 15초·config 10분, 연달아 누르면 마지막 값만 0.3초, 실패 2→30초, 401 세 번이면 다시 QR, 플래시 2초 모아 쓰기, 길게 3초·동시 5초). 휴대폰 GPS → 가게 좌표 ±4m, 정확도 8~14m(https에서만). 지도 타일 → OSM 도보망 선. 실시간 인구 수집 → 12/18 19:00부터 녹화 재생 |
| 못 하는 것 | 서울 실시간 API 호출, 실제 폰 카메라·QR, 여러 사람이 한 허브에 접속(허브는 브라우저마다 하나). 보상 1원당 증분 매출·되찾은 팀은 실측이 아닌 모델 추정 |

## 검증 결과 (2026-12-19, v4)

| 항목 | 결과 |
| --- | --- |
| 허브 자동 테스트(v4) | 2,891개 통과 · 실패 0 |
| 네이티브 파이썬(fastapi 0.168·numpy 2.5) ↔ Pyodide(fastapi 0.115·numpy 2.0) 대조 | 같음: S2(가게 5곳·배정 10팀/5곳·1순위 5명 모두 다름·지급 5건 14,997원·예측 이탈 440.16 → 435.86팀·1원당 4.98원) + ESP8266(hello → `/S/` 302 → config 202 → 설정 화면 → config 200·토큰 → CSV 보고 4줄·중복·422·401 → 추천 지도 단말 위치 → CSV 내보내기) |
| Chrome + 아티팩트와 같은 CSP(`check/e2e.js`) | 부팅 약 6.5초, 자동 시연 16/16(약 70초), 허브 전원 뽑기 중 단말 키 3번 → 다시 켠 뒤 마지막 값 1줄(seq 하나), OLED 없는 단말을 운영자 콘솔 QR로 연결, 페이지 오류 0 |

데이터 출처: 서울 열린데이터광장 실시간 인구데이터(OA-21778)·일반음식점 인허가(OA-16094), 공공누리 1유형. 지도: © OpenStreetMap contributors. Pyodide(MPL-2.0)와 함께 담는 패키지의 라이선스·소스 주소는 `dist/pyo/NOTICE.txt`, Leaflet(BSD-2)은 `dist/vendor/leaflet/LICENSE.txt`, FastAPI(MIT)·Starlette·segno(BSD-3)는 `libs.json`의 `lib/_licenses/`에 담긴다.
