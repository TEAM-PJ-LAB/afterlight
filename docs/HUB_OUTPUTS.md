# 허브(라즈베리파이)가 내놓는 값

- 작성일: 2026-12-19, 코드 기준 `master` 8183421 + `feat/esp8266-setup`
- 근거: `afterlight/engine.py`, `afterlight/hub.py`, `afterlight/api.py`, `afterlight/web/board.html`, `docs/PRD.md`, `docs/ENGINE.md`
- 단위: 배분은 **테이블(팀)** 단위. 사람 수 = 팀 × 평균 일행 g(기본 2). 거리는 m(도로망 도보 거리, 없으면 직선 × 1.3). 시각은 epoch 초(KST로 표시)

## 1. 한눈에

| 값 | 뜻 | 나오는 곳 | 바뀌는 때 | 인증 |
|---|---|---|---|---|
| 회차 배정표 `alloc` | 가게·출발 지점별 배정 팀 수(planned)와 남은 수(remaining), 보상 단가, 거리 | `POST /api/admin/waves` 응답, `GET /api/board/state`의 `wave.alloc`, `GET /api/admin/report` | 회차 시작 때 만들어지고, 추천·선택·취소·만료 때 remaining만 ±1 | 만들기는 운영자, 읽기는 없음(상황판) |
| 사람별 추천 `offers` | 손님 한 명에게 보여 주는 가게 3곳(1순위 2분 잡기), 코드, 보상 | `GET /api/offers`, `POST /api/offers/{id}/choose·cancel`, `GET /api/me` | 손님 요청 때 | 시민 세션 쿠키(`al_sid`, 허브 서명) |
| 퇴장 인원 제안 `suggest_view` | (지금 인구 − 1시간 뒤 예측) × α | `GET /api/admin/suggest`, `GET /api/board/state`의 `suggest` | 수집기가 인구를 넣을 때(5분) | 운영자 / 없음(상황판) |
| 상황판 상태 `board_state` | 가게 상태·이동·지표·물결·인구·로그 | `GET /api/board/state?area=` | 매 요청 계산(상황판은 SSE + 10초) | 없음 |
| 가게 점 목록 `board_stores` | 지역 가게 전체 이름·좌표·첫 출발 지점 거리, 출발 지점 | `GET /api/board/stores?area=` | 허브를 켤 때(가게 목록 고정) | 없음 |
| SSE 이벤트 | 상태가 바뀌었다는 신호 | `GET /api/stream` | 아래 6절 | 없음 |
| 단말 상태 | 가게명·전체·사용 중·오는 손님·보상 켬 | `GET /api/device/state` | 테이블·추천 바뀔 때 | 단말 토큰 |
| 사장님 상태 | 가게명·전체·사용 중·영업시간·오는 손님·방문 확인 수 | `GET /api/store/me` | 테이블·추천·방문 | 가게 토큰 |

## 2. 회차 배정표 `alloc` (`hub.start_wave` → `engine.plan_wave`/`plan_wave_multi`)

회차 = 운영자가 "회차 종료 → 배분"을 누른 순간 하나. 한 지역에 열린 회차는 하나(새로 열면 앞 회차를 닫음).

| 칸 | 뜻 | 단위 |
|---|---|---|
| `store_id` | 가게(인허가 관리번호) | — |
| `origin` | 출발 지점(출구). `*` 회차는 출구마다 따로 줄 | — |
| `planned` | 이 회차에 이 가게로 보낼 팀 수 | 팀 |
| `remaining` | 아직 손님에게 잡히지 않은 배정. 추천 1순위로 보여 줄 때 −1, 풀리면 +1 | 팀 |
| `reward`(DB `cost`) | 한 팀이 이 가게에 앉으면 주는 보상 = min(k·max(0, d − d0), cap) | 원/팀 |
| `dist` | 출발 지점 → 가게 도보 거리 | m |

회차 요약(`wave_summary`)에 같이 나오는 값: `people`(퇴장 인원, 명), `teams`(= people ÷ g, 팀), `comply`(안내를 따를 팀 = teams × 수락률), `reward_on`(보상 켬: 예측 이탈 ≥ thr × 수요), `loss_none`·`loss_with`(안내 없음·배정 뒤 예측 이탈, 팀), `unmet`(배정 상한이 모자라 못 보낸 팀), `planned_cost`(Σ planned × 단가, 원), `extra`(다시 고르는 횟수별 범위, 도보 거리 출처, 출구별 수요, 경고).

