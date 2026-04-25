"""Tiny client for the voice_dictation_daemon named pipe.

Useful for manual testing without firing the AHK hotkey:

    python -m voice.voice_dictation_client START
    python -m voice.voice_dictation_client STOP
    python -m voice.voice_dictation_client STATUS
    python -m voice.voice_dictation_client PING
    python -m voice.voice_dictation_client SHUTDOWN

In production, AHK writes to the pipe directly via FileOpen / Write — no
Python startup cost on every hotkey press (~200-500ms otherwise).
"""
from __future__ import annotations

import sys

try:
    import win32file
    import pywintypes
except ImportError as e:
    print(f"FAIL: pywin32 not installed: {e}", file=sys.stderr)
    sys.exit(2)

PIPE_NAME = r"\\.\pipe\sb-voice-dict"


def send(command: str, *, timeout_ms: int = 1500) -> str:
    """Open the daemon pipe, write command, read response, close."""
    import win32pipe
    try:
        win32pipe.WaitNamedPipe(PIPE_NAME, timeout_ms)
    except pywintypes.error as e:
        return f"ERR pipe wait: {e}"

    try:
        handle = win32file.CreateFile(
            PIPE_NAME,
            win32file.GENERIC_READ | win32file.GENERIC_WRITE,
            0, None, win32file.OPEN_EXISTING, 0, None,
        )
    except pywintypes.error as e:
        return f"ERR pipe open: {e}"

    try:
        win32file.WriteFile(handle, (command.strip() + "\n").encode("utf-8"))
        try:
            _, data = win32file.ReadFile(handle, 4096)
            return data.decode("utf-8", errors="replace")
        except pywintypes.error:
            # SHUTDOWN often closes the pipe before we read; that's expected.
            return ""
    finally:
        try:
            win32file.CloseHandle(handle)
        except pywintypes.error:
            pass


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    if not argv:
        print("usage: python -m voice.voice_dictation_client <START|STOP|STATUS|PING|SHUTDOWN>",
              file=sys.stderr)
        return 2
    cmd = " ".join(argv).strip()
    response = send(cmd)
    if response:
        sys.stdout.write(response)
        if not response.endswith("\n"):
            sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
