// config.h로 복사해서 채운다(config.h는 git에 올리지 않는다).
#pragma once
#define WIFI_SSID     "LTE-ROUTER-SSID"
#define WIFI_PASS     "password"
#define DEVICE_ID     "esp32-01"
#define DEVICE_TOKEN  "운영자 콘솔 '단말 연결'에서 받은 토큰"   // demo_seed --device-token 으로 같은 값을 쓰면 다시 묶어도 그대로
#define HUB_HOST      "afterlight"                       // mDNS 이름(afterlight.local)
#define HUB_IP        ""                                 // 라우터에서 허브 IP를 고정했으면 적는다(예: "192.168.0.10"). mDNS를 막는 라우터 대비
#define HUB_PORT      8000
#define PUBLIC_URL    "https://afterlight.example.com"   // 허브에 못 닿을 때 쓰는 공개 주소
#define PIN_PLUS      18   // + 버튼(다른 쪽은 GND)
#define PIN_MINUS     19   // − 버튼(다른 쪽은 GND)
#define PIN_LED       2    // LED(저항 220Ω 거쳐 GND). 보드 내장 LED면 2
