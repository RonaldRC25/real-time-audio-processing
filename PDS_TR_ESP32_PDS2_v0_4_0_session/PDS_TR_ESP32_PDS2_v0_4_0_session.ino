/*
 * PDS_TR_ESP32_PDS2_v0_4_0_session.ino  --  PDS-TR v0.4.0
 * Autor: RonalRC
 * Base: v0.3.1  |  SDD: SDD-PDSTR-FW-004
 *
 * Cadena: INMP441 -> ESP32 -> MAX98357A + stream PDS2 USB-serial + telemetría UDP.
 *
 * v0.4.0 (SDD):
 *   - Máquina de estados: IDLE / READY / SYNCED / STOPPING / FINALIZED
 *   - Handshake: START -> READY -> SYNC_ACK -> SYNC_OK (PDC2) -> audio
 *   - Reinicio de contadores de sesión al aceptar SYNC_ACK
 *   - Contadores de sesión vs acumulativos del dispositivo
 *   - Protocolo de control PDC2 (binario, magic "PDC2")
 *   - END_STREAM + FINAL_ACK como tramas PDC2 en la misma cola serial
 *   - Marcador de drenaje en la cola (orden determinista)
 *   - Credenciales Wi-Fi NO incluidas (rellenar solo en copia local)
 *
 * REQUISITOS: Arduino-ESP32 core >= 3.0, fir_bass_filter.h en la misma carpeta.
 *
 * COMANDOS PC -> ESP32 (texto, línea o carácter):
 *   START\n     -> estado READY, responde READY\n
 *   SYNC_ACK\n  -> reinicia stats de sesión, emite SYNC_OK (PDC2), pasa a SYNCED
 *   STOP\n / x  -> STOPPING: deja de encolar audio, drena, END_STREAM, snapshot, FINAL_ACK
 *   o / g / + / - / 1 / 2 / 3 / m / h  (compatibilidad)
 *
 * ESP32 -> PC (control):
 *   READY\n              texto (handshake inicial)
 *   PDC2 SYNC_OK         binario
 *   PDC2 END_STREAM      binario
 *   PDC2 FINAL_ACK       binario
 */

#include <Arduino.h>
#include <math.h>
#include <string.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <stdio.h>
#include "driver/i2s_std.h"
#include "esp_err.h"
#include "esp_random.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "fir_bass_filter.h"

// ---------------------------- Configuración ---------------------------------
#define PIN_BCLK      GPIO_NUM_18
#define PIN_WS        GPIO_NUM_19
#define PIN_DIN       GPIO_NUM_21
#define PIN_DOUT      GPIO_NUM_23
#define PIN_SD_MODE   22

#define ENABLE_PC_STREAM  1
#define START_WITH_BASS   1

// Wi-Fi: dejar vacíos en código distribuido. Rellenar SOLO en copia local.
#define DIAG_WIFI_SSID       "RUSMILIA"
#define DIAG_WIFI_PASSWORD   "08071105"
#define DIAG_PC_IP           "192.168.1.4"
#define DIAG_UDP_PORT        5001
#define DIAG_REPORT_MS       4000
#define DIAG_WIFI_TIMEOUT_MS 12000

#define FIRMWARE_VERSION     "0.4.0"

static constexpr uint32_t FS            = 16000;
static constexpr uint16_t BLOCK         = 160;
static constexpr int      MIC_SLOT      = 0;
static constexpr uint32_t BAUD_STREAM   = 1500000;
static constexpr uint32_t BAUD_TEXT     = 115200;

static constexpr float AMP_GAIN_DB      = 15.0f;
static constexpr float SPK_OHMS         = 4.0f;
static constexpr float OUT_CEILING_DBFS = -8.0f;
static constexpr float LIMIT_KNEE       = 0.6f;

static constexpr float GAIN_DB_INIT = 12.0f;
static constexpr float GAIN_DB_MIN  = 0.0f;
static constexpr float GAIN_DB_MAX  = 48.0f;
static constexpr float DC_R         = 0.995f;
static constexpr float TONE_FREQ    = 440.0f;
static constexpr float TONE_AMP     = 0.20f;
static constexpr uint32_t FADE_MS       = 10;
static constexpr uint32_t AMP_SETTLE_MS = 30;

static constexpr uint32_t FB_WINDOW_MS = 250;
static constexpr float    FB_CLIP_RATIO = 0.30f;
static constexpr float    FB_STEP_DB    = 6.0f;
static constexpr uint32_t REPORT_MS = 500;
static constexpr uint32_t I2S_ERROR_RECOVERY_THRESHOLD = 20;
static constexpr uint32_t SERIAL_DRAIN_TIMEOUT_MS = 1500;

// --------------------------- PDS2 (audio) -----------------------------------
static constexpr uint8_t PDS2_VERSION = 1;
static constexpr uint8_t PDS2_MODE_ORIGINAL = 0;
static constexpr uint8_t PDS2_MODE_GRAVES = 1;
static constexpr uint8_t PDS2_CHANNEL_INPUT = 0x01;
static constexpr uint8_t PDS2_CHANNEL_FILTERED = 0x02;
static constexpr uint8_t PDS2_FORMAT_PCM_S24LE = 1;
static constexpr uint16_t PDS2_HEADER_BYTES = 24;
static constexpr size_t PDS2_INPUT_BYTES = BLOCK * 3;
static constexpr size_t PDS2_MAX_PAYLOAD_BYTES = BLOCK * 3 * 2;
static constexpr size_t PDS2_MAX_FRAME_BYTES = PDS2_HEADER_BYTES + PDS2_MAX_PAYLOAD_BYTES + 4;

