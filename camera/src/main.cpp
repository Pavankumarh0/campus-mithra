/*
 * Campus Mithra - camera node (ESP32-CAM, GC2145 sensor)
 *
 * The kiosk's eyes. Wired to the kiosk's ESP32 (no Wi-Fi, no USB cable of its
 * own): its serial port U0T/U0R goes to the kiosk's GPIO34/GPIO13, and the
 * kiosk passes commands and pictures to and from the PC over its own USB cable
 * (CAM: in firmware/src/main.cpp). The PC looks for a visitor's face in small
 * pictures (to greet them) and reads documents in large ones. The board keeps
 * nothing: every picture goes straight on and is freed.
 *
 * Serial protocol, 921600 baud, one command per line ('\n') - the same from
 * the kiosk or, on the bench, from the USB programmer:
 *   PING                  -> PONG CAM            (the kiosk answers plain PONG)
 *   INFO                  -> [cam] sensor, PSRAM, frame size
 *   SNAP:<size>,<quality> -> JPG:<n>\n then n bytes of JPEG
 *                            size: QQVGA QVGA VGA SVGA; quality 10-95
 *                            ERR:<why> if there is no picture
 *   LED:<0-255>           the white LED next to the lens (for documents)
 *   FLIP:<h>,<v>          mirror / flip the picture (0 or 1 each)
 *
 * GC2145 has no JPEG of its own: frames come as RGB565 into PSRAM and are
 * compressed here (frame2jpg).
 */
#include <Arduino.h>
#include "esp_camera.h"
#include "img_converters.h"

// AI-Thinker ESP32-CAM pins (the same 24-pin FPC for OV2640 and GC2145 modules)
#define PWDN_GPIO_NUM  32
#define RESET_GPIO_NUM -1
#define XCLK_GPIO_NUM  0
#define SIOD_GPIO_NUM  26
#define SIOC_GPIO_NUM  27
#define Y9_GPIO_NUM    35
#define Y8_GPIO_NUM    34
#define Y7_GPIO_NUM    39
#define Y6_GPIO_NUM    36
#define Y5_GPIO_NUM    21
#define Y4_GPIO_NUM    19
#define Y3_GPIO_NUM    18
#define Y2_GPIO_NUM    5
#define VSYNC_GPIO_NUM 25
#define HREF_GPIO_NUM  23
#define PCLK_GPIO_NUM  22
#define LED_GPIO_NUM   4
#define LED_CHANNEL    7           // LEDC timer 3; the camera clock uses timer 0

static bool camOk = false;
static esp_err_t camErr = ESP_OK;
static framesize_t current = FRAMESIZE_SVGA;
static char line[96];
static size_t lineLen = 0;

static bool startCamera() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = Y2_GPIO_NUM; c.pin_d1 = Y3_GPIO_NUM; c.pin_d2 = Y4_GPIO_NUM; c.pin_d3 = Y5_GPIO_NUM;
  c.pin_d4 = Y6_GPIO_NUM; c.pin_d5 = Y7_GPIO_NUM; c.pin_d6 = Y8_GPIO_NUM; c.pin_d7 = Y9_GPIO_NUM;
  c.pin_xclk = XCLK_GPIO_NUM; c.pin_pclk = PCLK_GPIO_NUM;
  c.pin_vsync = VSYNC_GPIO_NUM; c.pin_href = HREF_GPIO_NUM;
  c.pin_sccb_sda = SIOD_GPIO_NUM; c.pin_sccb_scl = SIOC_GPIO_NUM;
  c.pin_pwdn = PWDN_GPIO_NUM; c.pin_reset = RESET_GPIO_NUM;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_RGB565;          // GC2145: no JPEG in the sensor
  // The largest size used decides the buffers: SVGA RGB565 is 960 KB each.
  c.frame_size = FRAMESIZE_SVGA;
  c.fb_count = psramFound() ? 2 : 1;
  c.fb_location = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  c.grab_mode = CAMERA_GRAB_LATEST;           // always the newest frame, never a stale one
  if (!psramFound()) c.frame_size = FRAMESIZE_QQVGA;
  camErr = esp_camera_init(&c);
  if (camErr != ESP_OK) return false;
  current = c.frame_size;
  sensor_t *s = esp_camera_sensor_get();
  if (s) {
    s->set_hmirror(s, 0);
    s->set_vflip(s, 0);
  }
  return true;
}

static framesize_t sizeFor(const char *name) {
  if (!strcasecmp(name, "QQVGA")) return FRAMESIZE_QQVGA;
  if (!strcasecmp(name, "QVGA")) return FRAMESIZE_QVGA;
  if (!strcasecmp(name, "VGA")) return FRAMESIZE_VGA;
  if (!strcasecmp(name, "SVGA")) return FRAMESIZE_SVGA;
  return FRAMESIZE_INVALID;
}

