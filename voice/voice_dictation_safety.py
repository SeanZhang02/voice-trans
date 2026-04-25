"""Phase 5 — audio ding + active-window safety wrapper.

When the user releases Ctrl+Alt+V the foreground window receives the chunked
transcripts via SendInput. If the foreground window is the wrong app — Word,
a browser address bar, an email composer — the keystrokes still go through
and silently corrupt content.

Mitigation: a class-name whitelist of "intended" recipients (terminals, code
editors, AHK / Claude Code). When the foreground window class is outside the
whitelist, the safe wrapper falls back to clipboard write + a tray-style log
warning, instead of typing into a random app.

A small ding plays on start_session so the user knows the mic is live —
otherwise hold-to-talk is silent and ambiguous.
"""
from __future__ import annotations

import logging
from typing import Callable

log = logging.getLogger("safety")

# Class names known safe for SendInput (foreground keystroke injection).
# Cover the apps Sean will actually dictate into. Add more on demand.
WHITELIST: set[str] = {
    # Windows Terminal (incl. PowerShell / cmd / WSL panes inside it)
    "WindowsTerminal",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    # Classic console (cmd.exe, conhost-hosted PowerShell)
    "ConsoleWindowClass",
    # mintty (git bash, MSYS2)
    "mintty",
    # Electron-based: VS Code, Cursor, Claude Code Desktop, Notion, Obsidian
    "Chrome_WidgetWin_1",
    # AutoHotkey GUI windows (rare but cheap to whitelist)
    "AutoHotkey",
    "AutoHotkeyGUI",
    # Notepad (handy default editor)
    "Notepad",
}


def get_active_window_info() -> tuple[int, str, str]:
    """Returns (hwnd, class_name, title) for the current foreground window."""
    import win32gui
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return 0, "", ""
    try:
        class_name = win32gui.GetClassName(hwnd) or ""
    except Exception:
        class_name = ""
    try:
        title = win32gui.GetWindowText(hwnd) or ""
    except Exception:
        title = ""
    return hwnd, class_name, title


def is_active_window_safe(extra_whitelist: set[str] | None = None) -> tuple[bool, str, str]:
    """Returns (safe, class_name, title)."""
    _, cls, title = get_active_window_info()
    safe = cls in WHITELIST or (extra_whitelist and cls in extra_whitelist)
    return bool(safe), cls, title


def play_start_ding() -> None:
    """Tiny non-blocking system tone, signaling 'mic is live'."""
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_OK)
    except Exception:
        log.debug("could not play start ding", exc_info=True)


def play_stop_ding() -> None:
    """Quieter tone on stop. Helps disambiguate hold-to-talk release."""
    try:
        import winsound
        # MB_ICONASTERISK is shorter / lower than MB_OK
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        log.debug("could not play stop ding", exc_info=True)


def _clipboard_fallback(text: str, *, class_name: str, title: str) -> None:
    """Copy text to clipboard when active window not whitelisted. The user
    can manually paste into the right window, instead of losing the
    transcription."""
    try:
        import pyperclip
        pyperclip.copy(text)
        log.warning(
            "active window class=%r title=%r not in whitelist; "
            "copied transcript to clipboard instead of keystroking: %s",
            class_name, title, text,
        )
    except Exception:
        log.exception("clipboard fallback failed; transcript discarded: %s", text)


def safe_emit_factory(inner_emitter: Callable) -> Callable:
    """Wrap a raw keystroke emitter with active-window safety. Returns a new
    callable with the same signature: (text, *, state, session) -> None.

    Behavior:
      - active window class in WHITELIST → call inner_emitter
      - active window outside whitelist  → clipboard fallback + warn
      - active window detection failed   → clipboard fallback (fail-closed)
    """
    def safe_emitter(text: str, *, state, session) -> None:
        try:
            extra = state.extras.get("extra_whitelist") if state else None
            safe, cls, title = is_active_window_safe(extra_whitelist=extra)
        except Exception:
            log.exception("active-window check failed; falling back to clipboard")
            _clipboard_fallback(text, class_name="<unknown>", title="<unknown>")
            return
        if not safe:
            _clipboard_fallback(text, class_name=cls, title=title)
            return
        inner_emitter(text, state=state, session=session)

    safe_emitter.__name__ = f"safe_{getattr(inner_emitter, '__name__', 'emitter')}"
    return safe_emitter
