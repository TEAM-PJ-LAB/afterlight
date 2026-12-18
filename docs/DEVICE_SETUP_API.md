# ESP8266 가게 단말 ↔ 허브 통신 규약 v1.0

- 작성일: 2026-12-19
- 대상: `firmware/esp8266_store_node`(펌웨어 v`esp8266-1.0.0`) ↔ 라즈베리파이 허브(`afterlight/api.py`)
- 원칙: 펌웨어는 이 문서대로 이미 만들어져 컴파일까지 확인됨. 허브가 이 문서에 맞춤. 바꿔야 하면 펌웨어도 같이 고칠 것
- 기존 ESP32 단말 API(`POST /api/device/tables`의 delta·seq 방식)는 그대로 둠

---

## 1. 전체 흐름

| 단계 | 단말 | 휴대폰(사장님) | 허브 |
|---|---|---|---|
| ① Wi-Fi | 설정용 Wi-Fi `AFTERLIGHT-XXXX`를 열고 OLED에 Wi-Fi QR 표시 | QR로 접속 → `http://192.168.4.1`에서 가게 Wi-Fi·허브 주소 입력 | — |
| ② 인사 | `POST /api/device/hello` | — | 연결 코드 발급, 설정 주소(`https://공개주소/S/코드`) 응답 |
| ③ 가게 설정 | 설정 주소를 OLED QR로 표시, `GET /api/device/config?claim=`을 3초마다 확인 | QR → 허브 `/setup` 화면(HTTPS)에서 가게 코드·GPS·테이블 수 입력 | 단말을 가게에 묶고 단말 토큰 발급 |
| ④ 설정 수신 | config 200 → 토큰·가게 코드·위치·테이블 수 저장 | — | 토큰 전달(10분 동안만 다시 줌) |
| ⑤ 평소 | 값이 바뀌면 `POST /api/device/report`(CSV 한 줄), 15초마다 `GET /api/device/state` | 사장님 화면·웹에서 값 변경 가능 | CSV 파일에 쌓고 배분 엔진에 반영 |

- GPS는 브라우저 위치 정보(`navigator.geolocation`)로 받음 → **HTTPS에서만 동작**하므로 ③은 단말(http)이 아니라 허브의 공개 주소(터널, https)에서 함
- 단말은 같은 망 주소(LAN, 고정 IP)를 먼저 쓰고 안 되면 공개 주소를 씀

---

## 2. 공통

- 단말 id: `esp8266-` + 칩 id 소문자 16진 6자리 (예: `esp8266-1a2b3c`). 정규식 `^[a-z0-9-]{3,40}$`
- claim(연결 비밀값): 단말이 처음 켤 때 만든 12자 `[A-Za-z0-9]`. 허브는 해시만 저장
- 인증: 토큰이 필요한 요청은 헤더 `X-Device-Token`
- 오류 응답: 기존 허브 형식(`HubError`) 그대로. 단말은 상태 코드만 봄
- 모든 응답에 가능하면 `public_base`(지금 공개 주소, 예: `https://xxx.trycloudflare.com`)를 넣음 → 단말이 저장해 두고 다음부터 씀(임시 터널 주소가 바뀌어도 같은 망에서 한 번 닿으면 따라감)

---

## 3. 엔드포인트

### 3-1. `POST /api/device/hello` (인증 없음)

요청 (JSON)

```json
{"device_id": "esp8266-1a2b3c", "claim": "Ab3dE5fG7hJk", "fw": "esp8266-1.0.0", "display": true}
```

응답 200

```json
{"setup_url": "https://<공개주소>/S/K7Q2MX", "public_base": "https://<공개주소>", "paired": false}
```

- 연결 코드: 6자, 문자 집합 `23456789ABCDEFGHJKLMNPQRSTUVWXYZ`(0·O·1·I 제외), 대기 중인 것끼리 겹치지 않음
- 같은 device_id + 같은 claim으로 다시 오면 같은 코드를 돌려줌. claim이 다르면 대기 항목을 새로 만듦(코드도 새로)
- `setup_url`은 반드시 공개 주소 기준(`cfg.public_url` → 임시 터널 → 요청 주소 순). 경로는 **`/S/` + 대문자 코드**
  - 이유: 단말이 주소 전체를 대문자로 바꿔 QR 영숫자 모드로 담음 → 긴 터널 주소도 OLED에 2배 크기(29칸)로 들어감
- 대기 항목은 24시간 뒤 만료. IP당 분당 30회 제한
- `display`: OLED가 없는 단말(false)은 운영자 콘솔·상황판에 대기 단말과 설정 주소를 보여 줄 것

### 3-2. `GET /S/{code}`, `GET /s/{code}`

- `302` → `/setup?code={CODE}` (코드는 대소문자 구분 없음)

### 3-3. 설정 화면 `GET /setup?code=...` 과 그 API

| 메서드·경로 | 요청 | 응답 |
|---|---|---|
| `GET /api/setup/{code}` | — | `{"device_id", "fw", "display", "status"}` — status: `waiting_store`, `ready`, `delivered`, `expired` |
| `POST /api/setup/{code}/store` | `{"store_code"}` | `{"store_id", "name", "area", "lat", "lon", "total", "used"}` (lat·lon은 가게 목록 좌표) |
| `POST /api/setup/{code}/complete` | `{"store_code", "lat", "lon", "accuracy_m", "total", "used"}` | `{"ok": true, "store_id", "name"}` |
| `GET /api/setup/{code}/status` | — | `{"status"}` — 단말이 설정을 받아 가면 `delivered` |

