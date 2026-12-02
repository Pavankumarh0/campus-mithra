# Campus Mithra - camera (ESP32-CAM, GC2145)

The kiosk's eyes: an ESP32-CAM (AI-Thinker layout) with a GC2145 sensor,
wired to the kiosk's own ESP32. No Wi-Fi and no USB cable of its own: the
kiosk board passes the PC's camera commands to it and its pictures back, over
the kiosk's one USB cable.

## Wiring

| ESP32-CAM | Kiosk ESP32 (DevKit) |
|---|---|
| U0T (GPIO1) | GPIO34 (UART1 RX) |
| U0R (GPIO3) | GPIO13 (UART1 TX) |
| GND | GND |
| 5V | a 5 V supply (2 A), GND shared |

- Take the ESP32-CAM **off its USB programmer base** (ESP32-CAM-MB): the base
  drives U0T/U0R too.
- **IO0 must not be wired to GND** - that is only for flashing. With IO0 low the
  board waits to be flashed and never runs the camera.
- Do not power it from the kiosk board's 3V3: the camera and its LED need more
  than that regulator gives.
- Keep the two signal wires short (under 20 cm): they carry 921600 baud.

## Flash (on the bench, once)

On the programmer base (or a USB-serial adapter, IO0 to GND while flashing):

```powershell
cd camera
pio run -t upload          # COM18 here - never the kiosk's COM9
```

Then remove IO0 from GND, take it off the base and wire it to the kiosk.

## What the PC does with it

`pc_client.py` finds it through the kiosk at start (`--camera auto`) and
prints `camera: ESP32-CAM wired to the kiosk on COM9`. Without it the kiosk
works exactly as before (`camera off: ...`).

- **Welcome.** Twice a second (only while the kiosk is free) a small picture
  is checked for a face close to the kiosk. A visitor who walks up hears
  "Welcome to Campus Mithra! How can I help you today?" and the same in Kannada,
  once per visit, and gets a fresh chat. Never in the middle of a conversation.
  These pictures are looked at in memory and dropped.
- **Documents.** "Can you check this receipt?" or Features > Scan Document: a
  3-second countdown, the LED on, the sharper of two photos, shown in the chat
  bubble while it is read (OCR + the vision model) and checked against the
  knowledge base. Follow-up questions are answered from the document.
  Sensitive numbers are masked. The photo and what was read are kept in that
  visitor's chat, `server/chats/<chat>/`, on the kiosk PC only, and deleted
  after `CHAT_KEEP_DAYS` (7).

## Protocol

PC -> kiosk: `CAM:<command>`; the kiosk passes `<command>` to the camera and
sends its answers back as `CAM:<line>`, pictures as `CAMJPG:<n>` + n bytes. While
the kiosk speaks or records it answers `CAM:ERR:busy` instead.

| Command | Camera answers |
|---|---|
| `PING` | `PONG CAM` |
| `INFO` | `[cam] ready pid=0x2145 psram=yes ...` |
| `SNAP:<QQVGA\|QVGA\|VGA\|SVGA>,<quality>` | `JPG:<n>` then n bytes, or `ERR:<why>` |
| `LED:<0-255>` | (the white LED) |
| `FLIP:<h>,<v>` | (mirror / flip) |