static void info() {
  sensor_t *s = camOk ? esp_camera_sensor_get() : nullptr;
  // fw=2: small sizes are scaled here (the PC then asks for them; see camera_link.KioskCam)
  Serial.printf("[cam] %s fw=2 pid=0x%04x psram=%s free_psram=%u size=%d err=0x%x\n",
                camOk ? "ready" : "NOT READY", s ? s->id.PID : 0, psramFound() ? "yes" : "no",
                (unsigned)ESP.getFreePsram(), (int)current, (unsigned)camErr);
}

/* One JPEG at the size asked for. The caller frees *jpg. Returns an error, or nullptr. */
static const char *capture(const char *sizeName, int quality, uint8_t **jpg, size_t *len) {
  *jpg = nullptr;
  *len = 0;
  if (!camOk) return "camera not ready";
  // The sensor always runs at the size it started with: with GC2145 RGB565 the
  // driver cannot change it on the fly (frames then arrive the wrong size,
  // "cam_hal: FB-SIZE ..."). Smaller pictures are made here by skipping pixels.
  const framesize_t want = sizeFor(sizeName);
  if (want == FRAMESIZE_INVALID) return "size";
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) return "no frame";
  int step = 1;
  if (want <= FRAMESIZE_QQVGA) step = fb->width >= 640 ? 4 : 1;
  else if (want <= FRAMESIZE_QVGA) step = fb->width >= 640 ? 2 : 1;
  bool ok;
  if (step == 1) {
    ok = frame2jpg(fb, constrain(quality, 10, 95), jpg, len);
    esp_camera_fb_return(fb);
  } else {
    const int w = fb->width / step, h = fb->height / step;
    uint16_t *small = (uint16_t *)ps_malloc((size_t)w * h * 2);
    if (!small) { esp_camera_fb_return(fb); return "memory"; }
    const uint16_t *src = (const uint16_t *)fb->buf;
    for (int y = 0; y < h; y++) {
      const uint16_t *row = src + (size_t)y * step * fb->width;
      uint16_t *out = small + (size_t)y * w;
      for (int x = 0; x < w; x++) out[x] = row[x * step];
    }
    esp_camera_fb_return(fb);                   // the sensor can carry on
    ok = fmt2jpg((uint8_t *)small, (size_t)w * h * 2, w, h, PIXFORMAT_RGB565, constrain(quality, 10, 95), jpg, len);
    free(small);
  }
  if (!ok || !*jpg) return "jpeg";
  return nullptr;
}

static void snap(const char *args) {
  char name[8] = "QVGA";
  int quality = 60;
  sscanf(args, "%7[^,],%d", name, &quality);
  uint8_t *jpg;
  size_t len;
  const char *err = capture(name, quality, &jpg, &len);
  if (err) { Serial.printf("ERR:%s\n", err); return; }
  Serial.printf("JPG:%u\n", (unsigned)len);
  Serial.write(jpg, len);
  Serial.flush();
  free(jpg);
}

static void handle(char *cmd) {
  if (!strcmp(cmd, "PING")) { Serial.println(F("PONG CAM")); return; }
  if (!strcmp(cmd, "INFO")) { info(); return; }
  if (!strncmp(cmd, "SNAP:", 5)) { snap(cmd + 5); return; }
  if (!strncmp(cmd, "LED:", 4)) { ledcWrite(LED_CHANNEL, constrain(atoi(cmd + 4), 0, 255)); return; }
  if (!strncmp(cmd, "FLIP:", 5)) {
    int h = 0, v = 0;
    sscanf(cmd + 5, "%d,%d", &h, &v);
    sensor_t *s = camOk ? esp_camera_sensor_get() : nullptr;
    if (s) { s->set_hmirror(s, h); s->set_vflip(s, v); }
    return;
  }
  Serial.printf("ERR:unknown command: %.30s\n", cmd);
}

void setup() {
  Serial.begin(921600);
  Serial.setRxBufferSize(512);
  ledcSetup(LED_CHANNEL, 5000, 8);
  ledcAttachPin(LED_GPIO_NUM, LED_CHANNEL);
  ledcWrite(LED_CHANNEL, 0);
  delay(200);
  camOk = startCamera();
  info();
}

void loop() {
  while (Serial.available()) {
    const char ch = (char)Serial.read();
    if (ch == '\n' || ch == '\r') {
      if (lineLen) { line[lineLen] = '\0'; handle(line); lineLen = 0; }
    } else if (lineLen < sizeof(line) - 1) {
      line[lineLen++] = ch;
    }
  }
  delay(2);
}