struct __attribute__((packed)) PDS2Header {
  char magic[4];
  uint8_t version;
  uint8_t mode;
  uint8_t channel_mask;
  uint8_t sample_format;
  uint32_t sequence;
  uint32_t sample_rate;
  uint16_t num_samples;
  uint16_t header_bytes;
  uint16_t payload_bytes;
  uint16_t reserved;
};
static_assert(sizeof(PDS2Header) == PDS2_HEADER_BYTES, "PDS2 header 24 B");

// --------------------------- PDC2 (control) ---------------------------------
// Cabecera fija 20 bytes + payload variable + CRC 4 bytes.
static constexpr uint8_t PDC2_VERSION = 1;
static constexpr uint8_t PDC2_TYPE_SYNC_OK    = 0x01;
static constexpr uint8_t PDC2_TYPE_END_STREAM = 0x02;
static constexpr uint8_t PDC2_TYPE_FINAL_ACK  = 0x03;
static constexpr uint16_t PDC2_HEADER_BYTES = 20;
static constexpr size_t PDC2_MAX_PAYLOAD = 64;
static constexpr size_t PDC2_MAX_FRAME = PDC2_HEADER_BYTES + PDC2_MAX_PAYLOAD + 4;

struct __attribute__((packed)) PDC2Header {
  char magic[4];       // "PDC2"
  uint8_t version;
  uint8_t type;
  uint16_t flags;
  uint16_t payload_len;
  uint16_t reserved;
  uint8_t session_id[8];
};
static_assert(sizeof(PDC2Header) == PDC2_HEADER_BYTES, "PDC2 header 20 B");

// Elemento de cola serial: puede ser trama PDS2 o PDC2 o marcador de drenaje.
enum QueueItemKind : uint8_t {
  QITEM_PDS2 = 1,
  QITEM_PDC2 = 2,
  QITEM_DRAIN_MARKER = 3,
};

struct QueueItem {
  uint8_t kind;
  uint16_t length;
  uint8_t data[PDS2_MAX_FRAME_BYTES];  // suficiente para PDS2 o PDC2
};

// --------------------------- Estados de sesión ------------------------------
enum SessionState : uint8_t {
  ST_IDLE = 0,
  ST_READY = 1,
  ST_SYNCED = 2,
  ST_STOPPING = 3,
  ST_FINALIZED = 4,
};

static volatile SessionState session_state = ST_IDLE;
static uint8_t session_id_bytes[8] = {0};
static char session_id_hex[17] = {0};

// Contadores de SESIÓN (se reinician en SYNC_ACK)
static uint32_t sess_blocks_processed = 0;
static uint32_t sess_pds2_enqueued = 0;
static uint32_t sess_pds2_written = 0;
static uint32_t sess_dropped_frames = 0;
static uint32_t sess_serial_errors = 0;
static uint32_t sess_read_errors = 0;
static uint32_t sess_write_errors = 0;
static uint32_t sess_clip_activations = 0;
static uint32_t sess_max_process_us = 0;
static uint64_t sess_sum_process_us = 0;
static uint32_t sess_process_timing_count = 0;
static float    sess_input_peak = 0.0f;
static uint32_t sess_udp_enqueued = 0;
static uint32_t sess_udp_overwritten = 0;
static uint32_t sess_udp_send_errors = 0;
static uint32_t sess_start_ms = 0;
static uint32_t sess_sequence = 0;  // secuencia PDS2 de la sesión (empieza en 0)

// Contadores ACUMULATIVOS del dispositivo (no se reinician)
static uint32_t life_blocks_processed = 0;
static uint32_t life_pds2_enqueued = 0;
static uint32_t life_pds2_written = 0;
static uint32_t life_dropped_frames = 0;
static uint32_t life_serial_errors = 0;
static uint32_t life_read_errors = 0;
static uint32_t life_write_errors = 0;
static uint32_t life_clip_activations = 0;
static uint32_t life_udp_send_errors = 0;

static uint32_t t_diag = 0;
static uint32_t consecutive_i2s_errors = 0;
static volatile bool drain_complete = false;
static volatile bool final_ack_sent = false;
static volatile uint8_t drain_status = 0;  // 0=ok, 1=timeout, 2=error

#define ENABLE_UDP_DIAG 1
#if ENABLE_UDP_DIAG
static QueueHandle_t diagQ = nullptr;
static WiFiUDP diagUdp;
static char diagPayload[768];
static volatile int diag_wifi_rssi_dbm = -127;
#endif

// --------------------------- Audio / I2S state ------------------------------
enum Mode { MODE_MIC = 1, MODE_TONE = 2, MODE_SILENCE = 3 };

static i2s_chan_handle_t tx_chan = nullptr;
static i2s_chan_handle_t rx_chan = nullptr;
static int32_t rxbuf[BLOCK * 2];
static int32_t txbuf[BLOCK * 2];