배정 상한(가게별) = (빈 테이블 − 안내 없이 올 손님 몫) × φ(0.7), 참여·영업 중 가게만. 채우는 순서 = 단가 낮은 순 → 가까운 순.

## 3. 사람별 추천 `offers` (`hub.offers`, `offer_view`, `choose`)

| 값 | 뜻 |
|---|---|
| `stores[]` | 카드 최대 3장: `store_id, name, free(빈 테이블 − 오는 중), walk_min(= max(1, 반올림(거리/67))), dist(m), reward(원), lat, lon, full` |
| 1순위 | 보상 켠 회차: remaining이 가장 큰 가게(같으면 단가·거리). 2·3순위: remaining > 0인 나머지 중 (단가, 거리) 순 |
| 보상 끈 회차 | 참여·빈 테이블 > 0 가게 중 효용 `ln(크기) − 거리/λ` 상위 3곳, 보상 0, 잡기 없음 |
| `hold_until` | 1순위 잡기 끝 시각(2분) |
| `code`, `code_until` | 고른 뒤 6자리 방문 코드와 끝 시각(15분, 부스 3분) |
| `status` | offered → chosen → visited·full, 또는 expired·released·empty |

손님 GPS는 받지 않는다. 출발 지점은 QR의 `o=`로만 정한다.

## 4. 퇴장 인원 제안 `suggest_view` (`hub.suggest_people`)

| 칸 | 뜻 | 단위 |
|---|---|---|
| `people` | (now − fcst_1h) × α, 0 아래면 0 | 명 |
| `now` | 행사장(event_place) 최근 실측 인구 중앙값 (pmin+pmax)/2 | 명 |
| `fcst_1h`, `fcst_time` | 실측 1시간 뒤에 가장 가까운 서울시 예측 | 명, 시각 |
| `people_range`, `alpha_range` | α 0.2~0.4일 때 범위 | 명 |
| `time`, `age_min`, `stale` | 실측 시각, 몇 분 전, 30분 넘었는지(수집 멈춤) | — |
| `jump`, `prev` | 직전 실측보다 50% 넘게 바뀜(API 이상값 의심) | — |
| `fcst_far`, `fcst_off_min` | 예측이 1시간 뒤와 20분 넘게 어긋남 | 분 |
| `reason` | 값이 없을 때 이유(`no_population`, `no_forecast`) | — |

## 5. 상황판 상태 `board_state` (`GET /api/board/state?area=`, 인증 없음)

| 키 | 내용 | 단위·비고 |
|---|---|---|
| `stores` | `{store_id: {size, free, part, fresh, virtual, planned?, remaining?}}` — 참여·입력이 있는 가게와 이번 회차 배정 가게만 | size·free는 테이블. `fresh` = 사장님·단말 입력이 15분 안. 아니면 추정(크기 × (1 − 점유 0.6)) |
| `wave` | 2절 회차 요약 + `alloc` 전체(가게별 이름 포함) | 열린 회차가 없으면 null |
| `kpi` | 분산률(`far_share`, 고른 가게가 500m 밖인 비율), 이탈률(`loss_rate_none·with`), 만석 이탈률(`full_rate`), 보상비(`reward_paid`, `planned_cost`, 원), 되찾은 팀(`recovered_teams`), 증분 매출(`gain`, 원), 보상 1원당 증분 매출(`sales_per_won`), 방문 수(`visits`), 추천 수(`offers`), 수락률 실측·가정, 범위(`range`) | 모델 추정값(실측 아님, ENGINE 4·13장) |
| `moves` | 이번 회차에 가게를 고른 손님: `{store_id, status(chosen·visited·full), origin, lat, lon}` | 지도에 출구→가게 선 |
| `suggest` | 4절 | — |
| `population` | 지역 장소별 최근 인구 한 줄(`pmin, pmax, congest, fcst[]`) | 명 |
| `series` | 행사장 인구 실측 최근 3시간 `obs[]` + 예측 다음 3시간 `fcst[]` (퇴장 물결 그래프) | 명 |
| `log` | 이 지역 이벤트 최근 30개 | — |
| `replay`, `now`, `last_collect`, `time_ok`, `params`, `name` | 재생 상태, 허브 시각, 마지막 수집, 시계 확인, 엔진 파라미터, 지역 이름 | — |

`wave`(회차)라는 이름은 같은 회차를 뜻한다. 상황판의 "퇴장 물결"은 `series`다.

## 6. SSE `/api/stream` (인증 없음)

