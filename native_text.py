"""Kannada and Hindi text for the kiosk screen.

The TFT's fonts are ASCII, and these scripts need letters joined and reordered,
so the PC draws each page with Windows' text engine (GDI shapes Indic scripts
with the Nirmala UI font) and sends it to the ESP32 as a 2-bit image.
"""
from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes

import numpy as np

# The text area inside the speech bubble: IMG_W x IMG_H in firmware/src/main.cpp.
W, H, MAX_PAGES = 160, 164, 8
FONT = "Nirmala UI"
# Text sizes in pixels (character height). Smaller = more words per page.
ASKED_SIZE, QUESTION_SIZE, WAIT_SIZE = 11, 13, 17
ANSWER_SIZES = (14, 12)          # the second only when the answer is long
ASKED = {"kn": "ನೀವು ಕೇಳಿದ್ದು", "hi": "आपने पूछा"}
WAIT = {"kn": "ಒಂದು ಕ್ಷಣ", "hi": "एक क्षण"}
_INDIC = re.compile(r"[ऀ-ॿಀ-೿]")


def needed(text: str) -> bool:
    return sys.platform == "win32" and bool(text and _INDIC.search(text))


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _Canvas:
    """A W x H off-screen bitmap that GDI draws white-on-black text into."""

    def __init__(self):
        self.g = g = ctypes.WinDLL("gdi32")
        P, I = ctypes.c_void_p, ctypes.c_int
        for name, res, args in (("CreateCompatibleDC", P, [P]), ("DeleteDC", I, [P]), ("DeleteObject", I, [P]),
                                ("SelectObject", P, [P, P]), ("SetTextColor", wintypes.DWORD, [P, wintypes.DWORD]),
                                ("SetBkMode", I, [P, I]), ("GdiFlush", I, []),
                                ("TextOutW", I, [P, I, I, wintypes.LPCWSTR, I]),
                                ("GetTextExtentPoint32W", I, [P, wintypes.LPCWSTR, I, ctypes.POINTER(wintypes.SIZE)]),
                                ("CreateFontW", P, [I] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]),
                                ("CreateDIBSection", P, [P, P, wintypes.UINT, ctypes.POINTER(P), P, wintypes.DWORD])):
            f = getattr(g, name)
            f.restype, f.argtypes = res, args
        self.dc = g.CreateCompatibleDC(None)
        info = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), W, -H, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        self.bmp = g.CreateDIBSection(self.dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
        if not self.dc or not self.bmp:
            raise OSError("GDI could not create a drawing surface")
        self.old_bmp = g.SelectObject(self.dc, self.bmp)
        self.px = np.ctypeslib.as_array(ctypes.cast(bits, ctypes.POINTER(ctypes.c_uint8)), (H, W, 4))
        self.fonts: dict[int, int] = {}
        g.SetTextColor(self.dc, 0xFFFFFF)
        g.SetBkMode(self.dc, 1)
        self.old_font = None

    def font(self, size: int):
        if size not in self.fonts:
            # -size: character height in pixels; 600 weight reads better on the small panel; 4 = antialiased
            self.fonts[size] = self.g.CreateFontW(-size, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 4, 0, FONT)
        old = self.g.SelectObject(self.dc, self.fonts[size])
        self.old_font = self.old_font or old

    def width(self, text: str) -> int:
        size = wintypes.SIZE()
        n = len(text.encode("utf-16-le")) // 2
        self.g.GetTextExtentPoint32W(self.dc, text, n, ctypes.byref(size))
        return size.cx

    def text(self, x: int, y: int, text: str):
        self.g.TextOutW(self.dc, x, y, text, len(text.encode("utf-16-le")) // 2)

    def clear(self):
        self.g.GdiFlush()
        self.px[:] = 0

    def pack(self) -> bytes:
        """2 bits a pixel, 4 pixels a byte, leftmost pixel in the high bits."""
        self.g.GdiFlush()
        level = (self.px[:, :, :3].max(axis=2).astype(np.uint16) * 3 + 127) // 255
        q = level.reshape(H, W // 4, 4).astype(np.uint8)
        return (q[..., 0] << 6 | q[..., 1] << 4 | q[..., 2] << 2 | q[..., 3]).tobytes()

    def close(self):
        if self.old_font:
            self.g.SelectObject(self.dc, self.old_font)
        self.g.SelectObject(self.dc, self.old_bmp)
        for f in self.fonts.values():
            self.g.DeleteObject(f)
        self.g.DeleteObject(self.bmp)
        self.g.DeleteDC(self.dc)


def _line_height(size: int) -> int:
    return round(size * 1.36)           # Nirmala UI with the marks below Kannada letters


def _break_word(c: _Canvas, word: str) -> list[str]:
    """A word wider than the bubble, cut between whole letters."""
    letters = re.findall(r"(?:.[್्]‍?)*.[ಁ-ಃ಼ಾ-ೌೕೖँ-ः़ा-ौॢॣ‌‍]*", word, re.S)
    out, cur = [], ""
    for l in letters:
        if cur and c.width(cur + l) > W:
            out.append(cur)
            cur = ""
        cur += l
    return out + [cur] if cur else out


def _wrap(c: _Canvas, text: str) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        for part in ([word] if c.width(word) <= W else _break_word(c, word)):
            cand = f"{cur} {part}" if cur else part
            if cur and c.width(cand) > W:
                lines.append(cur)
                cur = part
            else:
                cur = cand
    return lines + [cur] if cur else lines


def _question(c: _Canvas, question: str, lang: str) -> int:
    """Draws "You asked", the question (2 lines) and a rule; returns the y below."""
    if not question:
        return 0
    c.font(ASKED_SIZE)
    c.text(0, 0, ASKED.get(lang, "You asked"))
    c.font(QUESTION_SIZE)
    lines = _wrap(c, question)
    if len(lines) > 2:
        last = lines[1]
        while last and c.width(last + "...") > W:
            last = last[:-1]
        lines = [lines[0], last + "..."]
    y = _line_height(ASKED_SIZE)
    for line in lines:
        c.text(0, y, line)
        y += _line_height(QUESTION_SIZE)
    return y


def question_page(question: str, lang: str) -> tuple[list[bytes], int]:
    """([page], y where the waiting dots go) while the answer is prepared."""
    c = _Canvas()
    try:
        c.clear()
        y = _question(c, question, lang)
        c.g.GdiFlush()
        c.px[y + 1, :] = 90
        c.font(WAIT_SIZE)
        c.text(0, y + 8, WAIT.get(lang, "One moment"))
        return [c.pack()], min(H - 8, y + 8 + _line_height(WAIT_SIZE) + 6)
    finally:
        c.close()


def answer_pages(question: str, answer: str, lang: str) -> tuple[list[bytes], int]:
    """(pages, rows of question at the top of each page)."""
    c = _Canvas()
    try:
        c.clear()
        top = _question(c, question, lang)
        body_top = top + 5 if top else 0
        for size in ANSWER_SIZES:       # smaller only when the answer is long
            lh = _line_height(size)
            per = max(1, (H - body_top) // lh)
            c.font(size)
            lines = _wrap(c, answer)
            if len(lines) <= per * MAX_PAGES:
                break
        else:
            lines = lines[: per * MAX_PAGES]
        pages = []
        for i in range(0, max(1, len(lines)), per):
            c.clear()
            _question(c, question, lang)
            if top:
                c.g.GdiFlush()
                c.px[top + 1, :] = 90
            c.font(size)
            for k, line in enumerate(lines[i:i + per]):
                c.text(0, body_top + k * lh, line)
            pages.append(c.pack())
        return pages, top
    finally:
        c.close()
