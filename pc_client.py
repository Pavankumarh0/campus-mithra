"""Campus Mithra - the PC side of the kiosk.

Connects the ESP32 kiosk to the server. By default the kiosk's talk button and
the PC's microphone are the input: hold the button, speak, let go. The recording
then goes through Sarvam (speech to text) -> Gemma + RAG -> edge-tts, and the
answer is shown on the TFT and spoken on the MAX98357A.

    python pc_client.py                      kiosk button + PC mic (COM port auto-detected)
    python pc_client.py --esp32 COM9         same, explicit port
    python pc_client.py --button-mic kiosk   kiosk button + the kiosk's own INMP441
    python pc_client.py --pc-mic             fallback: PC earphone mic + Ctrl+Alt+4
    python pc_client.py --devices            list PC input devices and exit
    python pc_client.py --ask "hostel fees"  one text question, no microphone

Endpoints used:
    POST /api/transcribe       recording -> text (Sarvam)
    POST /api/ask              text -> answer + sources + audio_id (Gemma + RAG)
    GET  /api/audio/{id}.s16   the spoken answer, 16-bit 16 kHz for the I2S amp

The PC-mic device auto-pick and the Win32 hotkey are ported from the tested
implementations in "campus test/" (test_sarvam_stt.py, hotkey.py).
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import math
import os
import re
import sys
import threading
import time
import uuid
import wave
from ctypes import wintypes
from pathlib import Path
from server.grounding import context_signature
from server import smalltalk

import native_text

import numpy as np

ROOT = Path(__file__).resolve().parent
DEFAULT_SERVER = "http://127.0.0.1:8000"

# Optional device-key settings for the shared Campus Mithra Firestore content.
try:
    from dotenv import load_dotenv
    # The file wins over values a VS Code terminal copied in before it was edited.
    load_dotenv(ROOT / "kiosk" / ".env", override=True)
except ImportError:
    pass
TARGET_RATE = 16000          # what the server and Sarvam prefer
CHANNELS = 1
CHUNK = 1024

# Judged on RMS and clipping, never on peak alone: one stray spike pushes the
# peak to full scale without meaning anything, while a genuinely railed input
# both carries a large RMS and spends much of its time pinned at the limit.
RAILED_RMS = 8000
CLIPPED_FRACTION = 0.01
ALIVE_RMS = 2.0


# --------------------------------------------------------------------------- #
# Global hotkey (Windows, via RegisterHotKey)
# --------------------------------------------------------------------------- #

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x0001, 0x0002, 0x0004, 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY, PM_REMOVE = 0x0312, 0x0001

MODIFIERS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT,
             "shift": MOD_SHIFT, "win": MOD_WIN, "super": MOD_WIN}


class HotkeyError(RuntimeError):
    pass


def parse_hotkey(combo: str):
    mods, vk, label = 0, None, []
    for part in combo.lower().replace(" ", "").split("+"):
        if part in MODIFIERS:
            mods |= MODIFIERS[part]
            label.append(part)
        elif len(part) == 1 and (part.isalnum()):
            vk = ord(part.upper())
            label.append(part.upper())
        elif part.startswith("f") and part[1:].isdigit():
            vk = 0x70 + int(part[1:]) - 1
            label.append(part.upper())
        elif part == "space":
            vk, _ = 0x20, label.append("Space")
        else:
            raise HotkeyError(f"Cannot parse hotkey part {part!r} in {combo!r}")
    if vk is None:
        raise HotkeyError(f"No key found in {combo!r} (e.g. ctrl+alt+4)")
    return mods, vk, "+".join(label)


class HotkeyListener:
    """A system-wide hotkey that sets an Event each time it is pressed.

    RegisterHotKey binds the hotkey to the *calling thread* and posts WM_HOTKEY
    to that thread's message queue, so registration and the message pump must
    both live on the one thread -- hence everything inside _run().
    """

    def __init__(self, combo="ctrl+alt+4"):
        if sys.platform != "win32":
            raise HotkeyError("global hotkeys are implemented for Windows only")
        self.mods, self.vk, self.name = parse_hotkey(combo)
        self.pressed = threading.Event()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error = None
        self._thread = None

    def _run(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if not user32.RegisterHotKey(None, 1, self.mods | MOD_NOREPEAT, self.vk):
            err = ctypes.get_last_error()
            extra = " - another application already owns it" if err == 1409 else ""
            self._error = f"Windows refused to register {self.name} (error {err}{extra})."
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_HOTKEY:
                        self.pressed.set()
                else:
                    time.sleep(0.02)
        finally:
            user32.UnregisterHotKey(None, 1)

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        if self._error:
            raise HotkeyError(self._error)
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    def clear(self):
        self.pressed.clear()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


# --------------------------------------------------------------------------- #
# Microphone
# --------------------------------------------------------------------------- #

def list_input_devices(pa):
    devices = []
    for i in range(pa.get_device_count()):
        try:
            info = pa.get_device_info_by_index(i)
        except OSError:
            continue
        if int(info.get("maxInputChannels", 0)) < 1:
            continue
        try:
            host = pa.get_host_api_info_by_index(info["hostApi"])["name"]
        except OSError:
            host = "?"
        devices.append({"index": i, "name": str(info["name"]), "host_api": str(host),
                        "channels": int(info["maxInputChannels"]),
                        "rate": int(info["defaultSampleRate"])})
    return devices


def default_input_index(pa):
    try:
        return int(pa.get_default_input_device_info()["index"])
    except (OSError, KeyError):
        return None


def open_input_stream(pa, device_index, device_rate, callback=None):
    import pyaudio
    last = None
    for rate in dict.fromkeys((TARGET_RATE, device_rate)):
        try:
            return pa.open(format=pyaudio.paInt16, channels=CHANNELS, rate=rate,
                           input=True, input_device_index=device_index,
                           frames_per_buffer=CHUNK, stream_callback=callback), rate
        except OSError as exc:
            last = exc
    raise RuntimeError(
        f"Could not open device {device_index} at {TARGET_RATE} Hz or {device_rate} Hz.\n"
        f"  PortAudio said: {last}\n"
        "  Check the mic is plugged in, not in use elsewhere, and that\n"
        "  Settings > Privacy & security > Microphone allows desktop apps.")


def probe_level(pa, device, seconds=0.6, settle=0.25):
    """Record briefly and return (peak, rms, clipped_fraction), or None.

    The first buffers after opening a stream routinely carry a DC step or a
    one-sample spike, enough to make a good microphone look pinned at full
    scale, so `settle` worth of audio is discarded first.
    """
    try:
        stream, rate = open_input_stream(pa, device["index"], device["rate"])
    except (RuntimeError, OSError):
        return None
    try:
        frames = [stream.read(CHUNK, exception_on_overflow=False)
                  for _ in range(max(1, int(rate * (seconds + settle) / CHUNK)))]
        audio = np.frombuffer(b"".join(frames), dtype=np.int16)
        drop = int(rate * settle)
        if audio.size > drop + CHUNK:
            audio = audio[drop:]
        if audio.size == 0:
            return 0, 0.0, 0.0
        mag = np.abs(audio.astype(np.int32))
        return (int(mag.max()),
                float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))),
                float(np.count_nonzero(mag >= 32000) / mag.size))
    except OSError:
        return None
    finally:
        stream.stop_stream()
        stream.close()


# Names that mean "a mic you wear" versus "a mic built into the laptop". On a
# typical Realtek laptop, "Microphone (Realtek...)" is the 3.5 mm jack the wired
# earphones plug into and "Microphone Array (Realtek...)" is the built-in pair.
EARPHONE_HINTS = ("headset", "headphone", "earphone", "earbud", "hands-free", "handsfree",
                  "airpods", "buds", "bluetooth", "bt ", "usb audio", "jack")
BUILTIN_HINTS = ("array", "internal", "built-in", "builtin", "webcam", "camera")


def mic_kind(name):
    n = name.lower()
    if any(h in n for h in EARPHONE_HINTS):
        return "earphone"
    if any(h in n for h in BUILTIN_HINTS):
        return "built-in"
    return "jack"      # unlabelled Realtek "Microphone" = the headset jack


def pick_input_device(pa, devices, default_index):
    """Choose the earphone microphone, and make sure it is actually delivering audio.

    Preference: anything named like a headset/earphone, then the plain
    "Microphone" jack, and only then the laptop's built-in mic array. Each
    candidate is probed, because the Windows default cannot be trusted: a jack
    with nothing plugged in opens happily and records perfect silence.
    """
    skip = ("droidcam", "midi", "pc speaker", "sound mapper", "primary sound", "stereo mix")
    candidates = [d for d in devices if not any(s in d["name"].lower() for s in skip)] or devices
    # Windows lists every mic once per audio API (MME, DirectSound, WASAPI,
    # WDM-KS). MME is the most forgiving about sample rates, so probe only those
    # when there are any - it is the same microphone, and startup is 4x faster.
    mme = [d for d in candidates if d["host_api"] == "MME"]
    if mme:
        candidates = mme

    print("\nFinding a working microphone ...")
    scored = []
    for d in candidates:
        level = probe_level(pa, d)
        if level is None:
            continue
        peak, rms, clipped = level
        note = ("silent" if rms < ALIVE_RMS
                else "saturated" if rms > RAILED_RMS or clipped > CLIPPED_FRACTION
                else "ok")
        d["noise_rms"] = rms
        scored.append((d, rms, note))
        print(f"    [{d['index']:>2}] {d['name'][:32]:<32} {mic_kind(d['name']):<9} "
              f"rms {rms:>7.1f}  clip {clipped * 100:>4.0f}%  {note}")

    usable = [(d, r) for d, r, n in scored if n == "ok"]
    rank = {"earphone": 0, "jack": 1, "built-in": 2}
    if usable:
        best_kind = min(rank[mic_kind(d["name"])] for d, _ in usable)
        worn = [(d, r) for d, r in usable if rank[mic_kind(d["name"])] == best_kind]
        if best_kind < 2:
            chosen = max(worn, key=lambda dr: dr[1])[0]
            print(f"  Using the earphone mic: [{chosen['index']}] {chosen['name']}")
            return chosen
        print("  No earphone mic is producing sound - is the earphone plugged in, and is it")
        print("  enabled under Settings > System > Sound > Input?  Using the built-in mic for now.")
    if not usable:
        fallback = next(((d, r) for d, r, n in scored if n == "saturated"), None)
        if fallback is None:
            idx = default_index if default_index is not None else devices[0]["index"]
            chosen = next(d for d in devices if d["index"] == idx)
            print(f"  No device produced any audio. Falling back to [{chosen['index']}] {chosen['name']}.")
            print("  Check Windows mic privacy settings and the input volume.")
            return chosen
        chosen, rms = fallback
        print(f"  Only saturated inputs found; using [{chosen['index']}] {chosen['name']} (rms {rms:.0f}).")
        print("  Expect empty transcripts - turn that input's level down or pass --device.")
        return chosen

    # Honour the Windows default when it actually works, so a deliberately
    # configured mic beats whichever other device happens to be noisier now.
    for d, rms in usable:
        if d["index"] == default_index:
            print(f"  Using the Windows default: [{d['index']}] {d['name']}")
            return d
    chosen, rms = max(usable, key=lambda dr: dr[1])
    print(f"  Using [{chosen['index']}] {chosen['name']} (rms {rms:.0f})")
    return chosen


def choose_input_device(pa, args):
    """The PC mic to use: --device / --mic, else the best working one. None = no match."""
    devices = list_input_devices(pa)
    if not devices:
        print("No input devices found.")
        return None
    if args.device is None and not args.mic:
        return pick_input_device(pa, devices, default_input_index(pa))
    if args.device is not None:
        device = next((d for d in devices if d["index"] == args.device), None)
    else:
        named = [d for d in devices if args.mic.lower() in d["name"].lower()]
        device = next((d for d in named if d["host_api"] == "MME"), named[0] if named else None)
    if device is None:
        wanted = args.device if args.device is not None else args.mic
        print(f"No matching input device ({wanted}). Try --devices.")
        return None
    level = probe_level(pa, device)          # noise floor for end-of-speech detection
    device["noise_rms"] = level[1] if level else None
    print(f"Using [{device['index']}] {device['name']}  (idle rms {device['noise_rms'] or 0:.0f})")
    return device


class SpeechEndpointer:
    """Decides when the visitor has finished speaking, from audio level alone.

    Speech starts when the level stays clearly above the mic's idle noise floor
    for ~0.2 s, and ends after `silence_s` of quiet - long enough to ride over
    the natural pauses inside a sentence, short enough not to feel laggy. If
    nobody speaks within `no_speech_s`, it gives up rather than recording a
    silent room until the time limit.

    The noise floor comes from the startup mic probe, so there is no
    calibration delay after the wake chime, when visitors start talking at once.
    """

    def __init__(self, rate, frame, noise_rms, silence_s=1.2, no_speech_s=6.0,
                 ratio=3.0, min_rms=150.0, max_rms=3000.0, threshold=None):
        fs = frame / rate
        self.silence_frames = max(1, round(silence_s / fs))
        self.no_speech_frames = max(1, round(no_speech_s / fs))
        self.start_frames = max(1, round(0.2 / fs))
        floor = max(noise_rms or 0.0, 1.0)
        self.threshold = threshold or min(max_rms, max(min_rms, floor * ratio))
        self.floor = floor
        self.n = self.loud_run = self.quiet_run = 0
        self.started = False

    def push(self, rms):
        """Feed one frame's RMS. Returns 'waiting', 'speech', 'done' or 'no_speech'."""
        self.n += 1
        if not self.started:
            self.loud_run = self.loud_run + 1 if rms >= self.threshold else 0
            if self.loud_run >= self.start_frames:
                self.started = True
                return "speech"
            return "no_speech" if self.n >= self.no_speech_frames else "waiting"
        # Hysteresis: only clearly-quiet frames count towards the end, so a soft
        # word near the threshold doesn't cut the sentence off.
        self.quiet_run = self.quiet_run + 1 if rms < self.threshold * 0.7 else 0
        return "done" if self.quiet_run >= self.silence_frames else "speech"

    def level(self, rms):
        """0-100 for a level meter: the noise floor at 0, ~40 dB above it at 100."""
        return int(max(0, min(100, 50 * math.log10(max(rms, 1.0) / self.floor))))


