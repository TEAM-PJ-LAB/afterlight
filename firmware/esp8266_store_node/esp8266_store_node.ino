// AFTERLIGHT 가게 단말 — Arducam ESP8266 UNO V2 + 4x4 키패드(3열) + 0.96" OLED(선택)
//
// 하는 일
//  1) 처음 켜면 단말이 Wi-Fi(AFTERLIGHT-XXXX)를 열고 OLED에 QR을 띄운다 → 휴대폰으로 가게 Wi-Fi를 넣는다
//  2) Wi-Fi가 붙으면 허브에 인사(/api/device/hello)하고 받은 설정 주소를 QR로 띄운다
//     → 휴대폰으로 가게 코드·위치(GPS)·테이블 수를 넣으면 단말이 그 설정을 받는다(/api/device/config)
//  3) 평소: # = 손님 들어옴(+1), * = 나감(−1), 0 = 만석이라 돌려보냄
//     0을 3초 = 테이블 수 다시 넣기, *를 3초 = 사용 중 0으로, * + # 5초 = 공장 초기화
//  4) 값이 바뀔 때마다 CSV 한 줄로 허브에 보낸다(/api/device/report). 못 보내면 다시 보낸다(항상 최신 값 전체를 보냄)
//  5) 15초마다 허브 값을 받아 웹에서 바꾼 값을 반영한다(/api/device/state)
//
// 보드: Arduino IDE → 보드 "Generic ESP8266 Module"(또는 NodeMCU 1.0), Flash Size 4MB(FS:2MB), CPU 160MHz 권장
// 라이브러리: U8g2, ArduinoJson(7.x), QRCode(Richard Moore)

#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <DNSServer.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClientSecureBearSSL.h>
#include <LittleFS.h>
#include <Ticker.h>
#include <Wire.h>
#include <ArduinoJson.h>
#include <U8g2lib.h>
#include <qrcode.h>
#include <memory>
#include "config.h"

// ======================================================================
// 저장 값
// ======================================================================
struct Config {
  String ssid, pass;          // 가게 Wi-Fi
  String pubUrl, lanUrl;      // 허브 공개 주소(https), 같은 망 주소(http, 선택)
  String claim;               // 연결 비밀값(처음 켤 때 만들어 둠)
  String apPass;              // 설정용 Wi-Fi 비밀번호(처음 켤 때 만들어 둠)
  String token;               // 단말 토큰(QR 설정이 끝나면 허브에서 받음)
  String storeId, storeName;  // 가게 개인코드, 가게 이름
  double lat = 0, lon = 0;    // 가게 위치(설정 화면에서 받은 GPS)
};
struct State {
  int total = 0, used = 0;    // 전체 테이블, 사용 중 테이블
  uint32_t seq = 0;           // 보낸 값 번호(허브가 오래된 값을 버리는 데 씀)
  uint32_t turnaway = 0;      // 만석이라 돌려보낸 누적 횟수
};
Config cfg;
State st;
String deviceId;

// ======================================================================
// 화면
// ======================================================================
#if OLED_SH1106
U8G2_SH1106_128X64_NONAME_F_HW_I2C oled(U8G2_R0, U8X8_PIN_NONE);
#else
U8G2_SSD1306_128X64_NONAME_F_HW_I2C oled(U8G2_R0, U8X8_PIN_NONE);
#endif
bool hasOled = false;
String toast; uint32_t toastUntil = 0;
bool screenDirty = true;

// ======================================================================
// 동작 단계
// ======================================================================
enum Mode { M_PORTAL, M_CONNECT, M_PAIR, M_RUN, M_TABLESET };
Mode mode = M_CONNECT;

ESP8266WebServer web(80);
DNSServer dns;
bool portalOn = false;
String apSsid;
uint32_t connectStart = 0, connectedAt = 0;
String portalMsg;                    // 설정 화면 상태 문구

String setupUrl;                     // 허브가 준 QR 설정 주소
uint32_t lastPair = 0, lastHello = 0;
bool helloOk = false;

bool reportPending = false; uint32_t lastChange = 0, nextTry = 0, backoff = 2000;
uint32_t lastStatePoll = 0, lastConfigPoll = 0;
bool online = false; int authFails = 0;
int incoming = 0; bool waveOn = false;
bool stateDirty = false; uint32_t stateDirtyAt = 0;
uint32_t lanFailUntil = 0;

// 테이블 수 설정 화면
int tsStep = 0; String tsBuf;
bool wifiFailed = false;

void queueReport(const char *event);
void startPortal();

