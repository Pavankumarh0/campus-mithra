"""The kiosk's eyes: the ESP32-CAM (GC2145) wired to the kiosk board (or, on the bench, on its own USB cable), or a USB
webcam, behind one small interface.

    cam, note = open_camera("auto", skip_port="COM9", esp=esp)   # None when there is no camera
    jpeg = cam.snap("QVGA", 60)                     # bytes, or None

VisitorWatcher looks for a face in small pictures, twice a second, and
reports when a visitor arrives (once per visit) and leaves. Pictures used
for this are looked at in memory and dropped: none is stored or sent anywhere.
"""
from __future__ import annotations

import threading
import time

import numpy as np

try:
    import cv2
except ImportError:                       # the kiosk still runs, just without eyes
    cv2 = None

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None


class SerialCam:
    """ESP32-CAM running camera/src/main.cpp."""
    kind = "esp32-cam"

    def __init__(self, port: str, baud: int = 921600):
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = port, baud, 0.2
        s.dtr = s.rts = False               # the ESP32-CAM-MB holds the board in reset on RTS
        s.open()
        self.ser, self.port, self.lock = s, port, threading.Lock()

    def _line(self, timeout: float) -> str | None:
        end, buf = time.time() + timeout, b""
        while time.time() < end:
            ch = self.ser.read(1)
            if not ch:
                continue
            if ch == b"\n":
                return buf.decode("ascii", "replace").strip()
            buf += ch
        return None

    def ping(self) -> bool:
        with self.lock:
            self.ser.reset_input_buffer()
            self.ser.write(b"PING\n")
            end = time.time() + 1.5
            while time.time() < end:
                line = self._line(0.5)
                if line == "PONG CAM":
                    return True
        return False

    def snap(self, size: str = "QVGA", quality: int = 60) -> bytes | None:
        with self.lock:
            self.ser.reset_input_buffer()
            self.ser.write(f"SNAP:{size},{quality}\n".encode())
            end = time.time() + 6
            while time.time() < end:
                line = self._line(1.0)
                if line is None:
                    continue
                if line.startswith("ERR:"):
                    return None
                if line.startswith("JPG:"):
                    n, data = int(line[4:]), b""
                    stop = time.time() + 10
                    while len(data) < n and time.time() < stop:
                        data += self.ser.read(n - len(data))
                    return data if len(data) == n else None
        return None

    def light(self, level: int) -> None:
        with self.lock:
            self.ser.write(f"LED:{max(0, min(255, int(level)))}\n".encode())

    def close(self) -> None:
        try:
            self.light(0)
            self.ser.close()
        except Exception:
            pass


class KioskCam:
    """The ESP32-CAM wired to the kiosk's own ESP32 (GPIO34/GPIO13): commands go
    down the kiosk's USB link as "CAM:<command>", answers come back as "CAM:<line>"
    and pictures as "CAMJPG:<n>" + bytes, which Esp32Link puts in cam_inbox for
    whoever is waiting here. The main loop keeps reading the link, so this
    only waits. The kiosk refuses (CAM:ERR:busy) while it speaks or records."""
    kind = "esp32-cam (via the kiosk)"

    def __init__(self, esp):
        self.esp, self.port = esp, f"the kiosk on {esp.port}"
        self.lock = threading.Lock()
        self.busy = False
        # Firmware before fw=2 cannot give small pictures (the GC2145 driver cannot
        # change size on the fly): ask it for full-size ones, which always work.
        self.scaled = False

    def _drain(self) -> None:
        while not self.esp.cam_inbox.empty():
            self.esp.cam_inbox.get_nowait()

    def _wait(self, timeout: float, pump: bool):
        """The next answer from the camera. pump: read the link ourselves (only
        before the main loop runs); the kiosk's own lines go to esp.pending."""
        import queue
        end = time.time() + timeout
        while time.time() < end:
            if pump and self.esp.cam_inbox.empty():
                line = self.esp._read_line(0.05)
                if line:
                    self.esp.pending.append(("line", line))
            try:
                return self.esp.cam_inbox.get(timeout=0.02 if pump else 0.1)
            except queue.Empty:
                continue
        return None

    def ping(self, pump: bool = True) -> bool:
        with self.lock:
            self._drain()
            self.esp._send("CAM:PING")
            end = time.time() + 2.5
            while time.time() < end:
                got = self._wait(end - time.time(), pump)
                if got and got[0] == "line" and got[1] == "PONG CAM":
                    self.esp._send("CAM:INFO")
                    end = time.time() + 1.5
                    while time.time() < end:
                        info = self._wait(end - time.time(), pump)
                        if info and info[0] == "line" and info[1].startswith("[cam]"):
                            self.scaled = "fw=2" in info[1]
                            break
                    return True
        return False

    def snap(self, size: str = "QVGA", quality: int = 60) -> bytes | None:
        if not self.scaled and size.upper() not in ("VGA", "SVGA"):
            size, quality = "SVGA", min(quality, 45)
        big = size.upper() in ("VGA", "SVGA")
        with self.lock:
            self._drain()
            self.busy = True
            try:
                self.esp._send(f"CAM:SNAP:{size},{int(quality)}")
                end = time.time() + (12 if big else 5)
                while time.time() < end:
                    got = self._wait(end - time.time(), pump=False)
                    if got is None:
                        break
                    if got[0] == "jpg":
                        data = got[1]
                        return data if data.startswith(bytes([0xFF, 0xD8])) else None   # a JPEG
                    if got[1].startswith("ERR"):
                        return None
            finally:
                self.busy = False
        return None

    def light(self, level: int) -> None:
        self.esp._send(f"CAM:LED:{max(0, min(255, int(level)))}")

    def close(self) -> None:
        try:
            self.light(0)
        except Exception:
            pass