- **가게 코드(store_code)** = 운영자가 가게를 등록할 때 발급하는 가게 토큰(사장님 화면 링크 `/o/{token}`의 token). `hub.store_by_token()`으로 확인함
- complete가 하는 일
  - `hub.bind_device(device_id, store_id)`로 새 단말 토큰 발급(처음 묶는 단말) → 대기 항목에 평문 토큰을 **10분만** 보관
  - 단말 위치 저장: devices 표에 `lat`, `lon`, `loc_accuracy_m`, `loc_at` 열 추가
  - `hub.set_tables(store_id, used=..., total=...)`
  - 상태 `ready`
- lat·lon 범위 확인(대한민국 대략 33~39, 124~132). 위치를 못 받으면 가게 목록 좌표를 씀(지도에서 핀을 옮길 수 있게)

### 3-4. `GET /api/device/config`

(가) 연결 중 — `?device_id=...&claim=...` (토큰 없음)

| 상황 | 응답 |
|---|---|
| 모르는 단말·claim 틀림·만료 | `404` |
| 아직 휴대폰에서 설정 중 | `202 {"status": "pending"}` |
| 설정 끝 | `200` + 아래 설정(토큰 포함). 처음 준 뒤 status=`delivered`, 10분 동안은 같은 토큰을 다시 줌, 그 뒤 평문 삭제 |

(나) 연결 뒤 — `?device_id=...` + `X-Device-Token` → `200` + 설정(토큰 없음). 401이면 토큰 틀림

설정 JSON

```json
{"device_token": "...(연결 중에만)", "store_id": "3000000-101-2019-00123", "store_name": "OO식당",
 "lat": 37.5665, "lon": 127.0094, "total": 10, "used": 3, "public_base": "https://<공개주소>"}
```

- lat·lon: 설정 때 받은 단말 위치, 없으면 가게 목록 좌표

### 3-5. `POST /api/device/report` (`X-Device-Token`, `Content-Type: text/csv`)

본문: CSV 한 줄(머리줄 없음), 13칸

```
device_id,store_id,seq,event,used,total,free,turnaway,lat,lon,rssi,uptime_s,fw
esp8266-1a2b3c,3000000-101-2019-00123,42,in,6,10,4,3,37.566500,127.009400,-61,3605,esp8266-1.0.0
```

| 칸 | 뜻 |
|---|---|
| seq | 단말이 값을 바꿀 때마다 1씩 올림(플래시에 저장, 새 토큰을 받으면 0부터) |
| event | `in`(+1) `out`(−1) `turnaway`(만석 돌려보냄) `set`(테이블 수 다시 넣음) `reset`(사용 중 0) `paired`(설정 직후) `change`(다시 켠 뒤 다시 보냄) |
| used·total·free | 보낼 때의 값 전체(차이 아님) → 몇 번 다시 보내도 결과가 같음 |
| turnaway | 돌려보낸 누적 횟수 |

허브 처리

1. 13칸이 아니거나 숫자가 아니면 `422`
2. 토큰의 단말과 device_id가 다르면 `401`
3. `seq <= devices.last_seq`이면 적용하지 않고 `200` + `"duplicate": true`(지금 값)
4. 아니면 `hub.device_set(used, total)`, `last_seq = seq`
5. `data/device_reports.csv`에 한 줄 추가: 맨 앞에 `received_at`(KST ISO8601), 맨 뒤에 `store_id_hub`(토큰으로 찾은 가게). 파일이 없으면 머리줄부터
6. 응답 `200`

```json
{"store": "OO식당", "total": 10, "used": 6, "free": 4, "incoming": 2, "wave_on": true,
 "public_base": "https://<공개주소>", "duplicate": false}
```

- 단말 동작: 401이 3번 이어지면 토큰을 지우고 ③부터 다시. 409·422면 그 값을 버리고 허브 값으로 맞춤. 그 밖의 실패는 2초→30초로 늘리며 다시 보냄

### 3-6. `GET /api/device/state` (기존, `X-Device-Token`)

- 기존 응답(`store`, `total`, `used`, `incoming`, `wave_on`)에 `public_base`를 더함
- 단말은 보낼 값이 없을 때 허브의 total·used를 따름(사장님 화면·웹에서 바꾼 값이 단말에 반영됨)

### 3-7. CSV 내보내기 (운영자 토큰: `X-Admin-Token` 또는 `?k=`)

| 경로 | 내용 |
|---|---|
| `GET /api/export/device_reports.csv` | `data/device_reports.csv` 전체 |
| `GET /api/export/stores.csv` | 참여 가게 지금 값: `store_id,name,area,lat,lon,total,used,free,updated_at,device_id,device_seen_at,turnaway_total` |

- 다른 곳의 기기는 이 CSV를 받아 반영함(예시: `receiver_example.py pull`)

---

## 4. 단말 키 동작 (참고)

| 키 | 동작 | 보내는 event |
|---|---|---|
| # | 손님 들어옴, 사용 중 +1 | in |
| * | 손님 나감, 사용 중 −1 | out |
| 0 짧게 | 만석이라 돌려보냄 | turnaway |
| 0 3초 | 테이블 수 다시 넣기(전체 → 사용 중, #=확인, *=지우기·취소) | set |
| * 3초 | 사용 중을 0으로 | reset |
| * + # 5초 | 공장 초기화(Wi-Fi·연결·값 지움) | — |