static Mode  mode        = MODE_MIC;
static bool  bass_on     = (START_WITH_BASS != 0);
static float gain_db     = GAIN_DB_INIT;
static float gain_lin    = 1.0f;
static float ceiling_lin = 0.4f;
static bool  amp_on      = false;
static float env = 0.0f, env_target = 0.0f;
static bool  pending_off = false;
static float dc_x1 = 0.0f, dc_y1 = 0.0f;
static float tone_phase = 0.0f;
static PDSBassFilter::ButterworthLowPass bassFilter;

static double   acc_sumsq = 0.0;
static float    acc_peak = 0.0f, acc_outpk = 0.0f;
static uint32_t acc_n = 0, acc_clip = 0;
static uint32_t err_read = 0, err_write = 0;
static uint32_t t_report = 0;
static uint32_t fb_n = 0, fb_clip = 0;

static char controlBuf[64];
static size_t controlLen = 0;

#if ENABLE_PC_STREAM
static QueueHandle_t streamQ = nullptr;
static uint8_t frameBuf[PDS2_MAX_FRAME_BYTES];
static portMUX_TYPE statsMux = portMUX_INITIALIZER_UNLOCKED;
#endif

// ------------------------------- Utilidades ---------------------------------
static uint32_t crc32_ieee(const uint8_t *data, size_t len) {
  uint32_t crc = 0xFFFFFFFFUL;
  for (size_t i = 0; i < len; ++i) {
    crc ^= data[i];
    for (uint8_t bit = 0; bit < 8; ++bit) {
      crc = (crc & 1U) ? ((crc >> 1) ^ 0xEDB88320UL) : (crc >> 1);
    }
  }
  return crc ^ 0xFFFFFFFFUL;
}

static inline void packS24LE(uint8_t *dst, int32_t sample) {
  const uint32_t u = (uint32_t)sample & 0x00FFFFFFUL;
  dst[0] = (uint8_t)u;
  dst[1] = (uint8_t)(u >> 8);
  dst[2] = (uint8_t)(u >> 16);
}

static inline int32_t floatToS24(float sample) {
  long v = lroundf(sample * 8388608.0f);
  if (v > 8388607L) v = 8388607L;
  if (v < -8388608L) v = -8388608L;
  return (int32_t)v;
}

static void updateGain() { gain_lin = powf(10.0f, gain_db / 20.0f); }

static void setAmp(bool on) {
  amp_on = on;
  digitalWrite(PIN_SD_MODE, on ? HIGH : LOW);
}

static void fatal(const char *what, esp_err_t e) {
  setAmp(false);
  while (true) delay(1000);
  (void)what; (void)e;
}

static void ioSilenceBlock() {
  static int32_t zeros[BLOCK * 2] = {0};
  size_t br = 0, bw = 0;
  i2s_channel_read(rx_chan, rxbuf, sizeof(rxbuf), &br, 1000);
  i2s_channel_write(tx_chan, zeros, sizeof(zeros), &bw, 1000);
}

static void ioSilenceMs(uint32_t ms) {
  int blocks = (int)((ms * FS / 1000) / BLOCK) + 1;
  for (int i = 0; i < blocks; i++) ioSilenceBlock();
}

static void generateSessionId() {
  uint32_t r0 = esp_random();
  uint32_t r1 = esp_random();
  memcpy(session_id_bytes + 0, &r0, 4);
  memcpy(session_id_bytes + 4, &r1, 4);
  snprintf(session_id_hex, sizeof(session_id_hex), "%08lX%08lX",
           (unsigned long)r0, (unsigned long)r1);
}

static void sendControlLine(const char *line) {
  Serial.print(line);
  Serial.print('\n');
  Serial.flush();
}

static void resetSessionStats() {
  portENTER_CRITICAL(&statsMux);
  sess_blocks_processed = 0;
  sess_pds2_enqueued = 0;
  sess_pds2_written = 0;
  sess_dropped_frames = 0;
  sess_serial_errors = 0;
  sess_read_errors = 0;
  sess_write_errors = 0;
  sess_clip_activations = 0;
  sess_max_process_us = 0;
  sess_sum_process_us = 0;
  sess_process_timing_count = 0;
  sess_input_peak = 0.0f;
  sess_udp_enqueued = 0;
  sess_udp_overwritten = 0;
  sess_udp_send_errors = 0;
  sess_sequence = 0;
  sess_start_ms = millis();
  portEXIT_CRITICAL(&statsMux);
}

// Construye trama PDC2 en dst; retorna longitud total (header+payload+crc).
static size_t buildPDC2(uint8_t *dst, size_t dstCap, uint8_t type,
                        const uint8_t *payload, uint16_t payloadLen) {
  if (dstCap < (size_t)(PDC2_HEADER_BYTES + payloadLen + 4)) return 0;
  PDC2Header h = {};
  memcpy(h.magic, "PDC2", 4);
  h.version = PDC2_VERSION;
  h.type = type;
  h.flags = 0;
  h.payload_len = payloadLen;
  h.reserved = 0;
  memcpy(h.session_id, session_id_bytes, 8);
  memcpy(dst, &h, sizeof(h));
  if (payloadLen && payload) {
    memcpy(dst + PDC2_HEADER_BYTES, payload, payloadLen);
  }
  const size_t crcOffset = (size_t)PDC2_HEADER_BYTES + payloadLen;
  const uint32_t crc = crc32_ieee(dst, crcOffset);
  dst[crcOffset + 0] = (uint8_t)crc;
  dst[crcOffset + 1] = (uint8_t)(crc >> 8);
  dst[crcOffset + 2] = (uint8_t)(crc >> 16);
  dst[crcOffset + 3] = (uint8_t)(crc >> 24);
  return crcOffset + 4;
}

