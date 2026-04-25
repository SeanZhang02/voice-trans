"""SendInput Unicode keystroke emitter for the voice dictation daemon.

Uses ctypes / SendInput with KEYEVENTF_UNICODE so non-ASCII (Chinese,
emoji etc.) is delivered correctly via the wScan field — not as ANSI scancode
which silently drops characters outside the active keyboard layout.

Phase 4 of System 1. Phase 5 wraps this with active-window safety
(whitelist + clipboard fallback). The whitelist + fallback live in
voice_dictation_safety.py and call into the emitter here.
"""
from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

log = logging.getLogger("emitter")

# ----------------------------------------------------------------------
# ctypes SendInput plumbing
# ----------------------------------------------------------------------

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTunion(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("_inner",)
    _fields_ = [("type", wintypes.DWORD), ("_inner", _INPUTunion)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_SendInput = _user32.SendInput
_SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
_SendInput.restype = wintypes.UINT


def _make_input_for_codeunit(code_unit: int, *, key_up: bool) -> _INPUT:
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
    inp = _INPUT(type=INPUT_KEYBOARD)
    inp.ki = _KEYBDINPUT(
        wVk=0,
        wScan=code_unit & 0xFFFF,
        dwFlags=flags,
        time=0,
        dwExtraInfo=None,
    )
    return inp


def send_unicode_string(text: str, *, char_delay_s: float = 0.0) -> int:
    """Send `text` as a sequence of Unicode key-down/up events to the
    foreground window. Returns the number of code units actually injected.

    UTF-16 surrogate pairs (supplementary plane emoji etc.) are split into
    two SendInput pairs, which Windows reassembles into one character on the
    receiving side.

    char_delay_s > 0 inserts a small sleep between code-unit pairs, useful
    for some Electron / browser inputs that drop characters when SendInput
    is called too fast.
    """
    if not text:
        return 0

    sent = 0
    utf16 = text.encode("utf-16-le")
    code_units = [int.from_bytes(utf16[i:i + 2], "little") for i in range(0, len(utf16), 2)]

    if char_delay_s <= 0:
        # Single batched SendInput call.
        inputs = []
        for cu in code_units:
            inputs.append(_make_input_for_codeunit(cu, key_up=False))
            inputs.append(_make_input_for_codeunit(cu, key_up=True))
        arr = (_INPUT * len(inputs))(*inputs)
        n = _SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
        return n // 2  # n is # of input events, each char = 2 events
    else:
        # Per-char SendInput with delay between (reliability fallback).
        for cu in code_units:
            arr = (_INPUT * 2)(
                _make_input_for_codeunit(cu, key_up=False),
                _make_input_for_codeunit(cu, key_up=True),
            )
            n = _SendInput(2, arr, ctypes.sizeof(_INPUT))
            if n != 2:
                err = ctypes.get_last_error()
                log.warning("SendInput dropped char U+%04X (sent=%d, err=%d)", cu, n, err)
            sent += n // 2
            time.sleep(char_delay_s)
        return sent


# ----------------------------------------------------------------------
# Emitter
# ----------------------------------------------------------------------

def keystroke_emitter(text: str, *, state, session) -> None:
    """Default keystroke emitter for the daemon's STT worker.

    state.keystroke_enabled = False ⇒ log only (no SendInput).
    """
    if not state.keystroke_enabled:
        log.info("[transcript] %s  (keystroke_enabled=False; not sending)", text)
        return

    delay = float(state.extras.get("char_delay_s", 0.0) or 0.0)
    n = send_unicode_string(text, char_delay_s=delay)
    if n != len(text.encode("utf-16-le")) // 2:
        log.warning("send_unicode_string sent %d code units for %d-char text", n, len(text))
    log.debug("keystroked %d chars: %s", len(text), text)