class WebCam:
    """Any USB webcam Windows can open."""
    kind = "webcam"
    SIZES = {"QQVGA": 160, "QVGA": 320, "VGA": 640, "SVGA": 800, "HD": 1280}

    def __init__(self, index: int = 0):
        self.cap = None
        for api in (cv2.CAP_DSHOW, cv2.CAP_MSMF):
            cap = cv2.VideoCapture(index, api)
            if cap.isOpened() and cap.read()[0]:
                self.cap = cap
                break
            cap.release()
        if self.cap is None:
            raise OSError(f"webcam {index} could not be opened (in use by another app, "
                          "switched off, or blocked in Windows Settings > Privacy > Camera)")
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        self.lock, self.port = threading.Lock(), f"webcam {index}"

    def snap(self, size: str = "QVGA", quality: int = 60) -> bytes | None:
        with self.lock:
            for _ in range(2):                    # the driver keeps an old frame or two
                self.cap.grab()
            ok, frame = self.cap.read()
        if not ok:
            return None
        w = self.SIZES.get(size.upper(), 320)
        if frame.shape[1] > w:
            frame = cv2.resize(frame, (w, int(frame.shape[0] * w / frame.shape[1])), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
        return buf.tobytes() if ok else None

    def light(self, level: int) -> None:
        pass

    def close(self) -> None:
        self.cap.release()


def open_camera(spec: str = "auto", skip_port: str = "", esp=None):
    """"kiosk" (the ESP32-CAM wired to the kiosk board) / "COM18" (on its own
    USB cable, for the bench) / "webcam:0" / "auto" (kiosk, then USB, then
    webcam 0) / "off". Returns (camera or None, a line saying what happened)."""
    if cv2 is None:
        return None, "camera off: OpenCV is not installed (pip install opencv-python-headless<5)"
    spec = (spec or "auto").strip()
    if spec.lower() in ("off", "none", "no"):
        return None, "camera off"
    # Wired to the kiosk's ESP32 (the usual set-up): tried first in auto.
    if esp is not None and spec.lower() in ("auto", "kiosk"):
        cam = KioskCam(esp)
        if cam.ping(pump=True):
            return cam, f"camera: ESP32-CAM wired to {cam.port}"
        if spec.lower() == "kiosk":
            return None, ("camera off: the kiosk got no answer from the ESP32-CAM. Check U0T->GPIO34, "
                          "U0R<-GPIO13, GND, its 5 V, and that IO0 is not wired to GND")
    ports = [spec] if spec.lower() != "auto" else [
        p.device for p in (list_ports.comports() if list_ports else [])
        if p.device.upper() != (skip_port or "").upper() and ("CH340" in (p.description or "") or "CH910" in (p.description or "")
                                                             or "CP210" in (p.description or "") or "USB" in (p.description or ""))]
    for port in ports:
        try:
            cam = SerialCam(port)
        except Exception as exc:
            if spec.lower() != "auto":
                return None, f"camera off: {port}: {exc}"
            continue
        if cam.ping():
            return cam, f"camera: ESP32-CAM on {port}"
        cam.close()
        if spec.lower() != "auto":
            return None, (f"camera off: nothing answered on {port}. If the ESP32-CAM has IO0 wired to GND "
                          "for flashing, remove that wire and press RST.")
    if spec.lower() == "auto":
        try:
            return WebCam(0), "camera: webcam 0"
        except Exception as exc:
            return None, f"camera off: no ESP32-CAM answered and {exc}"
    return None, "camera off"


# --- pictures ------------------------------------------------------------------

def decode(jpeg: bytes):
    if not jpeg:
        return None
    return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)