#if ENABLE_PC_STREAM
static bool enqueueItem(const QueueItem &item) {
  if (!streamQ) return false;
  if (xQueueSend(streamQ, &item, 0) != pdTRUE) {
    return false;
  }
  return true;
}

static bool enqueuePDC2(uint8_t type, const uint8_t *payload, uint16_t payloadLen) {
  QueueItem item = {};
  item.kind = QITEM_PDC2;
  item.length = (uint16_t)buildPDC2(item.data, sizeof(item.data), type, payload, payloadLen);
  if (item.length == 0) return false;
  return enqueueItem(item);
}

static bool enqueueDrainMarker() {
  QueueItem item = {};
  item.kind = QITEM_DRAIN_MARKER;
  item.length = 0;
  return enqueueItem(item);
}
#endif

#if ENABLE_UDP_DIAG
static void queueDiagnosticSnapshot(bool is_final);
#endif

// ------------------------------- Control ------------------------------------
static void enterReady() {
  session_state = ST_READY;
  drain_complete = false;
  final_ack_sent = false;
  drain_status = 0;
  sendControlLine("READY");
}

static void acceptSyncAck() {
  // Generar nuevo session_id y reiniciar stats de sesión ANTES de audio.
  generateSessionId();
  resetSessionStats();
  session_state = ST_SYNCED;

  // Payload SYNC_OK: fs, block, period_ms, initial_sequence
  uint8_t pl[16];
  uint32_t fs = FS;
  uint16_t blk = BLOCK;
  uint16_t period_ms = (uint16_t)(1000 * BLOCK / FS);
  uint32_t seq0 = 0;
  memcpy(pl + 0, &fs, 4);
  memcpy(pl + 4, &blk, 2);
  memcpy(pl + 6, &period_ms, 2);
  memcpy(pl + 8, &seq0, 4);
  memset(pl + 12, 0, 4);

#if ENABLE_PC_STREAM
  enqueuePDC2(PDC2_TYPE_SYNC_OK, pl, 16);
#endif
}

static void requestStop() {
  if (session_state != ST_SYNCED && session_state != ST_READY) {
    // En IDLE/FINALIZED ignorar STOP repetido.
    if (session_state == ST_STOPPING || session_state == ST_FINALIZED) return;
  }
  session_state = ST_STOPPING;
  drain_complete = false;
  final_ack_sent = false;
  drain_status = 0;

#if ENABLE_PC_STREAM
  // Marcador de drenaje: la tarea serial lo procesa DESPUÉS de las PDS2
  // ya encoladas, garantizando orden.
  if (!enqueueDrainMarker()) {
    // Cola llena: forzar marcador con espera breve.
    QueueItem item = {};
    item.kind = QITEM_DRAIN_MARKER;
    xQueueSend(streamQ, &item, pdMS_TO_TICKS(50));
  }
#endif
}

static void processControlCommand(const char *cmd) {
  if (strcmp(cmd, "START") == 0) {
    if (session_state == ST_IDLE || session_state == ST_FINALIZED ||
        session_state == ST_READY) {
      enterReady();
    }
    return;
  }
  if (strcmp(cmd, "SYNC_ACK") == 0) {
    if (session_state == ST_READY) {
      acceptSyncAck();
    }
    return;
  }
  if (strcmp(cmd, "STOP") == 0 || strcmp(cmd, "x") == 0) {
    requestStop();
    return;
  }
  if (cmd[0] != '\0' && cmd[1] == '\0') {
    char c = cmd[0];
    switch (c) {
      case '1': mode = MODE_MIC; break;
      case '2': mode = MODE_TONE; break;
      case '3': mode = MODE_SILENCE; break;
      case 'o': bass_on = false; bassFilter.reset(); break;
      case 'g': bass_on = true;  bassFilter.reset(); break;
      case '+': gain_db = min(gain_db + 3.0f, GAIN_DB_MAX); updateGain(); break;
      case '-': gain_db = max(gain_db - 3.0f, GAIN_DB_MIN); updateGain(); break;
      case 'x': requestStop(); break;
      case 'm':
        if (amp_on && env_target > 0.0f) {
          env_target = 0.0f;
          pending_off = true;
        } else if (!amp_on) {
          setAmp(true);
          ioSilenceMs(AMP_SETTLE_MS);
          env_target = 1.0f;
        }
        break;
      default: break;
    }
  }
}

static void handleSerial() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      controlBuf[controlLen] = '\0';
      if (controlLen > 0) processControlCommand(controlBuf);
      controlLen = 0;
      continue;
    }
    if (controlLen == 0 &&
        (c == 'o' || c == 'g' || c == '+' || c == '-' || c == 'x' ||
         c == '1' || c == '2' || c == '3' || c == 'm' || c == 'h')) {
      char one[2] = {c, '\0'};
      processControlCommand(one);
      continue;
    }
    if (controlLen + 1 < sizeof(controlBuf)) {
      controlBuf[controlLen++] = c;
    } else {
      controlLen = 0;
    }
  }
}

