// AFTERLIGHT 가게 단말(ESP8266) 기본 설정.
// Wi-Fi·서버 주소는 처음 켤 때 휴대폰 설정 화면에서 넣으므로 여기는 기본값만 둔다.
#pragma once

#define FW_VERSION        "esp8266-1.0.2"

// 허브 주소 기본값(설정 화면에서 바꿀 수 있다)
// - DEFAULT_PUBLIC_URL: 다른 Wi-Fi에서 닿는 공개 주소(Cloudflare 터널). 이름 있는 터널이면 고정 주소를 적는다.
// - DEFAULT_LAN_URL: 같은 Wi-Fi에서 고정 IP로 닿는 주소. 비우면 공개 주소만 쓴다.
#define DEFAULT_PUBLIC_URL  ""
#define DEFAULT_LAN_URL     "http://172.30.1.61:8000"   // 라즈베리파이 허브 고정 IP (v4)

// 키패드 배선 (가게노드 회로도: R1~R4 = D6 D7 D5 D3, C1~C3 = D8 D0 D4)
#define ROW_PINS  {12, 13, 14, 0}
#define COL_PINS  {15, 16, 2}

// 실제 키 위치가 다르면 여기만 고친다. 시리얼 모니터에 "key r? c?"가 찍히니 눌러 보고 맞춘다.
#define KEYMAP { {'1','2','3'}, {'4','5','6'}, {'7','8','9'}, {'*','0','#'} }

// 키 역할
#define KEY_PLUS    '#'     // 손님 들어옴: 사용 중 +1
#define KEY_MINUS   '*'     // 손님 나감: 사용 중 −1
#define KEY_TURN    '0'     // 짧게: 만석이라 돌려보냄 기록 / 길게(3초): 테이블 수 설정

// OLED (0.96" 128x64 I2C, SDA=D2/GPIO4, SCL=D1/GPIO5). SH1106 칩이면 1로 바꾼다.
#define OLED_SH1106 0

// 시간(ms)
#define LONG_PRESS_MS      3000   // '0' 설정 모드, '*' 초기화(사용 중 0)
#define FACTORY_RESET_MS   5000   // '*' + '#' 동시에: 공장 초기화(Wi-Fi·연결 정보 지움)
#define SEND_SETTLE_MS     300    // 키를 연달아 누르면 마지막 값만 보낸다
#define STATE_POLL_MS      15000  // 허브 값과 맞추기(웹에서 바꾼 값 반영)
#define CONFIG_POLL_MS     600000 // 가게 정보(코드·위치) 다시 받기
#define PAIR_POLL_MS       3000   // QR 설정이 끝났는지 확인