def sharpness(img) -> float:
    """Variance of the Laplacian: under ~60 the text is a blur."""
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def brightness(img) -> float:
    return float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).mean())


def rgb565_thumbnail(jpeg: bytes, max_w: int, max_h: int) -> tuple[int, int, bytes] | None:
    """The photo shrunk for the kiosk's chat bubble: (w, h, little-endian RGB565)."""
    img = decode(jpeg)
    if img is None:
        return None
    h, w = img.shape[:2]
    k = min(max_w / w, max_h / h, 1.0)
    tw, th = max(1, int(w * k)), max(1, int(h * k))
    small = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
    b, g, r = (small[:, :, i].astype(np.uint16) for i in range(3))
    px = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
    return tw, th, px.astype("<u2").tobytes()


# --- the visitor watcher ---------------------------------------------------------

class VisitorWatcher:
    """Twice a second: is someone standing at the kiosk, facing it?

    poll() returns "arrived" once when a visitor walks up (a face, big enough
    to be close, in 2 of the last 3 pictures) and "left" once when nobody has
    been seen for LEAVE_S. While someone is using the kiosk (note_activity) the
    visit is kept open, so they are never greeted twice, and someone who walks
    up while a conversation is already going is not interrupted by a greeting.
    """
    PERIOD_S = 0.5
    LEAVE_S = 12.0          # nobody seen this long: the visit is over
    REGREET_S = 25.0        # a new visit sooner than this after the last is the same person
    MIN_FACE = 0.11         # face width / picture width: standing at the kiosk, not passing by

    def __init__(self, cam):
        self.cam = cam
        cascade = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        self.faces = cv2.CascadeClassifier(cascade)
        self.present, self.last_seen, self.last_left, self.last_activity = False, 0.0, 0.0, 0.0
        self.hits: list[bool] = []
        self.events: list[str] = []
        self.paused = threading.Event()
        self.stop = threading.Event()
        self.errors = 0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def note_activity(self) -> None:
        """The visitor is talking to the kiosk: they are here, the visit goes on."""
        self.last_activity = self.last_seen = time.time()
        if not self.present:
            self.present = True             # silently: they are already being helped

    def pause(self) -> None:
        self.paused.set()

    def resume(self) -> None:
        self.paused.clear()

    def poll(self) -> list[str]:
        out, self.events = self.events, []
        return out

    def _face_seen(self) -> bool | None:
        img = decode(self.cam.snap("QVGA", 50))
        if img is None:
            return None
        grey = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        w = grey.shape[1]
        found = self.faces.detectMultiScale(grey, scaleFactor=1.15, minNeighbors=5,
                                            minSize=(int(w * self.MIN_FACE), int(w * self.MIN_FACE)))
        return len(found) > 0

    def _run(self) -> None:
        while not self.stop.is_set():
            time.sleep(self.PERIOD_S)
            if self.paused.is_set():
                continue
            try:
                seen = self._face_seen()
            except Exception:
                seen = None
            if seen is None:
                self.errors += 1
                if self.errors in (10, 100):
                    print("  [camera] no picture from the camera - visitor greetings are paused")
                time.sleep(1.0)
                continue
            self.errors = 0
            now = time.time()
            self.hits = (self.hits + [seen])[-3:]
            if seen:
                self.last_seen = now
            if not self.present and sum(self.hits) >= 2:
                self.present = True
                engaged = now - self.last_activity < 20      # already talking: no greeting
                if not engaged and now - self.last_left > self.REGREET_S:
                    self.events.append("arrived")
                else:
                    self.events.append("returned")
            elif self.present and now - max(self.last_seen, self.last_activity) > self.LEAVE_S:
                self.present = False
                self.last_left = now
                self.hits = []
                self.events.append("left")

    def close(self) -> None:
        self.stop.set()
