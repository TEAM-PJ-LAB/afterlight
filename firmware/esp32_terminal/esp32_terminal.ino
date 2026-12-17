// AFTERLIGHT 가게 단말: +/− 버튼으로 사용 중 테이블을 허브에 보낸다. (PRD '가게 단말 동작 규칙')
// 보드: ESP32 Dev Module (Arduino core for ESP32). 추가 라이브러리 없음.
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include "config.h"
#ifndef HUB_IP
#define HUB_IP ""                      // 예전 config.h에는 없다: 비우면 mDNS(afterlight.local)로 찾는다
#endif

struct Press { int8_t delta; uint32_t seq; };
static Press q[32];                    // 못 보낸 누름(최대 32개, 순서대로)
static uint8_t qHead = 0, qLen = 0;
static uint32_t lastSeq = 0, lastTry = 0, lastPoll = 0, lastResolve = 0;
static bool failing = false, online = false, authBad = false;
static IPAddress hubIp;
static Preferences prefs;

// ---------- LED: 1번 = 반영, 3번 = 실패, 1초 간격 = 연결 끊김 ----------
static uint8_t blinkLeft = 0; static uint32_t blinkAt = 0; static bool ledOn = false;
void blink(uint8_t n) { blinkLeft = n * 2; blinkAt = 0; }
void ledLoop() {
  uint32_t now = millis();
  if (blinkLeft) {
    if (now - blinkAt >= 150) { ledOn = !ledOn; digitalWrite(PIN_LED, ledOn); blinkAt = now; blinkLeft--; }
    return;
  }
  // 토큰이 틀림(401): 빠르게 계속 깜빡(설정 오류). 연결 끊김: 1초 간격. 정상: 꺼짐
  bool want = authBad ? ((now / 120) % 2) : (online ? false : ((now / 1000) % 2));
  if (want != ledOn) { ledOn = want; digitalWrite(PIN_LED, ledOn); }
}

// ---------- 버튼(50ms 떨림 방지) ----------
struct Btn { uint8_t pin; int8_t delta; bool last; uint32_t at; };
static Btn btns[2] = {{PIN_PLUS, 1, true, 0}, {PIN_MINUS, -1, true, 0}};
// 못 보낸 누름을 플래시에 둔다: 전원이 꺼졌다 켜져도 이어서 보낸다
void saveQueue() {
  prefs.putBytes("q", q, sizeof(q));
  prefs.putUChar("qh", qHead);
  prefs.putUChar("ql", qLen);
}
void loadQueue() {
  if (prefs.getBytesLength("q") == sizeof(q)) {
    prefs.getBytes("q", q, sizeof(q));
    qHead = prefs.getUChar("qh", 0) % 32;
    qLen = prefs.getUChar("ql", 0);
    if (qLen > 32) qLen = 0;
  }
}
void press(int8_t d) {
  if (qLen == 32) { blink(3); return; }
  lastSeq++;
  prefs.putUInt("seq", lastSeq);                       // 보내기 전에 저장: 전원이 꺼져도 이어 간다
  q[(qHead + qLen) % 32] = {d, lastSeq}; qLen++;
  saveQueue();
  lastTry = 0;                                         // 바로 보낸다
}
void buttonLoop() {
  for (auto &b : btns) {
    bool v = digitalRead(b.pin);
    if (v != b.last && millis() - b.at > 50) { b.at = millis(); b.last = v; if (!v) press(b.delta); }
  }
}

// ---------- HTTP ----------
String localBase() {
  if (strlen(HUB_IP) > 0) return String("http://") + HUB_IP + ":" + HUB_PORT;   // 라우터에서 고정한 허브 주소(가장 확실)
  if (millis() - lastResolve > 60000 || hubIp == IPAddress()) {
    lastResolve = millis();
    IPAddress ip = MDNS.queryHost(HUB_HOST, 1000);
    if (ip != IPAddress()) hubIp = ip;
  }
  return hubIp == IPAddress() ? String() : "http://" + hubIp.toString() + ":" + HUB_PORT;
}

int request(const String &base, const char *method, const String &path, const String &body, String &resp) {
  HTTPClient http;
  WiFiClient plain; WiFiClientSecure tls;
  bool https = base.startsWith("https");
  if (https) { tls.setInsecure(); http.begin(tls, base + path); } else { http.begin(plain, base + path); }
  http.setTimeout(2000);
  http.addHeader("X-Device-Token", DEVICE_TOKEN);
  http.addHeader("Content-Type", "application/json");
  int code = strcmp(method, "POST") == 0 ? http.POST(body) : http.GET();
  if (code > 0) resp = http.getString();
  http.end();
  return code;
}

int call(const char *method, const String &path, const String &body, String &resp) {
  String lb = localBase();
  int code = lb.length() ? request(lb, method, path, body, resp) : -1;
  if (code <= 0) code = request(PUBLIC_URL, method, path, body, resp);   // 같은 망에서 못 닿으면 공개 주소
  return code;
}

void sendLoop() {
  if (!qLen || WiFi.status() != WL_CONNECTED) return;
  if (lastTry && millis() - lastTry < 5000) return;     // 실패하면 5초마다 같은 seq로 다시
  lastTry = millis();
  Press p = q[qHead];
  String resp;
  String body = String("{\"device_id\":\"") + DEVICE_ID + "\",\"delta\":" + p.delta + ",\"seq\":" + p.seq + "}";
  int code = call("POST", "/api/device/tables", body, resp);
  if (code == 200) {
    qHead = (qHead + 1) % 32; qLen--; lastTry = 0; online = true; authBad = false;
    saveQueue();
    if (failing) failing = false;
    blink(1);
    Serial.printf("반영 seq=%u %s\n", p.seq, resp.c_str());
  } else {
    if (!failing) blink(3);
    failing = true; online = code > 0;
    Serial.printf("실패 seq=%u code=%d %s\n", p.seq, code, resp.c_str());
    if (code == 401) authBad = true;                    // 토큰이 다르다: 운영자 콘솔 '단말 연결' 토큰을 config.h에 넣고 다시 올릴 것
    if (code == 401 || code == 409 || code == 422) { qHead = (qHead + 1) % 32; qLen--; lastTry = 0; saveQueue(); }   // 다시 보내도 안 되는 요청은 버린다
  }
}

void pollLoop() {
  if (millis() - lastPoll < 10000 || WiFi.status() != WL_CONNECTED) return;
  lastPoll = millis();
  String resp;
  int code = call("GET", String("/api/device/state?device_id=") + DEVICE_ID, "", resp);
  online = code == 200;
  if (code == 401) authBad = true; else if (code == 200) authBad = false;
  Serial.printf("상태 %d %s\n", code, resp.c_str());
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_PLUS, INPUT_PULLUP); pinMode(PIN_MINUS, INPUT_PULLUP); pinMode(PIN_LED, OUTPUT);
  prefs.begin("afterlight", false);
  lastSeq = prefs.getUInt("seq", 0);
  loadQueue();
  WiFi.mode(WIFI_STA); WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  MDNS.begin(DEVICE_ID);
  Serial.printf("AFTERLIGHT 단말 %s 시작, seq=%u, 못 보낸 누름 %u개\n", DEVICE_ID, lastSeq, qLen);
}

void loop() {
  buttonLoop();
  sendLoop();
  pollLoop();
  if (WiFi.status() != WL_CONNECTED) online = false;
  ledLoop();
  delay(5);
}