// ------------------------------- I2S ----------------------------------------
static void i2sInit() {
  i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
  chan_cfg.dma_desc_num  = 8;
  chan_cfg.dma_frame_num = BLOCK / 2;
  esp_err_t e = i2s_new_channel(&chan_cfg, &tx_chan, &rx_chan);
  if (e != ESP_OK) fatal("i2s_new_channel", e);

  i2s_std_config_t std_cfg = {
    .clk_cfg  = I2S_STD_CLK_DEFAULT_CONFIG(FS),
    .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO),
    .gpio_cfg = {
      .mclk = I2S_GPIO_UNUSED,
      .bclk = PIN_BCLK,
      .ws   = PIN_WS,
      .dout = PIN_DOUT,
      .din  = PIN_DIN,
      .invert_flags = { .mclk_inv = false, .bclk_inv = false, .ws_inv = false },
    },
  };
  e = i2s_channel_init_std_mode(tx_chan, &std_cfg);  if (e != ESP_OK) fatal("init TX", e);
  e = i2s_channel_init_std_mode(rx_chan, &std_cfg);  if (e != ESP_OK) fatal("init RX", e);
  e = i2s_channel_enable(tx_chan);                   if (e != ESP_OK) fatal("enable TX", e);
  e = i2s_channel_enable(rx_chan);                   if (e != ESP_OK) fatal("enable RX", e);
}

static void tryRecoverI2S() {
  consecutive_i2s_errors = 0;
  ioSilenceMs(20);
}

static inline float softLimit(float o, bool &over) {
  const float a = fabsf(o);
  if (a > ceiling_lin) over = true;
  const float k = LIMIT_KNEE * ceiling_lin;
  if (a <= k) return o;
  const float span = ceiling_lin - k;
  const float r = k + span * tanhf((a - k) / span);
  return (o < 0.0f) ? -r : r;
}

static inline float processMic(int32_t raw24) {
  const float x = (float)raw24 * (1.0f / 8388608.0f);
  const float y = x - dc_x1 + DC_R * dc_y1;
  dc_x1 = x;
  dc_y1 = y;
  acc_sumsq += (double)y * y;
  const float a = fabsf(y);
  if (a > acc_peak) acc_peak = a;
  return bass_on ? bassFilter.process(y) : y;
}

#if ENABLE_PC_STREAM
// Tarea serial única: escribe PDS2 y PDC2 en orden; procesa marcador de drenaje.
static void serialTask(void *) {
  static QueueItem item;
  for (;;) {
    if (xQueueReceive(streamQ, &item, portMAX_DELAY) != pdTRUE) continue;

    if (item.kind == QITEM_DRAIN_MARKER) {
      // Todas las PDS2 previas ya fueron transmitidas (o intentadas).
      // Emitir END_STREAM y luego FINAL_ACK.
      uint8_t pl[24];
      uint32_t lastSeq = (sess_sequence > 0) ? (sess_sequence - 1) : 0;
      uint32_t frames = sess_pds2_written;
      uint32_t samples = sess_blocks_processed * BLOCK;
      uint32_t dur_ms = millis() - sess_start_ms;
      memcpy(pl + 0, &lastSeq, 4);
      memcpy(pl + 4, &frames, 4);
      memcpy(pl + 8, &samples, 4);
      memcpy(pl + 12, &dur_ms, 4);
      memset(pl + 16, 0, 8);

      uint8_t endFrame[PDC2_MAX_FRAME];
      size_t endLen = buildPDC2(endFrame, sizeof(endFrame), PDC2_TYPE_END_STREAM, pl, 24);
      if (endLen && Serial.write(endFrame, endLen) == endLen) {
        // ok
      } else {
        portENTER_CRITICAL(&statsMux);
        sess_serial_errors++;
        life_serial_errors++;
        portEXIT_CRITICAL(&statsMux);
      }

#if ENABLE_UDP_DIAG
      queueDiagnosticSnapshot(true);
      vTaskDelay(pdMS_TO_TICKS(30));
#endif

      // FINAL_ACK payload: session stats + drain status
      uint8_t ackPl[20];
      memcpy(ackPl + 0, &frames, 4);
      memcpy(ackPl + 4, &samples, 4);
      ackPl[8] = drain_status;
      ackPl[9] = 1;  // udp snapshot requested
      memset(ackPl + 10, 0, 10);
      uint8_t ackFrame[PDC2_MAX_FRAME];
      size_t ackLen = buildPDC2(ackFrame, sizeof(ackFrame), PDC2_TYPE_FINAL_ACK, ackPl, 20);
      if (ackLen) {
        Serial.write(ackFrame, ackLen);
        Serial.flush();
      }
      final_ack_sent = true;
      drain_complete = true;
      session_state = ST_FINALIZED;
      continue;
    }

    if (item.kind == QITEM_PDC2) {
      if (item.length > 0) {
        if (Serial.write(item.data, item.length) != item.length) {
          portENTER_CRITICAL(&statsMux);
          sess_serial_errors++;
          life_serial_errors++;
          portEXIT_CRITICAL(&statsMux);
        }
      }
      continue;
    }

    if (item.kind == QITEM_PDS2) {
      // Validar cabecera mínima y calcular CRC si no viene listo.
      if (item.length < PDS2_HEADER_BYTES + 4) {
        portENTER_CRITICAL(&statsMux);
        sess_serial_errors++;
        life_serial_errors++;
        portEXIT_CRITICAL(&statsMux);
        continue;
      }
      PDS2Header h;
      memcpy(&h, item.data, sizeof(h));
      const size_t crcOffset = (size_t)h.header_bytes + h.payload_bytes;
      const size_t frameBytes = crcOffset + 4;
      if (frameBytes > item.length || frameBytes > sizeof(item.data)) {
        portENTER_CRITICAL(&statsMux);
        sess_serial_errors++;
        life_serial_errors++;
        portEXIT_CRITICAL(&statsMux);
        continue;
      }
      // CRC ya debería estar calculado en el productor; recalcular por seguridad.
      const uint32_t crc = crc32_ieee(item.data, crcOffset);
      item.data[crcOffset + 0] = (uint8_t)crc;
      item.data[crcOffset + 1] = (uint8_t)(crc >> 8);
      item.data[crcOffset + 2] = (uint8_t)(crc >> 16);
      item.data[crcOffset + 3] = (uint8_t)(crc >> 24);

      if (Serial.write(item.data, frameBytes) != frameBytes) {
        portENTER_CRITICAL(&statsMux);
        sess_serial_errors++;
        life_serial_errors++;
        portEXIT_CRITICAL(&statsMux);
      } else {
        portENTER_CRITICAL(&statsMux);
        sess_pds2_written++;
        life_pds2_written++;
        portEXIT_CRITICAL(&statsMux);
      }
    }
  }
}
#endif