def record(pa, device, max_seconds, hotkey, esp=None, auto_stop=True, threshold=None):
    """Record from the wake press until the visitor stops talking.

    Ends on whichever comes first: silence after speech (auto_stop), the hotkey
    pressed again, or max_seconds. Returns (samples, rate, reason) where reason
    is 'silence', 'key', 'max' or 'no_speech'.
    """
    stream, rate = open_input_stream(pa, device["index"], device["rate"])
    if hotkey:
        hotkey.clear()          # a press while opening belongs to the start
    ep = SpeechEndpointer(rate, CHUNK, device.get("noise_rms"), threshold=threshold)
    frames, reason, heard, last_meter = [], "max", False, 0.0
    how = "stops when you finish talking" if auto_stop else "press again to stop"
    print(f"\n>>> LISTENING - speak now ({how}; max {max_seconds}s)")
    try:
        for _ in range(math.ceil(rate * max_seconds / CHUNK)):
            if hotkey and hotkey.pressed.is_set():
                reason = "key"
                break
            data = stream.read(CHUNK, exception_on_overflow=False)
            frames.append(data)
            x = np.frombuffer(data, dtype=np.int16).astype(np.float32)
            rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
            state = ep.push(rms)

            now = time.time()
            if now - last_meter > 0.15:
                pct = ep.level(rms)
                bar = "#" * (pct // 5)
                print(f"    mic [{bar:<20}] {'hearing you' if ep.started else 'waiting...'}  ",
                      end="\r", flush=True)
                if esp:
                    esp.level(pct)
                last_meter = now

            if state == "speech" and not heard:
                heard = True
                if esp:
                    esp.status("hearing you")
            if auto_stop and state == "done":
                reason = "silence"
                break
            if auto_stop and state == "no_speech":
                reason = "no_speech"
                break
    except OSError as exc:
        raise RuntimeError(f"Microphone read failed mid-recording: {exc}") from exc
    finally:
        stream.stop_stream()
        stream.close()
        if esp:
            esp.level(0)
    audio = np.frombuffer(b"".join(frames), dtype=np.int16)
    print(f">>> STOPPED ({reason}) - captured {audio.size / rate:.1f}s" + " " * 30)
    return audio, rate, reason


class HeldMic:
    """The PC microphone, recorded only while the kiosk's talk button is held.

    The stream stays open between presses, because opening one takes long enough
    to lose the first word; audio that arrives while not recording is dropped.
    """

    TAIL_S = 0.2        # the driver delivers the last word slightly late

    def __init__(self, pa, device):
        self.pa, self.device = pa, device
        self.name = device["name"]
        self._lock = threading.Lock()
        self._frames, self._recording = [], False
        self._rms = 0.0
        # Quiet-room level; bounded so an odd startup probe can't flatten the wave.
        self._floor = min(400.0, max(30.0, device.get("noise_rms") or 100.0))
        self._stream, self.rate = None, TARGET_RATE
        self._open()

    def _on_audio(self, data, frame_count, time_info, status):
        import pyaudio
        with self._lock:
            if self._recording:
                self._frames.append(data)
                x = np.frombuffer(data, dtype=np.int16).astype(np.float32)
                self._rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
        return None, pyaudio.paContinue

    def _open(self):
        self._stream, self.rate = open_input_stream(
            self.pa, self.device["index"], self.device["rate"], self._on_audio)

    def _alive(self):
        try:
            return self._stream is not None and self._stream.is_active()
        except OSError:
            return False

    def start(self):
        if not self._alive():           # e.g. a headset was unplugged
            self.close()
            self._open()
        with self._lock:
            self._frames, self._recording, self._rms = [], True, 0.0

    def stop(self):
        """Finish the recording. Returns int16 samples at TARGET_RATE."""
        time.sleep(self.TAIL_S)
        with self._lock:
            self._recording = False
            data, self._frames = b"".join(self._frames), []
        audio, rate = resample(np.frombuffer(data, dtype=np.int16), self.rate)
        if rate != TARGET_RATE:
            raise RuntimeError(f"the mic runs at {rate} Hz: pip install scipy to convert it")
        return audio

    def level(self):
        """How loud the visitor is right now, 0-100, for the kiosk's wave."""
        return int(max(0, min(100, 70 * math.log10(max(self._rms, 1.0) / self._floor))))

    def cancel(self):
        with self._lock:
            self._recording, self._frames = False, []

    def close(self):
        if self._stream is not None:
            try:
                self._stream.close()
            except OSError:
                pass
            self._stream = None


def resample(audio, rate):
    if rate == TARGET_RATE or audio.size == 0:
        return audio, rate
    try:
        from scipy.signal import resample_poly
    except ImportError:
        print(f"  note: sending at native {rate} Hz (scipy not installed)")
        return audio, rate
    g = math.gcd(TARGET_RATE, rate)
    out = resample_poly(audio.astype(np.float32), TARGET_RATE // g, rate // g)
    return np.clip(out, -32768, 32767).astype(np.int16), TARGET_RATE


def wav_bytes(audio, rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(audio.tobytes())
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# ESP32 display + speaker (USB serial)
# --------------------------------------------------------------------------- #

BAUD = 921600    # must match SERIAL_BAUD in firmware/include/config.h

# USB-serial bridges used on ESP32 DevKit boards, by (vid, pid).
KNOWN_BRIDGES = {
    (0x10C4, 0xEA60): "Silicon Labs CP2102",
    (0x1A86, 0x7523): "WCH CH340",
    (0x1A86, 0x55D4): "WCH CH9102",
    (0x0403, 0x6001): "FTDI FT232",
    (0x303A, 0x1001): "Espressif native USB",
}


SITE_URL = os.getenv("PUBLIC_SITE_URL", "https://campus-mithra.vercel.app").rstrip("/")


def site_link(url):
    """Every link a visitor gets points at the deployed site (PUBLIC_SITE_URL),
    whichever address the campus API answered from."""
    return re.sub(r"^https?://[^/]+", SITE_URL, url or "")


def autodetect_esp32_port():
    from serial.tools import list_ports
    found = [p.device for p in list_ports.comports() if (p.vid, p.pid) in KNOWN_BRIDGES]
    return found[0] if len(found) == 1 else None


class Esp32Link:
    """Link to firmware/src/main.cpp over USB serial.

    One byte stream carries text lines (status, credits, logs) and binary
    packets announced by a header line ("MIC:<n>" / "RAW:<n>" followed by n raw
    bytes). Everything is read through one buffer, so a packet can never be
    half-consumed as text.

    Opening a COM port normally pulses DTR/RTS, which resets an ESP32; both are
    held low before opening so a running board keeps running.
    """

    def __init__(self, port, baud=BAUD, verbose=False):
        import serial
        self.port, self.verbose, self.stopped = port, verbose, ""
        self._rx = bytearray()
        self.pending = []           # events read while waiting, for the main loop
        self.cancellable = False    # button mode: STOP / a new press cancels the answer
        self.mode = "chat"          # "planner": Features > AI Planner is open on the kiosk
        self.plan_session = ""      # the planner's memory on the server, one per visitor
        self.cam = None             # camera_link: the ESP32-CAM or a webcam, if there is one
        self.watcher = None         # camera_link.VisitorWatcher: greets a visitor who walks up
        import queue
        self.cam_inbox = queue.Queue()   # the camera's answers, passed on by the kiosk (CAM:, CAMJPG:)
        self._wlock = threading.Lock()   # the watcher's thread sends too
        self.ser = serial.Serial()
        self.ser.port, self.ser.baudrate, self.ser.timeout = port, baud, 0.05
        self.ser.dtr = False
        self.ser.rts = False
        try:
            self.ser.open()
        except serial.SerialException as exc:
            hint = ""
            if "Access is denied" in str(exc) or "PermissionError" in str(exc):
                hint = ("\n  Another program has the port. Close `pio device monitor`, "
                        "the VS Code serial monitor, or any other script using it.")
            raise RuntimeError(f"Could not open {port}: {exc}{hint}") from exc

    # --- low level -------------------------------------------------------------

    def _send(self, line):
        payload = line.replace("\r", " ").replace("\n", " ")
        with self._wlock:
            self.ser.write((payload + "\n").encode("utf-8", errors="replace"))
            self.ser.flush()

    def _fill(self):
        chunk = self.ser.read(max(1, self.ser.in_waiting))
        if chunk:
            self._rx += chunk
        return bool(chunk)

    def _read_line(self, timeout):
        deadline = time.time() + timeout
        while True:
            i = self._rx.find(b"\n")
            if i >= 0:
                line = bytes(self._rx[:i])
                del self._rx[:i + 1]
                line = line.decode("ascii", errors="replace").strip()
                # The camera's traffic, passed on by the kiosk, goes to camera_link.KioskCam
                # whoever is reading; everyone else only ever sees the kiosk's own lines.
                if line.startswith("CAMJPG:"):
                    try:
                        n = int(line[7:])
                    except ValueError:
                        continue
                    self.cam_inbox.put(("jpg", self._read_exact(n, timeout=5.0)))
                    continue
                if line.startswith("CAM:"):
                    self.cam_inbox.put(("line", line[4:]))
                    continue
                return line
            if time.time() >= deadline:
                return None
            self._fill()

    def _read_exact(self, n, timeout=3.0):
        deadline = time.time() + timeout
        while len(self._rx) < n and time.time() < deadline:
            self._fill()
        data = bytes(self._rx[:n])
        del self._rx[:n]
        return data

    def _readline(self):
        return self._read_line(0.2) or ""

    def discard_input(self):
        if self.cam is not None and getattr(self.cam, "busy", False):
            return                  # a picture is on its way: do not cut it in half
        self.ser.reset_input_buffer()
        self._rx.clear()

    def next_event(self, timeout=0.2):
        """('line', text) | ('mic', pcm_bytes) | ('raw', bytes) | None on timeout."""
        if self.pending:
            return self.pending.pop(0)
        line = self._read_line(timeout)
        if line is None:
            return None
        if line.startswith(("MIC:", "RAW:")):
            try:
                n = int(line[4:])
            except ValueError:
                return ("line", line)
            return (line[:3].lower(), self._read_exact(n))
        return ("line", line)

    # --- commands --------------------------------------------------------------

    def ping(self):
        for _ in range(2):
            self.discard_input()
            self._send("PING")
            deadline = time.time() + 2.5
            while time.time() < deadline:
                if self._readline() == "PONG":
                    return True
            time.sleep(2.0)         # maybe it was booting
        return False

    def question(self, text): self._send(f"Q:{text}")
    def answer(self, text): self._send(f"A:{text}")
    def source(self, files): self._send(f"R:{files}")
    def qr(self, url, label=""):
        # QR:<url>|<label>; the label is display text, so it cannot carry a "|" or a newline
        label = re.sub(r"[|\r\n]+", " ", label).strip()[:120]
        self._send(f"QR:{url}|{label}" if label else f"QR:{url}")
    def image(self, kind, pages, rows, timeout=3.0):
        """Show pages drawn by native_text ("Q" question, "A" answer).
        False = the kiosk could not (older firmware, no memory): use text."""
        self.discard_input()
        data = b"".join(pages)
        self._send(f"IMG:{kind},{len(pages)},{rows},{len(data)}")
        sent, deadline = False, time.time() + timeout
        while time.time() < deadline:
            line = self._read_line(0.2) or ""
            if line == "IMG:GO" and not sent:
                self.ser.write(data)
                self.ser.flush()
                sent, deadline = True, time.time() + timeout
            elif line == "IMG:OK":
                return True
            elif line.startswith(("IMG:NO", "ERR:")):
                print(f"           (kiosk could not show the script: {line})")
                return False
        return False

    def picture(self, jpeg, timeout=3.0):
        """The photo the visitor showed the camera, in the chat bubble ("You
        showed me", then "Reading it..."). False = older firmware, or no picture."""
        import camera_link
        thumb = camera_link.rgb565_thumbnail(jpeg, 150, 130)
        if not thumb:
            return False
        w, h, data = thumb
        self.discard_input()
        self._send(f"PIC:{w},{h},{len(data)}")
        sent, deadline = False, time.time() + timeout
        while time.time() < deadline:
            line = self._read_line(0.2) or ""
            if line == "PIC:GO" and not sent:
                self.ser.write(data)
                self.ser.flush()
                sent, deadline = True, time.time() + timeout
            elif line == "PIC:OK":
                return True
            elif line.startswith(("PIC:NO", "ERR:")):
                return False
        return False

    def choose(self, question, options, timeout=15.0, default=0):
        """Tiles on the kiosk ("Explain it in which language?" English / Kannada /
        Hindi); the index tapped, or `default` when nobody taps in time.
        The talk button pressed meanwhile cancels (Cancelled), like STOP."""
        opts = [re.sub(r"[|\r\n]+", " ", o)[:22] for o in options][:3]
        self._send("CHOOSE:" + re.sub(r"[|\r\n]+", " ", question)[:90] + "|" + "|".join(opts))
        end, last_hb = time.time() + timeout, time.time()
        while time.time() < end:
            if time.time() - last_hb > 2.0:
                self.heartbeat()
                last_hb = time.time()
            ev = self.next_event(0.1)
            if ev is None or ev[0] != "line":
                continue
            line = ev[1]
            if line.startswith("CHOSE:"):
                try:
                    return max(0, min(len(opts) - 1, int(line[6:])))
                except ValueError:
                    continue
            if line == "REC:START" or line == "CANCEL":
                if line == "REC:START":
                    self.pending.append(ev)
                raise Cancelled("new question" if line == "REC:START" else "stopped")
            if line.startswith(("MODE:", "FEAT:", "RFID:")):
                self.pending.append(ev)
        return default

    def pending_qr(self, url, label=""):
        """What the SHOW QR button opens for the current answer ("" = no QR, the button goes)."""
        label = re.sub(r"[|\r\n]+", " ", label).strip()[:120]
        self._send(f"QU:{url}|{label}" if label else f"QU:{url}")

    def listening(self, prompt=""): self._send(f"L:{prompt}")
    def status(self, text): self._send(f"S:{text[:30]}")
    def clear(self): self._send("CLR")
    def beep(self): self._send("BEEP")
    def heartbeat(self): self._send("HB")
    def idle(self): self._send("IDLE")      # the kiosk may accept a new button press
    def volume(self, pct): self._send(f"VOL:{max(0, min(100, int(pct)))}")
    def test_record(self, ms): self._send(f"MICREC:{int(ms)}")

    def level(self, pct):
        # No flush: these go out ~7 times a second and must never stall the mic loop.
        self.ser.write(f"M:{max(0, min(100, int(pct)))}\n".encode())

    def play(self, pcm: bytes, bytes_per_second=32000):
        """Stream the spoken answer (16-bit 16 kHz by default) to the speaker.
        Blocks until it has finished playing. Returns (ok, message).

        The ESP32 grants credit ("C:<n>") as room frees up in its buffer, and
        audio is only ever sent against credit, so nothing can overflow.
        """
        if not pcm:
            return True, "no audio"
        # Drop replies to earlier commands, so a stale line can't be mistaken
        # for this transfer's DONE or ERR.
        time.sleep(0.05)
        self.discard_input()
        self._send(f"AUD:{len(pcm)}")
        sent, credit = 0, 0
        deadline = time.time() + len(pcm) / bytes_per_second + 20
        while time.time() < deadline:
            if credit > 0 and sent < len(pcm):
                n = min(credit, len(pcm) - sent, 4096)
                self.ser.write(pcm[sent:sent + n])
                sent += n
                credit -= n
                continue
            line = self._read_line(0.2)
            if not line:
                continue
            if line.startswith("C:"):
                credit += int(line[2:] or 0)
            elif line.startswith("DONE:"):
                played, gaps, *why = (line[5:].split(",") + ["0"])
                self.stopped = why[0] if why and why[0] in ("stopped", "qr") else ""
                note = f"{int(played) / bytes_per_second:.1f}s"
                if int(gaps):
                    note += f", {gaps} gap(s)"
                return True, note
            elif line.startswith("ERR:"):
                return False, line[4:]
            elif line.startswith(("CHOSE:", "FEAT:", "RFID:")):
                self.pending.append(("line", line))     # a tap while speaking: not lost
            elif self.verbose:
                print(f"    {line}")
        return False, f"timed out ({sent}/{len(pcm)} bytes sent)"

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass


def connect_esp32(port, volume=None):
    """Open the ESP32 link, or return None (the client keeps working without it)."""
    if port and port.lower() == "none":
        return None
    try:
        import serial  # noqa: F401
    except ImportError:
        print("  ESP32: pyserial is not installed (pip install pyserial) - continuing without it.")
        return None
    if not port:
        port = autodetect_esp32_port()
        if not port:
            print("  ESP32: none detected - continuing with PC audio. Use --esp32 COM9 to force.")
            return None
    try:
        link = Esp32Link(port)
    except RuntimeError as exc:
        print(f"  ESP32: {exc}\n  Continuing with PC audio.")
        return None
    if not link.ping():
        print(f"  ESP32: {port} opened but the board did not answer PING.\n"
              "    Is firmware/ flashed?  (cd firmware && pio run -t upload)")
        link.close()
        return None
    if volume is not None:
        link.volume(volume)
    link.clear()
    print(f"  ESP32: connected on {port}")
    return link


# --------------------------------------------------------------------------- #
# Server
# --------------------------------------------------------------------------- #

_http_client = None


def http():
    """One shared connection: setting up a new httpx client takes about 0.3 s,
    every time, which a visitor waits for several times per question."""
    global _http_client
    if _http_client is None:
        import httpx
        _http_client = httpx.Client()
    return _http_client


def show_native(esp, kind, question, answer, lang):
    """Kannada or Hindi text in its own script on the kiosk. False = not shown."""
    if not native_text.needed(answer if kind == "A" else question):
        return False
    try:
        pages, rows = (native_text.answer_pages(question, answer, lang) if kind == "A"
                       else native_text.question_page(question, lang))
        return esp.image(kind, pages, rows)
    except Exception as exc:            # the Latin-letter text still works
        print(f"           (native script not shown: {exc})")
        return False


class Cancelled(Exception):
    """The visitor pressed STOP, or the talk button again, while Mithra was thinking."""


def wait_or_cancel(esp, fn, *args, **kwargs):
    """fn(*args) - in button mode on a worker thread, while the kiosk is
    watched: "CANCEL" (STOP tapped while thinking) or "REC:START" (the button
    pressed again, to ask something new) raise Cancelled at once. The worker's
    late result is simply dropped. Other modes call fn directly."""
    if esp is None or not getattr(esp, "cancellable", False):
        return fn(*args, **kwargs)
    box = {}

    def run():
        try:
            box["result"] = fn(*args, **kwargs)
        except BaseException as exc:          # handed back to the caller below
            box["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    last_hb = time.time()
    while worker.is_alive():
        if time.time() - last_hb > 2.0:       # the kiosk shows "PC offline" without these
            esp.heartbeat()
            last_hb = time.time()
        ev = esp.next_event(0.05)
        if ev is None or ev[0] != "line":
            continue
        line = ev[1]
        if line == "CANCEL":
            raise Cancelled("stopped")
        if line == "REC:START":
            esp.pending.append(ev)            # the main loop starts listening
            raise Cancelled("new question")
        if line.startswith(("RFID:", "MODE:", "FEAT:")):
            esp.pending.append(ev)
        elif line.startswith(("[esp]", "ERR")):
            print(f"  kiosk: {line}")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def deliver(result, server, esp=None, play=True, pc_audio=False, question=""):
    """Print the answer, put it on the TFT, and speak it.

    With an ESP32 connected the answer is spoken on the kiosk speaker; the PC
    speakers are used only when there is no ESP32, or with --pc-audio.
    """
    answer = result.get("answer", "")
    sources = result.get("sources") or []
    print(f"  mithra > {answer}")
    if result.get("language", "en") != "en":
        print(f"           (en) {result.get('answer_en', '')}")
    if sources:
        how = " (read directly from the knowledge base - Gemma was unavailable)" \
            if result.get("via") == "kb-direct" else ""
        print(f"           referred: {', '.join(sources)}{how}")
    elif not result.get("in_scope"):
        print("           referred: (nothing in the knowledge base)")
    if result.get("qr_url"):
        print(f"           phone link: {result['qr_url']}")
    if esp:
        esp.source(", ".join(sources))     # before the answer, so it draws once
        if not show_native(esp, "A", question, answer, result.get("language", "en")):
            esp.answer(result.get("answer_display") or answer)   # the TFT's fonts are Latin only
        # Every answer sets SHOW QR: its own link, or none - never the previous answer's.
        esp.pending_qr(result.get("qr_url") or "", result.get("qr_label", ""))
    if not (play and result.get("audio_id")):
        if esp:
            esp.status("ready")
        return
    if esp:
        # 16-bit 16 kHz for the MAX98357A (the server's .s16 format)
        pcm = wait_or_cancel(esp, fetch_audio, server, result["audio_id"], "s16")
        if pcm:
            esp.stopped = ""
            speaking = None
            if pc_audio:            # at the same time as the kiosk, not after it
                speaking = threading.Thread(target=play_pcm, args=(pcm,), daemon=True)
                speaking.start()
            ok, note = esp.play(pcm, bytes_per_second=32000)
            if speaking:
                speaking.join(timeout=len(pcm) / 32000 + 5)
            print(f"           (spoken on the kiosk speaker: {note})" if ok
                  else f"           (kiosk speaker failed: {note})")
    else:
        play_answer(server, result["audio_id"])


def fetch_audio(server, audio_id, ext):
    import httpx
    try:
        r = http().get(f"{server}/api/audio/{audio_id}.{ext}", timeout=120)
    except httpx.RequestError as exc:
        print(f"           (no audio: {exc})")
        return None
    if r.status_code != 200:
        # 503 here means text-to-speech failed; the server needs internet for edge-tts.
        print(f"           (no audio: HTTP {r.status_code} - is the server online for edge-tts?)")
        return None
    return r.content


def play_pcm(pcm, rate=16000):
    """Play 16-bit mono samples on the PC speakers (blocks until done)."""
    try:
        import pyaudio
        pa = pyaudio.PyAudio()
        try:
            out = pa.open(format=pyaudio.paInt16, channels=1, rate=rate, output=True)
            out.write(pcm)
            time.sleep(out.get_output_latency() + 0.1)
            out.stop_stream()
            out.close()
        finally:
            pa.terminate()
    except Exception as exc:
        print(f"           (PC speakers failed: {exc})")


def play_answer(server, audio_id):
    data = fetch_audio(server, audio_id, "mp3")
    if not data:
        return
    path = ROOT / "server" / "debug" / "last_answer.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if sys.platform != "win32":
        print(f"           (saved to {path})")
        return
    # winsound only plays WAV, so play the mp3 through WPF's MediaPlayer, and
    # wait exactly as long as the clip lasts rather than a fixed delay.
    import subprocess
    script = (
        "Add-Type -AssemblyName presentationCore; "
        "$p = New-Object System.Windows.Media.MediaPlayer; "
        f"$p.Open([uri]'{path}'); "
        "$n = 0; while (-not $p.NaturalDuration.HasTimeSpan -and $n -lt 100) "
        "{ Start-Sleep -Milliseconds 50; $n++ }; "
        "$p.Play(); "
        "if ($p.NaturalDuration.HasTimeSpan) "
        "{ Start-Sleep -Milliseconds ([int]$p.NaturalDuration.TimeSpan.TotalMilliseconds + 300) } "
        "else { Start-Sleep -Seconds 10 }; "
        "$p.Close()"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       timeout=90, capture_output=True)
    except Exception:
        print(f"           (could not play; saved to {path})")


def ask_text(server, question, session, language="en", style="mixed"):
    body = {"question": question, "session": session}
    if language != "en":
        body.update(language=language, style=style)   # answered the way it was asked
    r = http().post(f"{server}/api/ask", json=body, timeout=180)
    r.raise_for_status()
    return r.json()


# --- the camera: greeting visitors and reading documents ------------------------

GREETING_EN = "Welcome to Campus Mithra! How can I help you today?"
GREETING_KN = "ಕ್ಯಾಂಪಸ್ ಮಿತ್ರಾಗೆ ಸ್ವಾಗತ! ಇಂದು ನಾನು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಬಹುದು?"
_GREETING_PCM: dict[str, bytes] = {}

# "check this receipt", "can you read my admission form", "what does this notice say"
DOC_INTENT = re.compile(
    r"\b(look at|read|check|scan|see|understand|explain|verify|what (?:is|does)|what's|tell me about|help me with)\b"
    r".{0,30}\b(this|my|the|these)\s+(?:\w+\s+){0,2}(document|receipt|paper|papers|letter|certificate|form|marks ?card|"
    r"challan|bill|notice|admit card|hall ticket|id card|slip|circular|offer letter|allotment)\b"
    r"|\bcan you see (?:this|it|my)\b|\bshow(?:ing)? you (?:a|my|this|the)\b", re.I)


def spoken(server, text, lang="en"):
    """Speech for a fixed sentence, made once and reused (greeting, prompts)."""
    key = f"{lang}:{text}"
    if key not in _GREETING_PCM:
        r = http().post(f"{server}/api/speak", json={"text": text, "language": lang}, timeout=60)
        r.raise_for_status()
        aid = r.json().get("audio_id")
        _GREETING_PCM[key] = (fetch_audio(server, aid, "s16") if aid else None) or b""
    return _GREETING_PCM[key]


def greeting_audio(server, lang):
    """The greeting's speech, made once and reused for every visitor."""
    return spoken(server, GREETING_EN if lang == "en" else GREETING_KN, lang)


LANG_CODES = ("en", "kn", "hi")
LANG_NAMES = ("English", "Kannada", "Hindi")
LANG_PROMPT = "Which language should I explain it in? Tap English, Kannada or Hindi."


def choose_language(server, esp, default="en", play=True):
    """The tiles, and the question said aloud; the language code chosen.
    No tap within 15 seconds: the language the visitor spoke in."""
    default = default if default in LANG_CODES else "en"
    esp._send("CHOOSE:Explain it in which language?|" + "|".join(LANG_NAMES))
    if play:
        try:
            pcm = spoken(server, LANG_PROMPT)
            if pcm:
                esp.stopped = ""
                esp.play(pcm, bytes_per_second=32000)
        except Exception as exc:
            print(f"  (language prompt not spoken: {exc})")
    for ev in list(esp.pending):                  # tapped while the prompt was spoken
        if ev[0] == "line" and ev[1].startswith("CHOSE:"):
            esp.pending.remove(ev)
            return LANG_CODES[max(0, min(2, int(ev[1][6:] or 0)))]
    return LANG_CODES[esp.choose("Explain it in which language?", LANG_NAMES, 15.0, LANG_CODES.index(default))]


def greet_visitor(server, esp, args):
    """A visitor walked up: a fresh chat for them, and a welcome in English and Kannada."""
    args.session = f"kiosk-{uuid.uuid4().hex[:8]}"            # their own conversation memory
    if esp.mode == "planner":
        esp.plan_session = f"kiosk-plan-{uuid.uuid4().hex[:8]}"
    print(f"\n  [camera] visitor at the kiosk - welcome (chat {args.session})")
    esp.pending_qr("")                     # not the last visitor's QR
    if not show_native(esp, "A", "", f"{GREETING_EN}\n{GREETING_KN}", "kn"):
        esp.answer(GREETING_EN)
    esp.status("welcome")
    if args.no_audio:
        esp.status("ready")
        return
    try:
        for lang in ("en", "kn"):
            pcm = greeting_audio(server, lang)
            if pcm:
                esp.stopped = ""
                esp.play(pcm, bytes_per_second=32000)
            if esp.stopped:            # STOP, or the talk button: they want to talk
                break
    except Exception as exc:
        print(f"  [camera] greeting not spoken: {exc}")
    esp.status("ready")


def scan_document(server, esp, question, session, lang="en", style="mixed", play=True, pc_audio=False):
    """Photograph the document the visitor holds up, read it, check it against
    the college information and explain it; the photo is kept in their chat."""
    cam, watcher = esp.cam, esp.watcher
    if cam is None:
        result = {"answer": "My camera is not connected right now, so I can't read documents. "
                            "You can still ask me anything about BIET.", "in_scope": False}
        deliver(result, server, esp, play, pc_audio, question)
        return
    if watcher:
        watcher.pause()
    try:
        esp.answer("Hold your document flat in front of the camera, about 25 cm away, in good light. "
                   "Keep it still - taking the photo in 3 seconds.")
        for n in (3, 2, 1):
            esp.status(f"photo in {n}")
            esp.beep()
            wait_or_cancel(esp, time.sleep, 1.0)
        import camera_link
        cam.light(70)                          # the ESP32-CAM's white LED, for the document
        time.sleep(0.25)
        shots = []
        for _ in range(2):                     # the sharper of two
            jpeg = wait_or_cancel(esp, cam.snap, "SVGA", 88)
            img = camera_link.decode(jpeg)
            if img is not None:
                shots.append((camera_link.sharpness(img), camera_link.brightness(img), jpeg))
        cam.light(0)
        if not shots:
            esp.status("camera error")
            deliver({"answer": "I couldn't get a picture from the camera. Please try again in a moment.",
                     "in_scope": False}, server, esp, play, pc_audio, question)
            return
        sharp, light, jpeg = max(shots)
        print(f"  [camera] document photo: {len(jpeg) // 1024} KB, sharpness {sharp:.0f}, brightness {light:.0f}")
        if light < 30:
            deliver({"answer": "It's too dark for me to read. Please hold the document in better light and ask again.",
                     "in_scope": False}, server, esp, play, pc_audio, question)
            return
        esp.picture(jpeg)                      # "You showed me" + the photo
        # The visitor picks the language of the explanation; it is then given
        # in that language only (Kannada and Hindi in their own script, not mixed).
        lang = choose_language(server, esp, lang, play)
        style = "native" if lang != "en" else "mixed"
        print(f"  [camera] explaining in {LANG_NAMES[LANG_CODES.index(lang)]}")
        esp.picture(jpeg)                      # back to the photo while it is read
        esp.status("READING")
        result = wait_or_cancel(esp, read_document, server, jpeg, session, question, lang, style)
        doc = result.get("document") or {}
        if doc:
            print(f"  [camera] {doc.get('kind')}: {doc.get('summary')}  (saved: {result.get('photo')})")
        deliver(result, server, esp, play, pc_audio, question)
    finally:
        try:
            cam.light(0)
        except Exception:
            pass
        if watcher:
            watcher.note_activity()
            watcher.resume()


def read_document(server, jpeg, session, question, lang="en", style="mixed"):
    r = http().post(f"{server}/api/vision", files={"file": ("document.jpg", jpeg, "image/jpeg")},
                    data={"session": session, "question": question, "language": lang, "style": style}, timeout=120)
    r.raise_for_status()
    return r.json()


def standalone(server, session, text):
    """The question with "it" / "there" / "and for ECE?" filled in from this
    session's conversation (the server remembers it); unchanged on any error."""
    try:
        r = http().post(f"{server}/api/memory/standalone", json={"session": session, "text": text}, timeout=15)
        r.raise_for_status()
        return r.json().get("question") or text
    except Exception:
        return text


def remember(server, session, question, answer):
    """An answer from the campus platform, kept in the conversation too."""
    try:
        http().post(f"{server}/api/memory/remember",
                    json={"session": session, "text": question, "answer": answer[:2000]}, timeout=5)
    except Exception:
        pass


def agent_turn(server, text, session, language="en", style="mixed"):
    """AI Planner: one turn of the visitor's multi-step plan (server/agent.py)."""
    body = {"text": text, "session": session or "kiosk-plan", "language": language, "style": style}
    r = http().post(f"{server}/api/agent", json=body, timeout=180)
    r.raise_for_status()
    return r.json()


def set_kiosk_mode(esp, server, mode):
    """The kiosk's Features menu: "planner" starts a fresh plan for a new visitor."""
    mode = "planner" if mode == "planner" else "chat"
    if mode == esp.mode and (mode == "chat" or esp.plan_session):
        return
    if esp.plan_session:                      # the last visitor's tasks are not kept
        try:
            http().post(f"{server}/api/agent", json={"session": esp.plan_session, "reset": True}, timeout=10)
        except Exception:
            pass
    esp.mode = mode
    esp.plan_session = f"kiosk-plan-{uuid.uuid4().hex[:8]}" if mode == "planner" else ""
    print(f"\n  [features] {'AI Planner on' if mode == 'planner' else 'back to questions'}")


def understand(server, text):
    """A typed question in any kiosk language (Kannada, Hindi, English, or a
    Kanglish/Hinglish mix): its language, English for the campus search and
    Gemma, and a Latin-script copy for the TFT. English as-is if that fails."""
    try:
        r = http().post(f"{server}/api/understand", json={"text": text}, timeout=30)
        r.raise_for_status()
        return r.json()
    except Exception:
        return {"language": "en", "english": text, "display": text}


def transcribe(server, audio, rate):
    """Speech to text on the server. Returns the /api/transcribe JSON."""
    files = {"file": ("q.wav", wav_bytes(audio, rate), "audio/wav")}
    r = http().post(f"{server}/api/transcribe", files=files, timeout=120)
    r.raise_for_status()
    return r.json()


def handle_question(server, question, session, esp, play, pc_audio, heard=None):
    """Question text in -> answer on screen and speaker out.

    heard is the /api/transcribe reply for a spoken question; it already says
    which language it was in. The campus search and Gemma work in English; the
    answer comes back in the visitor's language.
    """
    q = heard if heard and "english" in heard else wait_or_cancel(esp, understand, server, question)
    lang, english = q.get("language", "en"), q.get("english") or question
    style = q.get("style", "mixed")      # Kanglish/Hinglish, or plain Kannada/Hindi
    print(f"\n  you    > {question}")
    if lang != "en" or english != question:
        print(f"           ({lang}) {english}")
    if esp:
        if not show_native(esp, "Q", question, "", lang):
            esp.question(q.get("display") or question)   # shown now, while the answer is prepared
    t0 = time.time()
    if esp and esp.mode != "planner" and DOC_INTENT.search(english):
        # "Can you check this receipt?" - read the document held up to the camera.
        scan_document(server, esp, english, session, lang, style, play, pc_audio)
        return
    if esp and esp.mode == "planner":
        # Features > AI Planner: the request becomes tasks, a checked journey and a QR.
        result = wait_or_cancel(esp, agent_turn, server, english, esp.plan_session, lang, style)
        print(f"           ({time.time() - t0:.1f}s) planner: {result.get('stage')}, tasks {result.get('tasks')}")
        deliver(result, server, esp, play, pc_audio, question)
        if result.get("qr_url") and result.get("qr_auto") and not getattr(esp, "stopped", ""):
            esp.qr(result["qr_url"], result.get("qr_label", ""))
        return
    # Like a normal chatbot, the conversation is remembered (server/memory.py):
    # "where is it?" after asking about the library searches for the library.
    full = english if smalltalk.kind(english) else wait_or_cancel(esp, standalone, server, session, english)
    if full != english:
        print(f"           (follow-up, understood as: {full})")
    # Small talk ("hi, how are you?") goes straight to the server: no campus search.
    result = None if smalltalk.kind(english) else wait_or_cancel(esp, ask_campus_platform, server, full, lang, style,
                                                                     session=session)
    if result is None:
        ask = english
        target = map_target(full) if MAP_INTENT.search(full) else ""
        if target and not smalltalk.kind(english):
            # "how to go to the hostel" when it is not on the campus map: the
            # knowledge base says where it is ("Where are the hostels").
            ask = f"Where is the {target} at BIET?"
        result = wait_or_cancel(esp, ask_text, server, ask, session) if lang == "en" \
            else wait_or_cancel(esp, ask_text, server, ask, session, lang, style)
    print(f"           ({time.time() - t0:.1f}s)")
    deliver(result, server, esp, play, pc_audio, question)
    # Routes and plans open their QR by themselves, unless STOP or SHOW QR was pressed.
    if esp and result.get("qr_url") and result.get("qr_auto") and not getattr(esp, "stopped", ""):
        esp.qr(result["qr_url"], result.get("qr_label", ""))


# "where is X", "give me a map to go X", "show me the way to X", "how can I reach X"...
MAP_INTENT = re.compile(
    r"\b(where(?:'s| is| are)|directions?|route|navigate|guide me|take me|"
    r"how (?:do|can|should) i (?:get|go|reach)|how to (?:get|go|reach)|(?:the )?way to|path to|maps?|locate|"
    # "get me to the back gate", "bring me to...", "lead me to...", "I want to go to...", "walk to..."
    r"(?:get|bring|lead|walk|show) (?:me|us) (?:to|till|up to)|(?:go|walk|get|going) to)\b", re.I)
# Words left at either end once the intent phrase is gone: "give me a ... to go".
_MAP_FILLER = {
    "please", "can", "could", "would", "you", "u", "me", "i", "we", "give", "show", "display", "open", "send", "get",
    "want", "need", "wanna", "a", "an", "the", "to", "go", "towards", "toward", "for", "of", "into", "in", "at",
    "find", "reach", "qr", "code", "now", "here", "from", "this", "kiosk", "and", "on", "my", "phone", "is",
    "bring", "lead", "walk", "us", "till", "up", "going", "let", "lets", "let's", "help",
    # forms of address, common at the start of translated Kanglish/Hinglish
    "sir", "madam", "maam", "brother", "sister", "bhai", "anna", "akka", "hello", "hi", "hey", "excuse", "ok", "okay",
}


_STEP = re.compile(r"^(Walk|Continue straight for|(?:Turn|Bear|Keep) (?:left|right) and walk) (\d+) m to (.+?)\.?$", re.I)


def tidy_steps(steps):
    """The website's route, said the way a person would: straight runs between
    turns joined up, and no "to Path point" (the bends traced along a road).
      27 m to Path point, 16 m to Path point, bear right 14 m ...
      -> Walk 58 m, then bear right and walk 136 m, ... to Canteen entrance."""
    out, legs = [], []
    for s in steps or []:
        s = str(s).strip()
        m = _STEP.match(s)
        if not m:
            if legs:
                out.append(_legs_text(legs))
                legs = []
            if not s.lower().startswith("you have arrived"):
                out.append(s)
            continue
        verb, dist, to = m.group(1), int(m.group(2)), m.group(3)
        if verb.lower().startswith("continue") and legs:
            legs[-1][1] += dist
            legs[-1][2] = to
        else:
            legs.append([verb, dist, to])
    if legs:
        out.append(_legs_text(legs))
    return out


def _legs_text(legs):
    parts = []
    for i, (verb, dist, to) in enumerate(legs):
        verb = "Walk" if verb.lower().startswith(("walk", "continue")) else verb
        text = f"{verb if i == 0 else verb[0].lower() + verb[1:]} {dist} m"
        if not to.lower().startswith("path point"):
            text += f" to {to}"
        parts.append(text)
    return ", then ".join(parts) + "."


# Short names visitors use for places on the campus map.
PLACE_ALIASES = {
    "cse": "computer science", "cs": "computer science", "computer": "computer science",
    "ds": "data science", "canteen": "canteen", "cafeteria": "canteen", "cafe": "canteen", "food": "canteen",
    "admin": "administration", "administrative": "administration", "office": "administration",
    "principal": "administration", "admission": "administration", "admissions": "administration",
    "accounts": "administration", "auditorium": "auditorium cultural", "ssm": "cultural",
    "mallikarjun": "cultural", "textiles": "textile", "main gate": "front gate", "entrance": "front gate",
    "ground": "ground", "playground": "ground", "library": "library",
}
_PLACE_STOP = {"the", "of", "and", "biet", "college", "department", "dept", "block", "entrance", "building", "bapuji"}
_PLACES = {"at": 0.0, "list": []}


def map_places():
    """[(name, place id)] from the published campus map, cached for 10 minutes.
    The map's labels are what visitors see, so they are matched as well as the
    website's own search."""
    if time.time() - _PLACES["at"] < 600 and _PLACES["list"]:
        return _PLACES["list"]
    project = os.getenv("FIREBASE_PROJECT_ID", "campus-mithra-c8d7b")
    url = f"https://firestore.googleapis.com/v1/projects/{project}/databases/(default)/documents/campusMap/main"
    try:
        doc = http().get(url, timeout=10).json()
        nodes = doc["fields"]["nodes"]["arrayValue"]["values"]
        places = []
        for n in nodes:
            f = n.get("mapValue", {}).get("fields", {})
            label = f.get("label", {}).get("stringValue", "")
            bid = f.get("buildingId", {}).get("stringValue", "")
            if bid and label:
                places.append((re.sub(r"\s+entrance$", "", label, flags=re.I), bid))
        _PLACES.update(at=time.time(), list=places)
    except Exception as exc:
        print(f"           (campus map unavailable: {exc})")
    return _PLACES["list"]


def _place_words(text):
    low = f" {text.lower()} "
    for short, full in PLACE_ALIASES.items():
        low = re.sub(rf"\b{re.escape(short)}\b", f" {full} ", low)
    return {w for w in re.findall(r"[a-z]+", low) if w not in _PLACE_STOP and len(w) > 1}


def match_map_place(target):
    """The map place a visitor means ("cse", "canteen", "admin"), or None."""
    want = _place_words(target)
    best, best_score = None, 0.0
    for name, pid in map_places():
        have = _place_words(name)
        common = want & have
        if not common:
            continue
        score = len(common) / len(want) + len(common) / (len(have) * 10)   # cover what was asked, then tightest
        if score > best_score:
            best, best_score = (name, pid), score
    return best if best_score >= 0.5 else None


def route_evidence(route):
    """The kiosk's route to a place, as sentences for Gemma. Plain words matter:
    the server's grounding check only accepts answer words found in the
    evidence, and Gemma says "a 2 minute walk away", not "minutes": 2."""
    dest = route.get("destination") or {}
    name, where = dest.get("name", "The place"), dest.get("where")
    m, d = route.get("minutes"), route.get("distanceM")
    text = f"{name} is located at {where}. " if where else ""
    text += f"From this kiosk it is a walking distance of {d} m, about a {m} minute walk away ({m} minutes). "
    if route.get("accessible"):
        text += "The route is step-free. "
    return (text + "Route: " + " ".join(tidy_steps(route.get("steps")))
            + f" You arrive at {name}.")[:1200]


def map_target(question):
    """The place a directions question asks for, or "" when it names none."""
    words = re.sub(r"[?.!,]", " ", MAP_INTENT.sub(" ", question)).split()
    while words and words[0].lower() in _MAP_FILLER:
        words.pop(0)
    while words and words[-1].lower() in _MAP_FILLER:
        words.pop()
    target = " ".join(words)
    return "" if target.lower() in {"campus", "college"} else target


def ask_campus_platform(server, question, language="en", style="mixed", session="kiosk"):
    """Search the authenticated published-campus index before asking Gemma."""
    base = os.getenv("CAMPUS_API_URL", "").strip()
    key = os.getenv("CAMPUS_KIOSK_KEY", "").strip()
    q = question.strip()
    low = q.lower()
    map_intent = MAP_INTENT.search(low)
    wants_events = bool(re.search(r"\b(events?|activities|activity|happening|workshops?)\b", low))
    wants_clubs = bool(re.search(r"\b(clubs?|societies)\b", low))
    wants_notices = bool(re.search(r"\b(notices?|announcements?|updates?)\b", low))
    if not base or not key:
        missing = [name for name, value in (("CAMPUS_API_URL", base), ("CAMPUS_KIOSK_KEY", key)) if not value]
        print(f"           (live campus lookup skipped: configure {', '.join(missing)} in kiosk/.env; trying local RAG)")
        # Let handle_question continue to /api/ask without live context. The
        # local Markdown RAG corpus can still answer questions when Firestore
        # credentials or the website are unavailable.
        return None
    try:
        sys.path.insert(0, str(ROOT / "kiosk"))
        from campus_api_client import CampusApi
        api = CampusApi(base, key)
        qr = None
        qr_label = ""
        context = []
        if map_intent:
            target = map_target(q)
            if target:
                # The map's own labels first ("canteen", "cse", "admin" all work),
                # then the website's search for everything else it publishes.
                on_map = match_map_place(target)
                if on_map:
                    place = {"kind": "building", "id": on_map[1], "name": on_map[0]}
                else:
                    matches = api.search(target)
                    place = next((item for item in matches if item.get("kind") in {"location", "building"}), None)
                if place:
                    try:
                        route = api.directions(place["id"])
                        if on_map:                         # the label the visitor sees on the map
                            route["destination"] = {**(route.get("destination") or {}), "name": on_map[0]}
                        qr = route.get("qrUrl")
                        qr_label = f"{route['destination']['name']}: {route.get('distanceM')} m, about {route.get('minutes')} min walk"
                        context.append({"source": "campus_map.md", "title": route["destination"]["name"], "text": route_evidence(route)})
                    except Exception as exc:
                        # No route from the kiosk (its map position is missing or the
                        # place is not joined to the paths): the phone can still
                        # navigate there from its own GPS position.
                        print(f"           (no kiosk route to {place.get('name')}: {exc})")
                        qr = f"{SITE_URL}/campus/route?from=__me&to={place['id']}"
                        qr_label = f"Map to {place.get('name') or target}"
                        context.append({"source": "campus_map.md", "title": place.get("name") or target,
                                        "text": f"{place.get('name') or target} is on the campus map. Scan the QR code for live walking directions on your phone."})
        if not context and not map_intent:
            # Search across published directory, clubs, events, and notices for
            # every question, including maintenance and office-service queries.
            context.extend(_campus_context("content", api.content(q), question))
        # Broad list requests do not have a unique keyword to rank, so retrieve
        # that published category explicitly after the cross-campus search.
        if not context and wants_events:
            context.extend(_campus_context("events", api.events(100), question))
        if not context and wants_clubs:
            context.extend(_campus_context("clubs", api.clubs(limit=100), question))
        if not context and wants_notices:
            context.extend(_campus_context("announcements", api.announcements(100), question))
        context = context[:30]
        if map_intent and not context:
            # Not on the campus map (the hostels, for example): the knowledge
            # base still says where it is.
            print(f"           (not on the campus map: {map_target(q) or q}; answering from the knowledge base)")
            return None
        # The visitor's own session, so the answer joins their conversation (server/memory.py).
        payload = {"question": question, "session": session, "campus_context": context}
        signature = context_signature(payload, key)
        # The reply language is not part of the signed evidence.
        body = {**payload, "language": language, "style": style} if language != "en" else payload
        response = http().post(
            f"{server}/api/ask", json=body,
            headers={"X-Campus-Context-Signature": signature}, timeout=180)
        response.raise_for_status()
        result = response.json()
        if qr:
            result["qr_url"] = site_link(qr)
            result["qr_label"] = qr_label
            result["qr_auto"] = True
        return result
    except Exception as exc:
        print(f"           (campus data unavailable: {exc})")
        # Campus API errors are not answer failures: handle_question falls
        # through to the local Gemma + RAG endpoint, which returns grounded KB
        # evidence or the exact unknown-answer response.
        return None


def _campus_context(kind, rows, query=""):
    """Convert read-only published API records to bounded Gemma evidence."""
    source_by_kind = {
        "building": "buildings.md", "location": "locations.md", "club": "clubs.md",
        "event": "events.md", "notice": "announcements.md", "knowledge": "knowledge.md",
        "events": "events.md", "clubs": "clubs.md", "announcements": "announcements.md",
    }
    items = []
    rows = list(rows)
    if kind in {"events", "clubs", "announcements"}:
        ignored = {"a", "an", "and", "are", "at", "college", "campus", "club", "clubs", "coming", "event", "events", "for", "give", "happening", "i", "in", "is", "latest", "list", "me", "notice", "notices", "of", "on", "please", "show", "tell", "the", "there", "to", "upcoming", "update", "updates", "what", "which", "with", "workshop", "workshops"}
        terms = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2 and w not in ignored]
        if terms:
            def relevance(row):
                text = " ".join(str(v) for v in row.values() if isinstance(v, (str, int, float))).lower()
                return sum(text.count(term) for term in terms)
            ranked = [(relevance(row), index, row) for index, row in enumerate(rows)]
            matched = [row for score, _, row in sorted(ranked, key=lambda hit: (-hit[0], hit[1])) if score]
            rows = matched
    for row in rows:
        if kind == "content":
            record_kind = row.get("kind", "location")
            title = row.get("title", "Campus record")
            text = row.get("summary", "")
            if row.get("updatedAt"):
                text = f"{text} Record updated at {row['updatedAt']}."
            source = source_by_kind.get(record_kind, "locations.md")
        elif kind == "events":
            title = row.get("title", "Event")
            text = json.dumps({k: row.get(k) for k in ("description", "clubName", "venueName", "startAt", "endAt", "updatedAt") if row.get(k)}, ensure_ascii=True)
            source = source_by_kind[kind]
        elif kind == "clubs":
            title = row.get("name", "Club")
            text = json.dumps({k: row.get(k) for k in ("category", "description", "updatedAt") if row.get(k)}, ensure_ascii=True)
            source = source_by_kind[kind]
        else:
            title = row.get("title", "Notice")
            text = json.dumps({k: row.get(k) for k in ("category", "body", "publishedAt", "updatedAt", "pinned") if row.get(k) is not None}, ensure_ascii=True)
            source = source_by_kind[kind]
        if row.get("isSample"):
            text = f"SAMPLE RECORD. {text}"
        items.append({"source": source, "title": str(title)[:160], "text": str(text)[:1200]})
    return items


# --------------------------------------------------------------------------- #
# Kiosk push-to-talk: the INMP441 on the ESP32 is the microphone
# --------------------------------------------------------------------------- #

KIOSK_MIC_RATE = 16000     # MIC_RATE in firmware/include/config.h


def condition_kiosk_audio(pcm):
    """Prepare a kiosk recording for speech-to-text.

    The firmware already removes DC, so this only levels it: the loudness of a
    push-to-talk clip depends on how far the visitor stands from the mic, and
    Sarvam does better on a consistently loud signal. Gain is capped at 20x so
    that a near-silent clip is not blown up into pure noise.
    Returns (int16 samples, stats dict).
    """
    x = pcm.astype(np.float32)
    if x.size:
        x -= x.mean()
    peak = float(np.percentile(np.abs(x), 99.9)) if x.size else 0.0
    rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
    gain = min(20.0, (0.7 * 32767) / peak) if peak > 0 else 1.0
    y = np.clip(x * gain, -32768, 32767).astype(np.int16)
    return y, {"rms": rms, "peak": peak, "gain": gain}


def save_wav(path, samples, rate):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.astype("<i2").tobytes())


def answer_kiosk_recording(server, esp, raw, kiosk_bytes, kiosk_ms, args, pc_audio=None):
    """One finished button press: recording -> Sarvam -> Gemma -> TFT + speaker.

    pc_audio: what the PC mic heard (int16, 16 kHz); None = use the kiosk's own
    recording in `raw`.
    """
    if pc_audio is not None:
        pcm = pc_audio
        print(f"  recorded {pcm.size / KIOSK_MIC_RATE:.1f}s on the PC mic; button held {kiosk_ms} ms")
    else:
        pcm = np.frombuffer(bytes(raw[: len(raw) // 2 * 2]), dtype="<i2")
        secs = pcm.size / KIOSK_MIC_RATE
        lost = kiosk_bytes - len(raw)
        print(f"  recorded {secs:.1f}s ({len(raw):,} bytes"
              + (f", {lost:,} lost on the link!" if lost else "") + f"; button held {kiosk_ms} ms)")

    audio, st = condition_kiosk_audio(pcm)
    save_wav(ROOT / "server" / "debug" / "last_kiosk_mic.wav", audio, KIOSK_MIC_RATE)
    print(f"  mic level: rms {st['rms']:.0f}, peak {st['peak']:.0f}, levelled x{st['gain']:.1f}"
          "  (server/debug/last_kiosk_mic.wav)")

    if st["peak"] < 60:
        print("  That recording is silent - "
              + ("is the PC mic muted, or blocked in Windows privacy settings?"
                 if pc_audio is not None else "is the INMP441 wired and powered?"))
        esp.status("no sound")
        esp.answer("I couldn't hear anything. Hold the button and speak close to the microphone.")
        return

    esp.status("PROCESSING")
    t0 = time.time()
    heard = wait_or_cancel(esp, transcribe, server, audio, KIOSK_MIC_RATE)
    print(f"  [sarvam {time.time() - t0:.1f}s]", end=" ")
    if not heard.get("ok"):
        print(f"speech-to-text failed: {heard.get('error')}")
        esp.status("speech error")
        esp.answer(heard.get("reply", "My speech service is not working right now."))
        return
    if not heard.get("text"):
        print("heard nothing intelligible")
        esp.status("didn't catch that")
        esp.answer("I didn't catch that. Hold the button and try again.")
        return
    print(f"heard: {heard['text']!r}")
    handle_question(server, heard["text"], args.session, esp, not args.no_audio, args.pc_audio, heard)


def rfid_attendance():
    """(forwarder, None) when RFID_ATTENDANCE=on and CAMPUS_API_URL and
    CAMPUS_KIOSK_KEY are set, else (None, reason). Off for now; see
    kiosk/rfid_bridge.py. Nothing else changes without it."""
    sys.path.insert(0, str(ROOT / "kiosk"))
    from rfid_bridge import AttendanceForwarder
    forwarder, reason = AttendanceForwarder.from_env()
    print(f"RFID attendance: {'on, ' + forwarder.url if forwarder else 'off (' + reason + ')'}")
    return forwarder, reason


def run_button_mode(server, esp, args, mic=None):
    """Wait for the kiosk's talk button and answer each recording.

    The ESP32 streams its INMP441 audio while the button is held ("REC:START",
    then "MIC:" packets, then "REC:END" on release). With `mic` (a HeldMic) the
    PC microphone is recorded between those two lines instead, and the kiosk's
    packets only show that the link is alive. Each finished recording is
    answered, then "IDLE" tells the kiosk it may accept the next press.
    """
    print(f"Microphone: {'PC - ' + mic.name if mic else 'kiosk INMP441'}")
    print("\nReady. Hold the button on the kiosk, ask your question, then let go.  Ctrl+C to quit.")
    attendance, attendance_off = rfid_attendance()
    esp.cancellable = True
    esp.status("ready")
    esp.heartbeat()
    rec, rec_last, last_hb, last_wave = None, 0.0, time.time(), 0.0
    try:
        while True:
            # Heartbeats tell the kiosk the PC app is there; it refuses presses
            # (and says so on screen) when they stop.
            if rec is None and time.time() - last_hb > 2.0:
                esp.heartbeat()
                last_hb = time.time()
            # RFID check-in results, shown in the title bar between questions.
            if rec is None and attendance:
                for result, card, text in attendance.feedback():
                    print(f"  attendance: card {card} -> {result} ({text})")
                    esp.status(text)
            # The camera: welcome a visitor who walks up (once per visit, never in
            # the middle of a conversation), and start fresh when they leave.
            if rec is None and esp.watcher:
                for event in esp.watcher.poll():
                    if event == "arrived":
                        esp.watcher.pause()
                        try:
                            greet_visitor(server, esp, args)
                        finally:
                            esp.watcher.resume()
                        esp.watcher.note_activity()
                        last_hb = time.time()
                    elif event == "left":
                        print("  [camera] the visitor left - the next one gets a fresh chat")
                        args.session = f"kiosk-{uuid.uuid4().hex[:8]}"
                        esp.pending_qr("")         # their QR leaves with them

            ev = esp.next_event(0.2)
            if ev is None:
                if rec is not None and time.time() - rec_last > 3.0:
                    print("\n  The recording stopped arriving mid-way - USB link problem?")
                    rec = None
                    if mic:
                        mic.cancel()
                    esp.status("link error")
                    esp.idle()
                continue
            kind, payload = ev

            if kind == "mic":
                if rec is not None:
                    rec += payload
                    rec_last = time.time()
                    # The kiosk draws the PC mic's level as a wave.
                    if mic and rec_last - last_wave > 0.07:
                        esp.level(mic.level())
                        last_wave = rec_last
                continue
            if kind != "line":
                continue
            line = payload

            if line == "REC:START":
                rec, rec_last = bytearray(), time.time()
                if esp.watcher:
                    esp.watcher.note_activity()        # someone is talking to the kiosk
                    esp.watcher.pause()                # the kiosk link is busy until the answer is done
                if mic:
                    try:
                        mic.start()
                    except Exception as exc:        # the release then finds no audio
                        print(f"  PC mic: {exc}")
                print("\n>>> LISTENING (button held)")
            elif line.startswith("REC:END"):
                parts = line.split()
                kiosk_bytes = int(parts[1]) if len(parts) > 1 else 0
                kiosk_ms = int(parts[2]) if len(parts) > 2 else 0
                print(">>> released")
                try:
                    answer_kiosk_recording(server, esp, rec or bytearray(), kiosk_bytes, kiosk_ms,
                                           args, mic.stop() if mic else None)
                except Cancelled as why:
                    print(f"  (stopped: {why} - ready for the next question)")
                except Exception as exc:
                    print(f"  Failed: {exc}")
                    esp.status("server error")
                    esp.answer("Sorry, something went wrong. Please try again.")
                finally:
                    rec = None
                    esp.idle()
                    last_hb = time.time()
                    if esp.watcher:
                        esp.watcher.note_activity()
                        esp.watcher.resume()
            elif line == "FEAT:scan":
                # Features > Scan Document: photograph the document and read it.
                try:
                    scan_document(server, esp, "What is this document and what should I do with it?",
                                  args.session, play=not args.no_audio, pc_audio=args.pc_audio)
                except Cancelled as why:
                    print(f"  (stopped: {why})")
                except Exception as exc:
                    print(f"  Document reading failed: {exc}")
                    esp.answer("Sorry, I couldn't read the document. Please try again.")
                finally:
                    esp.status("ready")
                    esp.idle()
                    last_hb = time.time()
            elif line.startswith("FEAT:"):
                # Features menu: "FEAT:planner" opens the AI Planner (a new visitor),
                # "FEAT:off" goes back to plain questions.
                set_kiosk_mode(esp, server, line[5:])
                if line[5:] == "planner" and esp.mode == "planner" and esp.plan_session:
                    esp.plan_session = f"kiosk-plan-{uuid.uuid4().hex[:8]}"   # each opening: a fresh plan
            elif line.startswith("MODE:"):
                # Sent before every recording, so a restarted PC app follows the kiosk.
                set_kiosk_mode(esp, server, line[5:])
            elif line.startswith("REC:CANCEL"):
                print(f"  (recording discarded: {line[11:] or 'too short'} - hold the button while you speak)")
                rec = None
                if mic:
                    mic.cancel()
                if esp.watcher:
                    esp.watcher.resume()
            elif line.startswith("RFID:"):
                # A card tap from the UNO Q reader (docs/RFID_PROTOCOL.md).
                if attendance is None:
                    print(f"  kiosk: card tapped - not recorded: {attendance_off}")
                    esp.status("Attendance not set up")
                elif not attendance.submit_line(line):
                    print(f"  kiosk: malformed card line ignored: {line[:40]!r}")
            elif line.startswith(("[esp]", "ERR")):
                print(f"  kiosk: {line}")
    except KeyboardInterrupt:
        print("\nBye.")
    finally:
        if attendance:
            attendance.close()


def check_server(server):
    try:
        r = http().get(f"{server}/api/health", timeout=15)
        r.raise_for_status()
        h = r.json()
    except Exception as exc:
        print(f"Cannot reach the Campus Mithra server at {server}\n  {exc}\n"
              "  Start it with:  cd server && python app.py")
        return None
    print(f"Server: {server}  |  {h.get('college')}  |  {h.get('chunks')} chunks  |  "
          f"backend {h.get('backend')}  |  embeddings {h.get('embeddings')}")
    return h


# --------------------------------------------------------------------------- #

def main(argv=None):
    # Kannada and Hindi questions and answers are printed: a legacy Windows
    # console code page would otherwise raise UnicodeEncodeError.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Campus Mithra push-to-talk client")
    ap.add_argument("--server", default=DEFAULT_SERVER)
    ap.add_argument("--hotkey", default="ctrl+alt+4")
    ap.add_argument("--device", type=int, help="input device index (see --devices)")
    ap.add_argument("--mic", help="pick the mic whose name contains this text, e.g. --mic Headset")
    ap.add_argument("--manual-stop", action="store_true",
                    help="don't stop on silence; press the hotkey again to stop")
    ap.add_argument("--vad-threshold", type=float,
                    help="mic level (RMS) that counts as speech, if auto-detection misjudges your mic")
    ap.add_argument("--no-chime", action="store_true", help="no wake chime on the kiosk speaker")
    ap.add_argument("--devices", action="store_true", help="list input devices and exit")
    ap.add_argument("--seconds", type=int, default=15, help="maximum recording length")
    ap.add_argument("--ask", help="ask one text question and exit (no microphone)")
    ap.add_argument("--no-audio", action="store_true", help="do not speak the answer")
    ap.add_argument("--esp32", default="",
                    help="ESP32 COM port, e.g. COM9 (auto-detected if omitted; 'none' to disable)")
    ap.add_argument("--volume", type=int, help="kiosk speaker volume 0-100")
    ap.add_argument("--pc-audio", action="store_true",
                    help="also play the answer on the PC speakers when an ESP32 is connected")
    ap.add_argument("--pc-mic", action="store_true",
                    help="use the PC (earphone) microphone and the hotkey instead of the "
                         "kiosk's talk button")
    ap.add_argument("--button-mic", choices=("pc", "kiosk"), default="pc",
                    help="which mic the kiosk's talk button records: the PC's (default) or "
                         "the kiosk's INMP441")
    ap.add_argument("--session", default="pc")
    ap.add_argument("--camera", default=os.getenv("KIOSK_CAMERA", "auto"),
                    help="the kiosk's camera: auto (the ESP32-CAM wired to the kiosk board, else one on its own USB, else webcam 0), "
                         "kiosk, COMx, webcam:N, or off")
    args = ap.parse_args(argv)

    if args.ask:
        if check_server(args.server) is None:
            return 1
        esp = connect_esp32(args.esp32, args.volume)
        try:
            handle_question(args.server, args.ask, args.session, esp,
                            not args.no_audio, args.pc_audio)
            if esp:
                esp.idle()
        finally:
            if esp:
                esp.close()
        return 0

    # Default: the kiosk's talk button, recording the PC microphone (--button-mic).
    # The hotkey below remains as a fallback (--pc-mic, or no kiosk attached).
    if not args.pc_mic and not args.devices:
        if check_server(args.server) is None:
            return 1
        esp = connect_esp32(args.esp32, args.volume)
        if esp:
            pa = mic = None
            try:
                if args.button_mic == "pc":
                    try:
                        import pyaudio
                        pa = pyaudio.PyAudio()
                        device = choose_input_device(pa, args)
                        if device is None:
                            return 1
                        mic = HeldMic(pa, device)
                    except (ImportError, RuntimeError, OSError) as exc:
                        print(f"  The PC microphone cannot be used: {exc}\n"
                              "  (or use the kiosk's own mic: --button-mic kiosk)")
                        return 1
                # The camera: greets visitors and reads documents. The kiosk works
                # exactly as before without one.
                import camera_link
                esp.cam, note = camera_link.open_camera(args.camera, skip_port=esp.port, esp=esp)
                print(note)
                if esp.cam:
                    esp.watcher = camera_link.VisitorWatcher(esp.cam)
                run_button_mode(args.server, esp, args, mic)
            finally:
                if esp.watcher:
                    esp.watcher.close()
                if esp.cam:
                    esp.cam.close()
                if mic:
                    mic.close()
                if pa:
                    pa.terminate()
                esp.clear()
                esp.close()
            return 0
        print("  No kiosk connected - falling back to the PC microphone and hotkey.")

    try:
        import pyaudio
    except ImportError:
        print("PyAudio is not installed.\n  pip install PyAudio")
        return 1

    pa = pyaudio.PyAudio()
    try:
        devices = list_input_devices(pa)
        if not devices:
            print("No input devices found.")
            return 1
        default_index = default_input_index(pa)

        if args.devices:
            print("\nInput devices ('*' = Windows default)")
            for d in devices:
                star = "*" if d["index"] == default_index else " "
                print(f" {star} [{d['index']:>2}] {d['name'][:40]:<40} "
                      f"{d['host_api'][:12]:<12} {d['channels']}ch {d['rate']}Hz")
            return 0

        if check_server(args.server) is None:
            return 1

        device = choose_input_device(pa, args)
        if device is None:
            return 1

        esp = connect_esp32(args.esp32, args.volume)

        try:
            hotkey = HotkeyListener(args.hotkey).start()
        except HotkeyError as exc:
            print(f"\n{exc}\n  Falling back to pressing Enter in this window.")
            hotkey = None

        key = hotkey.name if hotkey else "Enter"
        stop = (f"press {key} again" if args.manual_stop
                else f"it stops by itself when you finish (or press {key} again)")
        print(f"\nReady. Press {key} to wake Mithra and speak - {stop}.  Ctrl+C to quit.")
        if esp:
            esp.status(f"press {key.lower()}")
        try:
            while True:
                if hotkey:
                    hotkey.clear()
                    while not hotkey.pressed.is_set():
                        time.sleep(0.05)
                    hotkey.clear()
                else:
                    input()

                # Wake: chime, then the listening screen. The chime is finished
                # before recording starts, so it is never captured by the mic.
                if esp:
                    if not args.no_chime:
                        esp.beep()
                        time.sleep(0.35)
                    esp.listening()
                audio, rate, reason = record(pa, device, args.seconds, hotkey, esp,
                                             auto_stop=not args.manual_stop,
                                             threshold=args.vad_threshold)
                if reason == "no_speech":
                    print("  I didn't hear anything. Speak a little louder or closer to the mic.\n"
                          "  (If your voice never lights up the meter, try --vad-threshold 80.)")
                    if esp:
                        esp.status("didn't hear you")
                        esp.answer("I didn't hear anything. Press the talk key and try again.")
                    continue
                if audio.size < rate // 2:
                    print("  Too short - speak a little longer.")
                    if esp:
                        esp.status("too short")
                    continue
                audio, rate = resample(audio, rate)
                if esp:
                    esp.status("recognising")
                try:
                    heard = transcribe(args.server, audio, rate)
                    if not heard.get("ok"):
                        # Speech service failed - not the same as silence.
                        print(f"  Speech-to-text failed: {heard.get('error')}")
                        if esp:
                            esp.status("speech error")
                            esp.answer(heard.get("reply", ""))
                        continue
                    if not heard.get("text"):
                        print("  Heard nothing - speak closer to the mic.")
                        if esp:
                            esp.status("didn't catch that")
                        continue
                    handle_question(args.server, heard["text"], args.session, esp,
                                    not args.no_audio, args.pc_audio, heard)
                except Exception as exc:
                    print(f"  Request failed: {exc}")
                    if esp:
                        esp.status("server error")
        except KeyboardInterrupt:
            print("\nBye.")
        finally:
            if hotkey:
                hotkey.stop()
            if esp:
                esp.clear()
                esp.close()
    finally:
        pa.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