// ======================================================================
// 유틸
// ======================================================================
String randomStr(int n, const char *chars) {
  String s; size_t m = strlen(chars);
  for (int i = 0; i < n; i++) s += chars[ESP.random() % m];
  return s;
}
String trimSlash(String u) { u.trim(); while (u.endsWith("/")) u.remove(u.length() - 1); return u; }
String htmlEsc(const String &s) {
  String o; o.reserve(s.length() + 8);
  for (char c : s) {
    if (c == '<') o += "&lt;"; else if (c == '>') o += "&gt;"; else if (c == '&') o += "&amp;";
    else if (c == '"') o += "&quot;"; else if (c == '\'') o += "&#39;"; else o += c;
  }
  return o;
}
String urlEnc(const String &s) {
  String o; const char *hex = "0123456789ABCDEF";
  for (uint8_t c : s) {
    if (isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') o += (char)c;
    else { o += '%'; o += hex[c >> 4]; o += hex[c & 15]; }
  }
  return o;
}
void showToast(const String &t, uint32_t ms = 1500) { toast = t; toastUntil = millis() + ms; screenDirty = true; }

// ======================================================================
// 저장(LittleFS)
// ======================================================================
void saveConfig() {
  JsonDocument d;
  d["ssid"] = cfg.ssid; d["pass"] = cfg.pass; d["pub"] = cfg.pubUrl; d["lan"] = cfg.lanUrl;
  d["claim"] = cfg.claim; d["ap"] = cfg.apPass; d["token"] = cfg.token;
  d["sid"] = cfg.storeId; d["sname"] = cfg.storeName; d["lat"] = cfg.lat; d["lon"] = cfg.lon;
  File f = LittleFS.open("/cfg.tmp", "w");
  if (!f) { Serial.println(F("[저장] cfg 쓰기 실패")); return; }
  serializeJson(d, f); f.close();
  LittleFS.remove("/cfg.json"); LittleFS.rename("/cfg.tmp", "/cfg.json");   // 쓰다 꺼져도 예전 파일이 남게
}
void loadConfig() {
  File f = LittleFS.open("/cfg.json", "r");
  if (!f) return;
  JsonDocument d;
  if (deserializeJson(d, f)) { f.close(); Serial.println(F("[저장] cfg 읽기 실패 — 처음 상태로 시작")); return; }
  f.close();
  cfg.ssid = d["ssid"] | ""; cfg.pass = d["pass"] | ""; cfg.pubUrl = d["pub"] | ""; cfg.lanUrl = d["lan"] | "";
  cfg.claim = d["claim"] | ""; cfg.apPass = d["ap"] | ""; cfg.token = d["token"] | "";
  cfg.storeId = d["sid"] | ""; cfg.storeName = d["sname"] | ""; cfg.lat = d["lat"] | 0.0; cfg.lon = d["lon"] | 0.0;
}
void saveState() {
  JsonDocument d;
  d["total"] = st.total; d["used"] = st.used; d["seq"] = st.seq; d["turn"] = st.turnaway;
  File f = LittleFS.open("/state.tmp", "w");
  if (!f) return;
  serializeJson(d, f); f.close();
  LittleFS.remove("/state.json"); LittleFS.rename("/state.tmp", "/state.json");
  stateDirty = false;
}
void loadState() {
  File f = LittleFS.open("/state.json", "r");
  if (!f) return;
  JsonDocument d;
  if (!deserializeJson(d, f)) {
    st.total = d["total"] | 0; st.used = d["used"] | 0; st.seq = d["seq"] | 0; st.turnaway = d["turn"] | 0;
  }
  f.close();
}
void markState() { stateDirty = true; stateDirtyAt = millis(); }   // 플래시는 2초 모아서 쓴다

// ======================================================================
// 키패드: 5ms마다 타이머로 읽는다(허브에 보내는 동안 누른 키도 놓치지 않게)
// 쉬는 열은 입력(떠 있음)으로 둬서 같은 행 두 키를 함께 눌러도 출력끼리 부딪히지 않는다.
// ======================================================================
const uint8_t rowPins[4] = ROW_PINS;
const uint8_t colPins[3] = COL_PINS;
const char keymap[4][3] = KEYMAP;
Ticker scanTicker;
volatile uint16_t kStable = 0, kCand = 0; volatile uint32_t kCandAt = 0;
struct KeyEv { uint16_t mask; uint32_t t; };
volatile KeyEv kq[32]; volatile uint8_t kqHead = 0, kqTail = 0;

void scanKeys() {
  uint16_t m = 0;
  for (uint8_t c = 0; c < 3; c++) {
    pinMode(colPins[c], OUTPUT); digitalWrite(colPins[c], LOW);
    delayMicroseconds(10);
    for (uint8_t r = 0; r < 4; r++) if (digitalRead(rowPins[r]) == LOW) m |= 1 << (r * 3 + c);
    pinMode(colPins[c], INPUT);
  }
  uint32_t now = millis();
  if (m != kCand) { kCand = m; kCandAt = now; return; }
  if (m != kStable && now - kCandAt >= 25) {
    kStable = m;
    uint8_t nt = (kqTail + 1) % 32;
    if (nt != kqHead) { kq[kqTail].mask = m; kq[kqTail].t = now; kqTail = nt; }
  }
}
int keyIndex(char k) {
  for (int r = 0; r < 4; r++) for (int c = 0; c < 3; c++) if (keymap[r][c] == k) return r * 3 + c;
  return -1;
}
uint16_t keyBit(char k) { int i = keyIndex(k); return i < 0 ? 0 : (1 << i); }

uint16_t kMask = 0;              // 처리한 마지막 눌림 상태
uint32_t kDownAt[12];
uint16_t kConsumed = 0;           // 길게 누름·동시 누름으로 이미 쓴 키(뗄 때 짧은 누름으로 치지 않음)
uint32_t comboAt = 0;

void onShortKey(char k);
void onLongKey(char k);
void factoryReset();

void keyLoop() {
  while (kqHead != kqTail) {
    noInterrupts(); KeyEv e; e.mask = kq[kqHead].mask; e.t = kq[kqHead].t; kqHead = (kqHead + 1) % 32; interrupts();
    uint16_t down = e.mask & ~kMask, up = kMask & ~e.mask;
    for (int i = 0; i < 12; i++) {
      char k = keymap[i / 3][i % 3];
      if (down & (1 << i)) {
        kDownAt[i] = e.t; kConsumed &= ~(1 << i);
        Serial.printf("key r%d c%d '%c'\n", i / 3 + 1, i % 3 + 1, k);
        if (mode == M_TABLESET) { kConsumed |= 1 << i; onShortKey(k); }   // 설정 화면은 누르는 순간 반응
      }
      if ((up & (1 << i)) && !(kConsumed & (1 << i)) && mode != M_TABLESET) onShortKey(k);
    }
    kMask = e.mask;
  }
  // 길게 누름·동시 누름
  uint32_t now = millis();
  uint16_t pm = keyBit(KEY_PLUS), mm = keyBit(KEY_MINUS), tm = keyBit(KEY_TURN);
  if ((kMask & pm) && (kMask & mm)) {
    if (!comboAt) comboAt = now;
    kConsumed |= pm | mm;
    if (now - comboAt >= FACTORY_RESET_MS) { comboAt = 0; factoryReset(); }
    return;
  }
  comboAt = 0;
  if (mode != M_TABLESET) {
    for (uint16_t b : {mm, tm}) {
      int i = __builtin_ctz(b ? b : 1);
      if (b && (kMask & b) && !(kConsumed & b) && now - kDownAt[i] >= LONG_PRESS_MS) {
        kConsumed |= b;
        onLongKey(keymap[i / 3][i % 3]);
      }
    }
  }
}

// ======================================================================
// 화면 그리기
// ======================================================================
// 주의: QRCode 라이브러리는 글자 수가 버전 용량을 넘어도 검사하지 않고 메모리를 덮어쓴다.
// 그래서 버전은 반드시 용량표(오류 정정 L)로 먼저 고른다.
bool qrAlnum(const String &s) {
  for (char c : s)
    if (!(isdigit((unsigned char)c) || (c >= 'A' && c <= 'Z') || (c && strchr(" $%*+-./:", c)))) return false;
  return true;
}
uint8_t qrVersion(const String &s) {
  static const uint16_t capByte[6] = {17, 32, 53, 78, 106, 134};
  static const uint16_t capAlnum[6] = {25, 47, 77, 114, 154, 195};
  bool a = qrAlnum(s);
  for (uint8_t i = 0; i < 6; i++) if (s.length() <= (a ? capAlnum[i] : capByte[i])) return i + 1;
  return 0;
}
void drawQR(const String &text, int x0, int y0, int maxPx) {
  uint8_t ver = qrVersion(text);
  if (!ver) { oled.setFont(u8g2_font_6x10_tf); oled.drawStr(x0, y0 + 30, "URL too long"); return; }
  QRCode qr;
  std::unique_ptr<uint8_t[]> buf(new uint8_t[qrcode_getBufferSize(ver)]);
  if (qrcode_initText(&qr, buf.get(), ver, ECC_LOW, text.c_str()) != 0) return;
  int scale = (qr.size * 2 + 4 <= maxPx) ? 2 : 1;            // 29칸(버전 3)까지는 2배로: 찍기 쉬움
  int px = qr.size * scale;
  int ox = x0 + (maxPx - px) / 2, oy = y0 + (maxPx - px) / 2;
  oled.setDrawColor(1); oled.drawBox(x0, y0, maxPx, maxPx);   // 흰 바탕(조용한 여백 포함)
  oled.setDrawColor(0);
  for (uint8_t y = 0; y < qr.size; y++)
    for (uint8_t x = 0; x < qr.size; x++)
      if (qrcode_getModule(&qr, x, y)) oled.drawBox(ox + x * scale, oy + y * scale, scale, scale);
  oled.setDrawColor(1);
}
String qrFriendly(const String &url) {
  // "https://host/S/CODE"를 대문자로 바꾸면 QR 영숫자 모드로 들어가 작은 QR(29칸)에 담긴다.
  // 경로가 /S/(대문자 코드)일 때만 바꾼다(허브가 /S/ 경로를 받음).
  int p = url.indexOf("/S/");
  if (p < 0) return url;
  String u = url; u.toUpperCase();
  return u;
}
void drawLines(int x, int y, const char *a, const String &b = "", const String &c = "", const String &d = "") {
  oled.setFont(u8g2_font_6x10_tf);
  oled.drawStr(x, y, a);
  if (b.length()) oled.drawStr(x, y + 12, b.c_str());
  if (c.length()) oled.drawStr(x, y + 24, c.c_str());
  if (d.length()) oled.drawStr(x, y + 36, d.c_str());
}
void render() {
  if (!hasOled) return;
  if (toastUntil && millis() > toastUntil) { toastUntil = 0; toast = ""; screenDirty = true; }
  if (!screenDirty) return;
  screenDirty = false;
  oled.clearBuffer();
  Mode view = (portalOn && (mode == M_PORTAL || mode == M_CONNECT)) ? M_PORTAL : mode;
  switch (view) {
    case M_PORTAL: {
      bool phone = WiFi.softAPgetStationNum() > 0;
      if (!phone) {
        drawQR("WIFI:T:WPA;S:" + apSsid + ";P:" + cfg.apPass + ";;", 0, 0, 64);
        drawLines(68, 10, "1/3 WI-FI", "Scan QR", "to join", apSsid.substring(11));
        oled.setFont(u8g2_font_5x7_tf); oled.drawStr(68, 62, ("PW " + cfg.apPass).c_str());
      } else {
        drawQR("HTTP://192.168.4.1", 0, 0, 64);
        drawLines(68, 10, "2/3 SETUP", "Scan QR", "or open", "192.168.4.1");
      }
      if (wifiFailed) { oled.setFont(u8g2_font_5x7_tf); oled.drawStr(68, 54, "WIFI FAILED"); }
      break;
    }
    case M_CONNECT:
      drawLines(0, 12, "CONNECTING WI-FI", cfg.ssid.substring(0, 21), "", portalOn ? "Setup AP is on" : "");
      break;
    case M_PAIR:
      if (setupUrl.length()) {
        drawQR(qrFriendly(setupUrl), 0, 0, 64);
        drawLines(68, 10, "3/3 STORE", "Scan QR", "to set up", helloOk ? "" : "...");
      } else {
        drawLines(0, 12, "CONNECTING HUB", online ? "" : "Hub not reachable", "Check server URL", "*+# 5s = reset");
      }
      break;
    case M_RUN: {
      int fr = max(0, st.total - st.used);
      oled.setFont(u8g2_font_6x10_tf); oled.drawStr(0, 9, "FREE");
      oled.setFont(u8g2_font_logisoso32_tn);
      oled.drawStr(0, 48, String(fr).c_str());
      oled.setFont(u8g2_font_6x10_tf);
      oled.drawStr(70, 12, ("USED " + String(st.used)).c_str());
      oled.drawStr(70, 24, ("TOTAL " + String(st.total)).c_str());
      oled.drawStr(70, 36, ("COMING " + String(incoming)).c_str());
      oled.drawStr(70, 48, waveOn ? "EVENT ON" : "");
      oled.drawStr(0, 63, !online ? "OFFLINE" : (reportPending ? "SENDING" : "ONLINE"));
      if (toast.length()) { oled.drawStr(70, 63, toast.c_str()); }
      break;
    }
    case M_TABLESET:
      oled.setFont(u8g2_font_6x10_tf);
      oled.drawStr(0, 10, tsStep == 0 ? "TOTAL TABLES?" : "USED NOW?");
      oled.setFont(u8g2_font_logisoso32_tn);
      oled.drawStr(0, 48, tsBuf.length() ? tsBuf.c_str() : "0");
      oled.setFont(u8g2_font_6x10_tf);
      oled.drawStr(0, 63, "#=OK  *=DEL/CANCEL");
      break;
  }
  oled.sendBuffer();
}

// ======================================================================
// HTTP
// ======================================================================
String lastBase;
int httpRaw(const String &base, const char *method, const String &path, const String &body,
            const char *ctype, bool auth, String &resp) {
  if (!base.length() || WiFi.status() != WL_CONNECTED) return -1;
  bool https = base.startsWith("https://");
  std::unique_ptr<BearSSL::WiFiClientSecure> tls;
  WiFiClient plain;
  HTTPClient http;
  http.setReuse(false);
  http.setTimeout(https ? 8000 : 2500);
  bool ok;
  if (https) {
    tls.reset(new BearSSL::WiFiClientSecure);
    tls->setInsecure();                          // 해커톤 시제품: 인증서 확인 생략(주소가 바뀌는 임시 터널 대응)
    ok = http.begin(*tls, base + path);
  } else {
    ok = http.begin(plain, base + path);
  }
  if (!ok) return -1;
  if (auth) http.addHeader("X-Device-Token", cfg.token);
  if (ctype) http.addHeader("Content-Type", ctype);
  int code = strcmp(method, "POST") == 0 ? http.POST(body) : http.GET();
  if (code > 0) resp = http.getString();
  http.end();
  return code;
}
// 같은 망 주소를 먼저, 안 되면 공개 주소(같은 망 실패 후 60초는 바로 공개 주소)
int hubCall(const char *method, const String &path, const String &body, const char *ctype, bool auth, String &resp) {
  int code = -1;
  if (cfg.lanUrl.length() && millis() > lanFailUntil) {
    code = httpRaw(cfg.lanUrl, method, path, body, ctype, auth, resp);
    if (code > 0) { lastBase = cfg.lanUrl; return code; }
    lanFailUntil = millis() + 60000;
  }
  code = httpRaw(cfg.pubUrl, method, path, body, ctype, auth, resp);
  if (code > 0) lastBase = cfg.pubUrl;
  return code;
}
// 허브가 알려 준 공개 주소가 바뀌었으면 저장(임시 터널은 켤 때마다 주소가 바뀜)
void adoptPublicBase(JsonDocument &d) {
  const char *pb = d["public_base"] | "";
  String p = trimSlash(pb);
  if (p.startsWith("https://") && p != cfg.pubUrl) {
    Serial.printf("[허브] 공개 주소 바뀜: %s → %s\n", cfg.pubUrl.c_str(), p.c_str());
    cfg.pubUrl = p; saveConfig();
  }
}

// ======================================================================
// 1) 설정용 Wi-Fi(휴대폰으로 가게 Wi-Fi 넣기)
// ======================================================================
const char PAGE_HEAD[] PROGMEM = R"HTML(<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AFTERLIGHT 단말 설정</title>
<style>body{font-family:sans-serif;max-width:420px;margin:24px auto;padding:0 16px;color:#222}
h1{font-size:20px}label{display:block;margin:14px 0 4px;font-size:14px}
input,select{width:100%;padding:10px;font-size:16px;box-sizing:border-box;border:1px solid #bbb;border-radius:8px}
button{width:100%;margin-top:20px;padding:12px;font-size:16px;border:0;border-radius:8px;background:#222;color:#fff}
.s{font-size:13px;color:#666}.box{padding:12px;border-radius:8px;background:#f2f2f2;margin-top:16px}</style></head><body>)HTML";

void handleRoot() {
  String h = FPSTR(PAGE_HEAD);
  h += F("<h1>AFTERLIGHT 가게 단말</h1><p class='s'>1단계: 가게 Wi-Fi 연결 (2.4GHz만 됩니다)</p>");
  h += "<p class='s'>단말 번호: <b>" + deviceId + "</b></p>";
  if (portalMsg.length()) h += "<div class='box'>" + htmlEsc(portalMsg) + "</div>";
  h += F("<form method='post' action='/save'><label>Wi-Fi 이름</label><select name='ssid' id='ss' onchange=\"document.getElementById('sm').value=this.value\">");
  int n = WiFi.scanComplete();
  if (n > 0) {
    for (int i = 0; i < n && i < 20; i++) {
      String s = WiFi.SSID(i);
      if (!s.length()) continue;
      h += "<option value='" + htmlEsc(s) + "'" + (s == cfg.ssid ? " selected" : "") + ">" + htmlEsc(s) +
           " (" + String(WiFi.RSSI(i)) + "dBm)</option>";
    }
  }
  h += F("<option value=''>직접 입력</option></select>");
  h += "<input name='ssid2' id='sm' placeholder='목록에 없으면 직접 입력' value='" + htmlEsc(cfg.ssid) + "'>";
  h += F("<label>Wi-Fi 비밀번호</label><input name='pass' type='password' autocomplete='off'>");
  h += F("<label>허브 공개 주소 (https://...)</label>");
  h += "<input name='pub' value='" + htmlEsc(cfg.pubUrl) + "' placeholder='https://afterlight.example.com'>";
  h += F("<label>허브 같은 망 주소 (선택, 예: http://192.168.0.10:8000)</label>");
  h += "<input name='lan' value='" + htmlEsc(cfg.lanUrl) + "'>";
  h += F("<button>저장하고 연결</button></form><p class='s'><a href='/rescan'>Wi-Fi 목록 다시 찾기</a></p></body></html>");
  web.send(200, "text/html; charset=utf-8", h);
}
void handleRescan() { WiFi.scanNetworks(true); web.sendHeader("Location", "/"); web.send(302, "text/plain", ""); }
void handleSave() {
  String s = web.arg("ssid2"); s.trim();
  if (!s.length()) { s = web.arg("ssid"); s.trim(); }
  String pub = trimSlash(web.arg("pub")), lan = trimSlash(web.arg("lan"));
  if (!s.length()) { portalMsg = "Wi-Fi 이름을 넣어 주세요"; handleRoot(); return; }
  if (pub.length() && !pub.startsWith("https://") && !pub.startsWith("http://")) pub = "https://" + pub;
  if (lan.length() && !lan.startsWith("http")) lan = "http://" + lan;
  if (!pub.length() && !lan.length()) { portalMsg = "허브 주소를 하나는 넣어 주세요"; handleRoot(); return; }
  cfg.ssid = s; cfg.pass = web.arg("pass"); cfg.pubUrl = pub; cfg.lanUrl = lan;
  saveConfig();
  String h = FPSTR(PAGE_HEAD);
  h += F("<h1>연결 중...</h1><div class='box' id='m'>가게 Wi-Fi에 연결하고 있습니다.</div>"
         "<script>setInterval(()=>fetch('/status').then(r=>r.json()).then(j=>{document.getElementById('m').innerText=j.msg;"
         "}).catch(()=>{document.getElementById('m').innerText='연결되면 이 Wi-Fi가 꺼집니다. 휴대폰을 원래 인터넷으로 돌리고 단말 화면의 새 QR을 찍으세요.'}),2000)</script></body></html>");
  web.send(200, "text/html; charset=utf-8", h);
  portalMsg = "연결 중: " + s;
  WiFi.disconnect(false);
  WiFi.begin(cfg.ssid.c_str(), cfg.pass.c_str());
  mode = M_CONNECT; connectStart = millis(); screenDirty = true;
}
void handleStatus() {
  String msg;
  if (WiFi.status() == WL_CONNECTED) msg = "연결됨 (" + WiFi.localIP().toString() + "). 잠시 뒤 이 Wi-Fi가 꺼집니다. 단말 화면의 새 QR을 찍으세요.";
  else if (mode == M_CONNECT) msg = "가게 Wi-Fi에 연결하는 중...";
  else msg = portalMsg.length() ? portalMsg : "대기 중";
  JsonDocument d; d["msg"] = msg; d["connected"] = WiFi.status() == WL_CONNECTED;
  String o; serializeJson(d, o);
  web.send(200, "application/json", o);
}
void handleCaptive() {   // 휴대폰이 인터넷 확인할 때 설정 화면으로 보낸다
  web.sendHeader("Location", "http://192.168.4.1/");
  web.send(302, "text/plain", "");
}
void startPortal() {
  if (portalOn) return;
  WiFi.mode(WIFI_AP_STA);
  WiFi.softAPConfig(IPAddress(192, 168, 4, 1), IPAddress(192, 168, 4, 1), IPAddress(255, 255, 255, 0));
  WiFi.softAP(apSsid.c_str(), cfg.apPass.c_str());
  dns.setErrorReplyCode(DNSReplyCode::NoError);
  dns.start(53, "*", IPAddress(192, 168, 4, 1));
  web.on("/", handleRoot);
  web.on("/save", HTTP_POST, handleSave);
  web.on("/status", handleStatus);
  web.on("/rescan", handleRescan);
  for (const char *p : {"/generate_204", "/gen_204", "/hotspot-detect.html", "/ncsi.txt", "/connecttest.txt",
                        "/fwlink", "/redirect", "/success.txt", "/canonical.html"})
    web.on(p, handleCaptive);
  web.onNotFound(handleCaptive);
  web.begin();
  WiFi.scanNetworks(true);
  portalOn = true;
  Serial.printf("[설정 Wi-Fi] 이름 %s  비밀번호 %s  → http://192.168.4.1\n", apSsid.c_str(), cfg.apPass.c_str());
  screenDirty = true;
}
void stopPortal() {
  if (!portalOn) return;
  web.stop(); dns.stop();
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_STA);
  portalOn = false;
  Serial.println(F("[설정 Wi-Fi] 끔"));
}

// ======================================================================
// 2) 허브 연결(QR 설정)
// ======================================================================
void hello() {
  JsonDocument d;
  d["device_id"] = deviceId; d["claim"] = cfg.claim; d["fw"] = FW_VERSION; d["display"] = hasOled;
  String body, resp; serializeJson(d, body);
  int code = hubCall("POST", "/api/device/hello", body, "application/json", false, resp);
  online = code > 0;
  Serial.printf("[연결] hello %d %s\n", code, resp.c_str());
  if (code != 200) return;
  JsonDocument r;
  if (deserializeJson(r, resp)) return;
  adoptPublicBase(r);
  String prev = setupUrl;
  setupUrl = (const char *)(r["setup_url"] | "");
  helloOk = setupUrl.length() > 0;
  if (helloOk && setupUrl != prev) {
    Serial.println(F("=================================================="));
    Serial.printf("[연결] 휴대폰으로 이 주소를 여세요: %s\n", setupUrl.c_str());
    Serial.println(F("=================================================="));
  }
  screenDirty = true;
}
bool applyConfig(JsonDocument &r, bool first) {
  if (first) {
    const char *tok = r["device_token"] | "";
    if (!strlen(tok)) return false;
    cfg.token = tok;
  }
  cfg.storeId = (const char *)(r["store_id"] | cfg.storeId.c_str());
  cfg.storeName = (const char *)(r["store_name"] | cfg.storeName.c_str());
  cfg.lat = r["lat"] | cfg.lat; cfg.lon = r["lon"] | cfg.lon;
  adoptPublicBase(r);
  saveConfig();
  if (first) {
    int t = r["total"] | 0, u = r["used"] | 0;
    if (t > 0) { st.total = t; st.used = constrain(u, 0, t); }
    st.seq = 0;                                  // 새 토큰 = 허브의 seq 기록도 새로 시작
    saveState();
  }
  return true;
}
void pairLoop() {
  uint32_t now = millis();
  if (!helloOk) {
    if (now - lastHello > 5000 || !lastHello) { lastHello = now; hello(); }
    return;
  }
  // 설정을 기다리는 동안 1분마다 다시 인사: 허브의 https 설정 주소(임시 터널)가 늦게 생기거나 바뀌면 QR을 바꾼다
  if (now - lastHello > 60000) { lastHello = now; hello(); return; }
  if (now - lastPair < PAIR_POLL_MS) return;
  lastPair = now;
  String resp;
  int code = hubCall("GET", "/api/device/config?device_id=" + urlEnc(deviceId) + "&claim=" + urlEnc(cfg.claim),
                     "", nullptr, false, resp);
  online = code > 0;
  if (code == 202) return;                                  // 아직 휴대폰에서 설정 중
  if (code == 404 || code == 410) { helloOk = false; return; }   // 허브가 모름/만료 → 다시 인사
  if (code != 200) return;
  JsonDocument r;
  if (deserializeJson(r, resp)) return;
  if (!applyConfig(r, true)) return;
  Serial.printf("[연결] 완료: 가게 %s (%s) 위치 %.6f,%.6f 테이블 %d/%d\n", cfg.storeId.c_str(),
                cfg.storeName.c_str(), cfg.lat, cfg.lon, st.used, st.total);
  mode = M_RUN; showToast("PAIRED", 2000);
  queueReport("paired");
}

// ======================================================================
// 3) 평소: 값 보내기(CSV) · 허브 값 맞추기
// ======================================================================
String pendingEvent = "change";
void queueReport(const char *event) {
  st.seq++;
  pendingEvent = event;
  reportPending = true; lastChange = millis(); nextTry = 0; backoff = 2000;
  markState(); screenDirty = true;
}
// CSV 한 줄(머리줄 없음). 허브가 받은 시각을 앞에 붙여 파일에 쌓는다.
// device_id,store_id,seq,event,used,total,free,turnaway,lat,lon,rssi,uptime_s,fw
String csvLine() {
  char la[16], lo[16];
  dtostrf(cfg.lat, 1, 6, la); dtostrf(cfg.lon, 1, 6, lo);
  String s;
  s.reserve(160);
  s += deviceId; s += ','; s += cfg.storeId; s += ','; s += String(st.seq); s += ','; s += pendingEvent; s += ',';
  s += String(st.used); s += ','; s += String(st.total); s += ','; s += String(max(0, st.total - st.used)); s += ',';
  s += String(st.turnaway); s += ','; s += la; s += ','; s += lo; s += ',';
  s += String(WiFi.RSSI()); s += ','; s += String(millis() / 1000); s += ','; s += FW_VERSION;
  return s;
}
void adoptHubState(JsonDocument &r) {
  incoming = r["incoming"] | incoming;
  waveOn = r["wave_on"] | waveOn;
  adoptPublicBase(r);
}
void unpair(const char *why) {
  Serial.printf("[연결] 토큰이 더 이상 맞지 않음(%s) → QR 설정 다시\n", why);
  cfg.token = ""; saveConfig();
  helloOk = false; setupUrl = ""; mode = M_PAIR; authFails = 0; screenDirty = true;
}
void sendLoop() {
  if (!reportPending || WiFi.status() != WL_CONNECTED) return;
  uint32_t now = millis();
  if (now - lastChange < SEND_SETTLE_MS) return;          // 연달아 누르면 마지막 값만
  if (nextTry && (int32_t)(now - nextTry) < 0) return;
  uint32_t sentSeq = st.seq;
  String body = csvLine(), resp;
  int code = hubCall("POST", "/api/device/report", body, "text/csv", true, resp);
  Serial.printf("[보냄] %s → %d %s\n", body.c_str(), code, resp.c_str());
  if (code == 200) {
    online = true; authFails = 0;
    if (st.seq == sentSeq) reportPending = false;          // 보내는 동안 또 눌렀으면 그 값을 다시 보낸다
    JsonDocument r;
    if (!deserializeJson(r, resp)) adoptHubState(r);
    backoff = 2000; nextTry = 0; screenDirty = true;
    return;
  }
  online = code > 0 && code != 401;
  if (code == 401 && ++authFails >= 3) { unpair("401"); return; }
  if (code == 409 || code == 422) {                        // 허브가 받을 수 없는 값: 허브 값으로 다시 맞춘다
    reportPending = false; lastStatePoll = 0; showToast("REJECTED");
    return;
  }
  nextTry = now + backoff; backoff = min<uint32_t>(backoff * 2, 30000);
  screenDirty = true;
}
void stateLoop() {
  uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) { if (online) { online = false; screenDirty = true; } return; }
  if (lastStatePoll && now - lastStatePoll < STATE_POLL_MS) return;
  lastStatePoll = now;
  String resp;
  int code = hubCall("GET", "/api/device/state?device_id=" + urlEnc(deviceId), "", nullptr, true, resp);
  bool was = online;
  online = code == 200;
  if (code == 401 && ++authFails >= 3) { unpair("401"); return; }
  if (code == 200) {
    authFails = 0;
    JsonDocument r;
    if (deserializeJson(r, resp)) return;
    adoptHubState(r);
    // 단말에 안 보낸 값이 없을 때만 허브 값을 따른다(웹·사장님 화면에서 바꾼 값 반영)
    if (!reportPending && mode == M_RUN && !r["total"].isNull()) {
      int t = r["total"] | st.total, u = r["used"] | st.used;
      if (t > 0 && (t != st.total || u != st.used)) {
        Serial.printf("[맞춤] 허브 값 반영 %d/%d → %d/%d\n", st.used, st.total, u, t);
        st.total = t; st.used = constrain(u, 0, t); markState(); showToast("SYNCED");
      }
    }
  }
  if (was != online) screenDirty = true;
  screenDirty = true;
}
void configLoop() {   // 가게 코드·위치가 웹에서 바뀌었으면 받는다(초기 설정 다시 받기)
  uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED || (lastConfigPoll && now - lastConfigPoll < CONFIG_POLL_MS)) return;
  lastConfigPoll = now;
  String resp;
  int code = hubCall("GET", "/api/device/config?device_id=" + urlEnc(deviceId), "", nullptr, true, resp);
  if (code == 200) { JsonDocument r; if (!deserializeJson(r, resp)) applyConfig(r, false); }
}

// ======================================================================
// 키 동작
// ======================================================================
void onShortKey(char k) {
  if (mode == M_TABLESET) {
    if (k >= '0' && k <= '9') { if (tsBuf.length() < 3) tsBuf += k; }
    else if (k == '*') {
      if (tsBuf.length()) tsBuf.remove(tsBuf.length() - 1);
      else { mode = M_RUN; showToast("CANCEL"); }
    } else if (k == '#') {
      int v = tsBuf.toInt();
      if (tsStep == 0) {
        if (v < 1 || v > 500) { showToast("1~500"); tsBuf = ""; }
        else { st.total = v; tsStep = 1; tsBuf = String(min(st.used, v)); }
      } else {
        if (v > st.total) { showToast("> TOTAL"); tsBuf = ""; }
        else { st.used = v; mode = M_RUN; queueReport("set"); showToast("SAVED"); }
      }
    }
    screenDirty = true;
    return;
  }
  if (mode != M_RUN) return;
  if (k == KEY_PLUS) {
    if (st.total <= 0) { showToast("SET TOTAL"); return; }
    if (st.used >= st.total) { showToast("FULL"); return; }
    st.used++; queueReport("in"); showToast("+1");
  } else if (k == KEY_MINUS) {
    if (st.used <= 0) { showToast("EMPTY"); return; }
    st.used--; queueReport("out"); showToast("-1");
  } else if (k == KEY_TURN) {
    st.turnaway++; queueReport("turnaway"); showToast("TURNED");
  }
}
void onLongKey(char k) {
  if (mode != M_RUN) return;
  if (k == KEY_TURN) {
    mode = M_TABLESET; tsStep = 0; tsBuf = st.total > 0 ? String(st.total) : ""; screenDirty = true;
  } else if (k == KEY_MINUS) {
    st.used = 0; queueReport("reset"); showToast("RESET 0");
  }
}
void factoryReset() {
  Serial.println(F("[초기화] 공장 초기화: Wi-Fi·연결 정보·값을 지우고 다시 시작"));
  if (hasOled) { oled.clearBuffer(); drawLines(0, 20, "FACTORY RESET", "Restarting..."); oled.sendBuffer(); }
  LittleFS.remove("/cfg.json"); LittleFS.remove("/state.json");
  delay(800);
  ESP.restart();
}

// ======================================================================
// Wi-Fi 연결 관리
// ======================================================================
void wifiLoop() {
  uint32_t now = millis();
  if (mode == M_PORTAL) return;
  bool up = WiFi.status() == WL_CONNECTED;
  if (mode == M_CONNECT) {
    if (up) {
      connectedAt = now;
      Serial.printf("[Wi-Fi] 연결됨 %s IP %s RSSI %d\n", cfg.ssid.c_str(), WiFi.localIP().toString().c_str(), WiFi.RSSI());
      portalMsg = ""; wifiFailed = false;
      mode = cfg.token.length() ? M_RUN : M_PAIR;
      lastStatePoll = 0; lastConfigPoll = 0; helloOk = false; lastHello = 0;
      if (cfg.token.length() && st.seq > 0) reportPending = true;   // 꺼지기 전에 못 보낸 값이 있으면 다시
      screenDirty = true;
    } else if (now - connectStart > 30000 && !portalOn) {
      Serial.println(F("[Wi-Fi] 30초 동안 연결 안 됨 → 설정 Wi-Fi를 켬(계속 연결도 시도)"));
      portalMsg = "가게 Wi-Fi 연결 실패. 이름·비밀번호를 확인하세요";
      wifiFailed = true;
      startPortal();
    }
    return;
  }
  // 연결된 뒤 설정 Wi-Fi는 20초 뒤 끈다(휴대폰이 결과를 볼 시간)
  if (portalOn && up && connectedAt && now - connectedAt > 20000) stopPortal();
  if (!up && (mode == M_RUN || mode == M_PAIR)) {
    if (online) { online = false; screenDirty = true; }   // 자동 재연결(setAutoReconnect)
  }
}

// ======================================================================
void setup() {
  Serial.begin(115200);
  delay(50);
  Serial.println(F("\n[AFTERLIGHT] 가게 단말 시작 " FW_VERSION));
  for (uint8_t r = 0; r < 4; r++) pinMode(rowPins[r], INPUT_PULLUP);
  for (uint8_t c = 0; c < 3; c++) pinMode(colPins[c], INPUT);

  char id[16]; snprintf(id, sizeof(id), "%06x", ESP.getChipId());
  deviceId = String("esp8266-") + id;
  apSsid = String("AFTERLIGHT-") + String(id).substring(2);
  apSsid.toUpperCase();

  Wire.begin(4, 5);
  for (uint8_t a : {0x3C, 0x3D}) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) { hasOled = true; oled.setI2CAddress(a * 2); break; }
  }
  if (hasOled) { oled.begin(); oled.clearBuffer(); drawLines(0, 20, "AFTERLIGHT", deviceId); oled.sendBuffer(); }
  Serial.printf("[화면] OLED %s\n", hasOled ? "있음" : "없음(시리얼에 설정 주소가 나옴)");

  if (!LittleFS.begin()) { Serial.println(F("[저장] LittleFS 포맷")); LittleFS.format(); LittleFS.begin(); }
  loadConfig(); loadState();
  bool changed = false;
  if (cfg.claim.length() < 10) { cfg.claim = randomStr(12, "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"); changed = true; }
  if (cfg.apPass.length() < 8) { cfg.apPass = randomStr(8, "0123456789"); changed = true; }
  if (!cfg.pubUrl.length() && strlen(DEFAULT_PUBLIC_URL)) { cfg.pubUrl = trimSlash(DEFAULT_PUBLIC_URL); changed = true; }
  if (!cfg.lanUrl.length() && strlen(DEFAULT_LAN_URL)) { cfg.lanUrl = trimSlash(DEFAULT_LAN_URL); changed = true; }
  if (changed) saveConfig();
  Serial.printf("[단말] id %s  가게 %s  토큰 %s  값 %d/%d seq %u\n", deviceId.c_str(), cfg.storeId.c_str(),
                cfg.token.length() ? "있음" : "없음", st.used, st.total, st.seq);

  WiFi.persistent(false);                 // Wi-Fi 정보는 우리 파일에만(플래시 마모 방지)
  WiFi.setAutoReconnect(true);
  if (!cfg.ssid.length()) {
    mode = M_PORTAL;
    startPortal();
  } else {
    WiFi.mode(WIFI_STA);
    WiFi.begin(cfg.ssid.c_str(), cfg.pass.c_str());
    mode = M_CONNECT; connectStart = millis();
  }
  scanTicker.attach_ms(5, scanKeys);
}

void loop() {
  if (portalOn) { dns.processNextRequest(); web.handleClient(); }
  keyLoop();
  wifiLoop();
  if (WiFi.status() == WL_CONNECTED) {
    if (mode == M_PAIR) pairLoop();
    if (mode == M_RUN || mode == M_TABLESET) { sendLoop(); stateLoop(); configLoop(); }
  }
  keyLoop();
  if (stateDirty && millis() - stateDirtyAt > 2000) saveState();
  if (mode == M_PORTAL) {   // 휴대폰이 붙으면 QR을 설정 주소로 바꾼다
    static uint8_t lastSta = 255;
    uint8_t n = WiFi.softAPgetStationNum();
    if (n != lastSta) { lastSta = n; screenDirty = true; }
  }
  render();
  delay(2);
}