#if ENABLE_UDP_DIAG
static void udpDiagnosticTask(void *) {
  const bool configured = (strlen(DIAG_WIFI_SSID) > 0) &&
                          (strlen(DIAG_WIFI_PASSWORD) > 0) &&
                          (strlen(DIAG_PC_IP) > 0);
  if (!configured) {
    for (;;) vTaskDelay(pdMS_TO_TICKS(10000));
  }
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(DIAG_WIFI_SSID, DIAG_WIFI_PASSWORD);
  const uint32_t started = millis();
  while (WiFi.status() != WL_CONNECTED && (uint32_t)(millis() - started) < DIAG_WIFI_TIMEOUT_MS) {
    vTaskDelay(pdMS_TO_TICKS(250));
  }
  if (WiFi.status() == WL_CONNECTED) {
    diagUdp.begin(0);
    diag_wifi_rssi_dbm = WiFi.RSSI();
  }
  char payload[768];
  for (;;) {
    if (xQueueReceive(diagQ, payload, portMAX_DELAY) == pdTRUE) {
      if (WiFi.status() != WL_CONNECTED) {
        WiFi.disconnect(false, false);
        WiFi.begin(DIAG_WIFI_SSID, DIAG_WIFI_PASSWORD);
        const uint32_t t0 = millis();
        while (WiFi.status() != WL_CONNECTED && (uint32_t)(millis() - t0) < 3000) {
          vTaskDelay(pdMS_TO_TICKS(100));
        }
        if (WiFi.status() == WL_CONNECTED) {
          diagUdp.begin(0);
          diag_wifi_rssi_dbm = WiFi.RSSI();
        }
      }
      bool ok = false;
      if (WiFi.status() == WL_CONNECTED) {
        diag_wifi_rssi_dbm = WiFi.RSSI();
        IPAddress pc;
        if (pc.fromString(DIAG_PC_IP)) {
          if (diagUdp.beginPacket(pc, DIAG_UDP_PORT)) {
            size_t n = strlen(payload);
            size_t w = diagUdp.write((const uint8_t *)payload, n);
            ok = diagUdp.endPacket() && (w == n);
          }
        }
      }
      if (!ok) {
        portENTER_CRITICAL(&statsMux);
        sess_udp_send_errors++;
        life_udp_send_errors++;
        portEXIT_CRITICAL(&statsMux);
      }
    }
  }
}