메시지 형식 `data: {"type", "area", "data", "ts"}`. 15초마다 `: ping`, 서버 종료 때 끊고 브라우저는 3초 뒤 다시 붙는다.

| type | 언제 | data |
|---|---|---|
| `wave` | 회차 시작 | 회차 id, 보상 켬, 퇴장 인원, 출발 지점, 배정 가게 수, 배정 팀 합 |
| `tables` | 테이블 값이 바뀜(사장님·단말·운영자·등록) | 가게 id·이름·전체·사용 중·빈 테이블 |
| `offer` | 추천을 만듦 | 추천 id, 잡은 가게, 회차 |
| `choose` | 손님이 가게를 고름 | 추천 id, 가게 |
| `visit` | 방문 확인 | 추천 id, 가게, seated·full, 보상 |
| `expire` | 5초 검사에서 잡기·코드가 풀림 | 없음 |
| `params`, `clock`, `replay`, `reset` | 운영자 조작 | 바뀐 값 |
| `device` (이번에 추가) | ESP8266 단말이 연결 대기·설정 완료·설정 수신 | `status`만(연결 코드·토큰은 넣지 않음: 스트림이 공개라서) |

화면은 이벤트 내용을 쓰지 않고 "바뀌었다"는 신호로만 써서 200ms 묶어 상태를 다시 읽는다(`board.html`의 `onEvent`).

## 7. 인증 정리

| 인증 | 쓰는 곳 |
|---|---|
| 없음 | `/api/health`, `/api/qr.svg`, `/api/board/*`, `/api/stream`, (추가) `/api/map/state`, `/api/device/hello`, `/api/setup/*` |
| 시민 세션 쿠키 | `/api/offers*`, `/api/me` (IP당 10초 600회) |
| 가게 토큰 `X-Store-Token` | `/api/store/*` |
| 단말 토큰 `X-Device-Token` | `/api/device/tables·state·report`, `/api/device/config`(연결 뒤) |
| 운영자 토큰 `X-Admin-Token` 또는 `?k=` | `/api/admin/*`, (추가) `/api/export/*` |

## 8. "추천 지역"으로 지도에 그릴 값

### 후보

| 후보 | 근거 | 약점 |
|---|---|---|
| A. 이번 회차 남은 배정 `remaining` | 시민 화면 1순위가 바로 "remaining 최대" 가게다. 지금 QR을 찍으면 갈 곳과 같다 | 회차가 없거나 보상 끈 회차면 비어 있음 |
| B. 가게별 빈 테이블 `free`(비율) | 상황판 색과 같은 값, 회차와 무관하게 늘 있다 | 거리·배정을 안 봐서 "보낼 곳"이 아니라 "빈 곳" |
| C. 출발 지점·도보 반경(`far_m` 500m ÷ 1.3) | 분산률 기준선. 원 밖으로 보낼수록 분산 | 범위일 뿐 가게 순위가 아님 |
| D. 계획 배정 `planned` | 엔진의 최적 배분 결과 그대로 | 이미 다 잡혀 소진된 가게도 크게 보임 |

### 제안(이번에 구현한 것)

**"지금 시민 화면이 추천할 가게"를 그대로 지도에 그린다** — `hub.offers`와 같은 규칙으로 고른다.

- 보상 켠 회차: 그 출발 지점 줄에서 `remaining > 0`이고 지금 보낼 자리가 있는(`_room`: 참여·영업, 빈 테이블 − 오는 중 > 0) 가게를 (remaining 큰 순, 단가, 거리)로 줄 세움. 근거 `basis = "alloc"`
- 회차가 없거나 보상 끈 회차: 참여·빈 테이블 > 0 가게를 효용 `ln(크기) − 거리/λ` 순. 근거 `basis = "utility"`
- 그 위에 B(가게 점 색 = 빈자리 비율), C(출발 지점·500m 도보 원), D(배정 가게는 파랑·배정 수만큼 크게), 단말이 보낸 위치(GPS)를 함께 그린다
- 경로: `GET /api/map/state?area=&origin=` (토큰 없음). 상황판(`/api/board/state`)에 이미 공개된 값과 단말 위치만 쓴다. 단말 id·토큰·연결 코드는 넣지 않는다
- 화면: `/map?area=ddp&origin=ddp`, `/api/stream` SSE + 10초마다 다시 읽기

판단이 갈릴 수 있는 점: 단말 GPS 위치를 공개 지도에 보이는 것(가게 위치라 가게 목록 좌표와 같은 수준으로 봄 — 추정). 숨기려면 `map_view`의 `gps` 한 줄만 빼면 된다.