static void queueDiagnosticSnapshot(bool is_final) {
  if (!diagQ) return;
  const char *event_type = is_final ? "final" : "periodic";
  const float processAvgUs = sess_process_timing_count ?
      (float)sess_sum_process_us / (float)sess_process_timing_count : 0.0f;
  const float peak = 20.0f * log10f(sess_input_peak + 1e-9f);

  int n = snprintf(diagPayload, sizeof(diagPayload),
    "{\"type\":\"pds_tr_diag\",\"event_type\":\"%s\",\"snapshot_type\":\"%s\","
    "\"session_id\":\"%s\",\"firmware_version\":\"%s\","
    "\"uptime_ms\":%lu,\"mode\":\"%s\",\"filter\":\"%s\","
    "\"fs_hz\":%lu,\"block_samples\":%u,\"block_period_ms\":%.3f,"
    "\"blocks_processed\":%lu,"
    "\"pds2_frames_enqueued_total\":%lu,\"pds2_frames_written_total\":%lu,"
    "\"process_avg_us\":%.3f,\"process_max_us\":%lu,\"input_peak_dbfs\":%.2f,"
    "\"limiter_activations_total\":%lu,"
    "\"i2s_read_errors_total\":%lu,\"i2s_write_errors_total\":%lu,"
    "\"dropped_frames_total\":%lu,\"serial_errors_total\":%lu,"
    "\"udp_snapshots_enqueued_total\":%lu,\"udp_snapshots_overwritten_total\":%lu,"
    "\"udp_send_errors_total\":%lu,\"wifi_rssi_dbm\":%d,"
    "\"final_snapshot\":%s,"
    "\"session_state\":%u}",
    event_type, event_type,
    session_id_hex, FIRMWARE_VERSION,
    (unsigned long)(millis() - sess_start_ms),
    (mode == MODE_MIC) ? "MIC" : (mode == MODE_TONE) ? "TONE" : "SILENCE",
    bass_on ? "GRAVES" : "ORIGINAL",
    (unsigned long)FS, BLOCK, 1000.0f * BLOCK / FS,
    (unsigned long)sess_blocks_processed,
    (unsigned long)sess_pds2_enqueued,
    (unsigned long)sess_pds2_written,
    processAvgUs, (unsigned long)sess_max_process_us, peak,
    (unsigned long)sess_clip_activations,
    (unsigned long)sess_read_errors,
    (unsigned long)sess_write_errors,
    (unsigned long)sess_dropped_frames,
    (unsigned long)sess_serial_errors,
    (unsigned long)sess_udp_enqueued,
    (unsigned long)sess_udp_overwritten,
    (unsigned long)sess_udp_send_errors,
    (int)diag_wifi_rssi_dbm,
    is_final ? "true" : "false",
    (unsigned)session_state);

  if (n <= 0 || n >= (int)sizeof(diagPayload)) {
    portENTER_CRITICAL(&statsMux);
    sess_udp_send_errors++;
    life_udp_send_errors++;
    portEXIT_CRITICAL(&statsMux);
    return;
  }
  if (uxQueueMessagesWaiting(diagQ) > 0) {
    portENTER_CRITICAL(&statsMux);
    sess_udp_overwritten++;
    portEXIT_CRITICAL(&statsMux);
  }
  portENTER_CRITICAL(&statsMux);
  sess_udp_enqueued++;
  portEXIT_CRITICAL(&statsMux);
  xQueueOverwrite(diagQ, diagPayload);
}
#endif

// ------------------------------- Arduino ------------------------------------
void setup() {
  Serial.begin(ENABLE_PC_STREAM ? BAUD_STREAM : BAUD_TEXT);
  delay(300);

  generateSessionId();
  pinMode(PIN_SD_MODE, OUTPUT);
  setAmp(false);
  updateGain();
  ceiling_lin = powf(10.0f, OUT_CEILING_DBFS / 20.0f);

  i2sInit();
  ioSilenceMs(160);
  setAmp(true);
  ioSilenceMs(AMP_SETTLE_MS);
  env_target = 1.0f;
  bassFilter.reset();

#if ENABLE_PC_STREAM
  streamQ = xQueueCreate(16, sizeof(QueueItem));
  if (!streamQ) fatal("streamQ", ESP_ERR_NO_MEM);
  xTaskCreatePinnedToCore(serialTask, "pds2_serial", 4096, nullptr, 2, nullptr, 0);
#endif
#if ENABLE_UDP_DIAG
  diagQ = xQueueCreate(1, sizeof(diagPayload));
  if (diagQ) xTaskCreatePinnedToCore(udpDiagnosticTask, "pds_udp_diag", 4096, nullptr, 1, nullptr, 0);
#endif
  t_report = millis();
  t_diag = millis();
  sess_start_ms = millis();
  session_state = ST_IDLE;  // no transmitir audio hasta SYNC_OK
}

void loop() {
  handleSerial();

  // Timeout de drenaje en STOPPING si el marcador no completa a tiempo.
  static uint32_t stop_started_ms = 0;
  if (session_state == ST_STOPPING) {
    if (stop_started_ms == 0) stop_started_ms = millis();
    if (!drain_complete &&
        (uint32_t)(millis() - stop_started_ms) > SERIAL_DRAIN_TIMEOUT_MS) {
      drain_status = 1;  // timeout
      // Forzar FINAL_ACK si la tarea serial no lo emitió.
      if (!final_ack_sent) {
#if ENABLE_PC_STREAM
        enqueueDrainMarker();
#endif
      }
    }
    if (drain_complete) stop_started_ms = 0;
  } else {
    stop_started_ms = 0;
  }

  // 1) Captura I2S (siempre, para no desincronizar el lazo)
  size_t br = 0;
  esp_err_t e = i2s_channel_read(rx_chan, rxbuf, sizeof(rxbuf), &br, 1000);
  if (e != ESP_OK || br != sizeof(rxbuf)) {
    err_read++;
    portENTER_CRITICAL(&statsMux);
    sess_read_errors++;
    life_read_errors++;
    portEXIT_CRITICAL(&statsMux);
    consecutive_i2s_errors++;
    if (consecutive_i2s_errors >= I2S_ERROR_RECOVERY_THRESHOLD) tryRecoverI2S();
    return;
  }
  consecutive_i2s_errors = 0;

  const float env_step = 1.0f / ((float)FS * FADE_MS / 1000.0f);
  const bool streaming = (session_state == ST_SYNCED);

#if ENABLE_PC_STREAM
  const bool transmitFiltered = bass_on;
  const uint16_t payloadBytes = (uint16_t)(PDS2_INPUT_BYTES * (transmitFiltered ? 2 : 1));
  if (streaming) {
    PDS2Header h = {};
    memcpy(h.magic, "PDS2", 4);
    h.version = PDS2_VERSION;
    h.mode = transmitFiltered ? PDS2_MODE_GRAVES : PDS2_MODE_ORIGINAL;
    h.channel_mask = transmitFiltered ?
        (PDS2_CHANNEL_INPUT | PDS2_CHANNEL_FILTERED) : PDS2_CHANNEL_INPUT;
    h.sample_format = PDS2_FORMAT_PCM_S24LE;
    h.sequence = sess_sequence++;
    h.sample_rate = FS;
    h.num_samples = BLOCK;
    h.header_bytes = PDS2_HEADER_BYTES;
    h.payload_bytes = payloadBytes;
    h.reserved = 0;
    memcpy(frameBuf, &h, sizeof(h));
  }
#endif

  const uint32_t processStartUs = micros();
  for (int i = 0; i < BLOCK; i++) {
    const int32_t raw24 = rxbuf[2 * i + MIC_SLOT] >> 8;

#if ENABLE_PC_STREAM
    if (streaming) {
      packS24LE(frameBuf + PDS2_HEADER_BYTES + 3 * i, raw24);
    }
#endif
    const float y = processMic(raw24);
#if ENABLE_PC_STREAM
    if (streaming && transmitFiltered) {
      packS24LE(frameBuf + PDS2_HEADER_BYTES + PDS2_INPUT_BYTES + 3 * i, floatToS24(y));
    }
#endif

    float o;
    switch (mode) {
      case MODE_MIC:  o = y * gain_lin; break;
      case MODE_TONE:
        o = TONE_AMP * sinf(tone_phase);
        tone_phase += 2.0f * (float)M_PI * TONE_FREQ / FS;
        if (tone_phase > 2.0f * (float)M_PI) tone_phase -= 2.0f * (float)M_PI;
        break;
      default: o = 0.0f; break;
    }
    bool over = false;
    o = softLimit(o, over);
    if (over) {
      acc_clip++; fb_clip++;
      portENTER_CRITICAL(&statsMux);
      sess_clip_activations++;
      life_clip_activations++;
      portEXIT_CRITICAL(&statsMux);
    }
    if (env < env_target)      { env += env_step; if (env > env_target) env = env_target; }
    else if (env > env_target) { env -= env_step; if (env < env_target) env = env_target; }
    o *= env;
    const float ao = fabsf(o);
    if (ao > acc_outpk) acc_outpk = ao;
    acc_n++; fb_n++;
    const int32_t s = (int32_t)(o * 2147483648.0f);
    txbuf[2 * i] = s;
    txbuf[2 * i + 1] = s;
  }

  const uint32_t processElapsedUs = (uint32_t)(micros() - processStartUs);
  portENTER_CRITICAL(&statsMux);
  sess_sum_process_us += processElapsedUs;
  sess_process_timing_count++;
  if (processElapsedUs > sess_max_process_us) sess_max_process_us = processElapsedUs;
  sess_blocks_processed++;
  life_blocks_processed++;
  if (acc_peak > sess_input_peak) sess_input_peak = acc_peak;
  portEXIT_CRITICAL(&statsMux);

  size_t bw = 0;
  e = i2s_channel_write(tx_chan, txbuf, sizeof(txbuf), &bw, 1000);
  if (e != ESP_OK || bw != sizeof(txbuf)) {
    err_write++;
    portENTER_CRITICAL(&statsMux);
    sess_write_errors++;
    life_write_errors++;
    portEXIT_CRITICAL(&statsMux);
  }

#if ENABLE_PC_STREAM
  // Solo encolar audio en SYNCED (después de SYNC_OK).
  if (streaming) {
    QueueItem item = {};
    item.kind = QITEM_PDS2;
    const size_t frameBytes = PDS2_HEADER_BYTES + payloadBytes + 4;
    memcpy(item.data, frameBuf, PDS2_HEADER_BYTES + payloadBytes);
    item.length = (uint16_t)frameBytes;
    if (!enqueueItem(item)) {
      portENTER_CRITICAL(&statsMux);
      sess_dropped_frames++;
      life_dropped_frames++;
      portEXIT_CRITICAL(&statsMux);
    } else {
      portENTER_CRITICAL(&statsMux);
      sess_pds2_enqueued++;
      life_pds2_enqueued++;
      portEXIT_CRITICAL(&statsMux);
    }
  }
#endif

  if (pending_off && env <= 0.0f) { setAmp(false); pending_off = false; }

  if (fb_n >= (uint32_t)(FS * FB_WINDOW_MS / 1000)) {
    const float ratio = (float)fb_clip / (float)fb_n;
    if (mode == MODE_MIC && ratio > FB_CLIP_RATIO && gain_db > GAIN_DB_MIN) {
      gain_db = max(gain_db - FB_STEP_DB, GAIN_DB_MIN);
      updateGain();
    }
    fb_n = 0; fb_clip = 0;
  }

#if ENABLE_UDP_DIAG
  if (session_state == ST_SYNCED &&
      (uint32_t)(millis() - t_diag) >= DIAG_REPORT_MS) {
    t_diag = millis();
    queueDiagnosticSnapshot(false);
  }
#endif

  if (millis() - t_report >= REPORT_MS) {
    t_report = millis();
    acc_sumsq = 0.0; acc_peak = 0.0f; acc_outpk = 0.0f; acc_n = 0; acc_clip = 0;
  }
}
