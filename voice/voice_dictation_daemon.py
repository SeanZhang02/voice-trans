"""System 1 — Voice Dictation Daemon (long-running, hold-to-talk).

Loads SenseVoice + silero-vad once, then listens on a Windows named pipe for
START / STOP / SHUTDOWN / STATUS commands triggered by the AHK hotkey.

Hot path on hotkey press is < 100ms because the model stays in RAM. Audio is
streamed through silero-vad and chunked at silence breaks (0.5-3s); each chunk
is transcribed by SenseVoice (numpy input — no ffmpeg dependency) and the text
is keystroked into the foreground window via Win32 SendInput KEYEVENTF_UNICODE.

Pipe protocol (line-delimited UTF-8):
    START        — begin recording, open audio stream, emit chunks until STOP
    STOP         — flush remaining audio, close stream, return to idle
    SHUTDOWN     — exit the daemon process
    STATUS       — return JSON status one-shot (idle / recording / model_loaded)

Run:
    python -m voice.voice_dictation_daemon
    python -m voice.voice_dictation_daemon --no-keystroke   # log only, no SendInput
    python -m voice.voice_dictation_daemon --device <idx>   # mic device id
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# Windows-only IPC + keystroke. Import lazy where appropriate, but pipe layer
# is needed always so import upfront.
try:
    import win32pipe
    import win32file
    import pywintypes
    import winerror
except ImportError as e:
    print(f"FAIL: pywin32 not installed: {e}", file=sys.stderr)
    print("Install: pip install pywin32", file=sys.stderr)
    sys.exit(2)

PIPE_NAME = r"\\.\pipe\sb-voice-dict"
PIPE_BUFFER_SIZE = 4096
SAMPLE_RATE = 16000

# VAD / chunking knobs (Phase 2 uses these; defined here so Phase 1 logs are
# consistent with the eventual streaming behavior).
VAD_FRAME_MS = 32  # silero-vad expects 32 / 64 / 96ms at 16kHz
MIN_CHUNK_S = 0.5
MAX_CHUNK_S = 3.0
SILENCE_FLUSH_MS = 200

LOG_PATH = Path(os.environ.get("TEMP", ".")) / "sb_voice_dict.log"

# SenseVoice prepends control tokens like <|zh|><|NEUTRAL|><|Speech|><|woitn|>
# Strip with a single regex (gotchas #5).
CONTROL_TOKEN_RE = re.compile(r"<\|[^|]*\|>")

# SenseVoice always finishes a chunk with a period / question / exclamation
# mark, even mid-utterance — so when the user speaks across multiple chunks
# the result reads "你好。测试测试。呃，cloud 能听到我吗？" instead of one
# fluent sentence. We strip these *trailing* marks; commas / dashes inside
# the chunk are kept (they reflect real pauses inside that chunk).
TRAILING_PUNCT_RE = re.compile(r"[。.，,？?！!；;：:、]+$")


def strip_control_tokens(text: str) -> str:
    """Remove SenseVoice control tokens. Used by Phase 3 STT pipeline."""
    return CONTROL_TOKEN_RE.sub("", text).strip()


def strip_trailing_punct(text: str) -> str:
    """Remove the trailing CN/EN punctuation SenseVoice tacks onto every
    chunk. Empty / whitespace-only chunks are returned unchanged so they
    still get filtered upstream.
    """
    if not text:
        return text
    return TRAILING_PUNCT_RE.sub("", text).rstrip()


# ----------------------------------------------------------------------
# Logging
# ----------------------------------------------------------------------

def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(logging.FileHandler(LOG_PATH, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(threadName)s] %(message)s",
        handlers=handlers,
        force=True,
    )


# ----------------------------------------------------------------------
# Daemon state
# ----------------------------------------------------------------------

@dataclass
class DaemonState:
    """Process-wide singletons. Phases 2-5 attach more fields."""

    stt_model: object = None      # funasr AutoModel, set in load_models()
    vad_model: object = None      # silero-vad torch model
    recording: bool = False
    started_at: float = 0.0
    keystroke_enabled: bool = True
    device: Optional[int] = None  # sounddevice input device id
    # Phases 2-4 will attach: audio_stream, chunk_queue, recorder_thread, etc.
    extras: dict = field(default_factory=dict)


def load_models(state: DaemonState) -> None:
    """Load SenseVoice + silero-vad + warm up. ~5-10s cold."""
    log = logging.getLogger("models")

    log.info("Loading silero-vad...")
    t0 = time.monotonic()
    import silero_vad  # noqa: F401  (provides load_silero_vad)
    state.vad_model = silero_vad.load_silero_vad()
    log.info(f"  silero-vad loaded in {time.monotonic() - t0:.2f}s")

    log.info("Loading SenseVoice (iic/SenseVoiceSmall)...")
    t0 = time.monotonic()
    import torch
    from funasr import AutoModel

    device = "cuda" if torch.cuda.is_available() else "cpu"
    state.stt_model = AutoModel(model="iic/SenseVoiceSmall", device=device, disable_update=True)
    log.info(f"  SenseVoice loaded in {time.monotonic() - t0:.2f}s ({device})")

    # Warm-up call so first real chunk doesn't pay JIT cost.
    log.info("Warming up SenseVoice with 1s of silence...")
    import numpy as np  # local
    t0 = time.monotonic()
    state.stt_model.generate(
        input=np.zeros(SAMPLE_RATE, dtype="float32"),
        fs=SAMPLE_RATE,
        language="zh",
        use_itn=True,
    )
    log.info(f"  Warm-up complete in {time.monotonic() - t0:.2f}s")


# ----------------------------------------------------------------------
# Phase 2/3 hooks: recorder + STT pipeline
# Implemented in voice_dictation_recorder.py to keep this file focused on
# IPC + lifecycle. Imported lazily so Phase 1 daemon can boot even if those
# modules have import errors during incremental development.
# ----------------------------------------------------------------------

def _start_recording(state: DaemonState) -> None:
    if state.recording:
        logging.warning("START while already recording; ignoring")
        return
    state.recording = True
    state.started_at = time.monotonic()

    from voice import voice_dictation_recorder as rec
    rec.start_session(state)
    logging.info("Recording session STARTED")


def _stop_recording(state: DaemonState) -> None:
    if not state.recording:
        logging.warning("STOP while not recording; ignoring")
        return
    state.recording = False
    elapsed = time.monotonic() - state.started_at

    from voice import voice_dictation_recorder as rec
    rec.stop_session(state)
    logging.info(f"Recording session STOPPED ({elapsed:.2f}s active)")


# ----------------------------------------------------------------------
# Pipe listener
# ----------------------------------------------------------------------

class PipeServer(threading.Thread):
    """Win32 named-pipe server.

    Each connection: client writes a single line command, server reads and
    dispatches. A new pipe instance is created per connection (no
    multi-message session) — keeps AHK and the Python client trivial.
    """

    def __init__(self, state: DaemonState, on_command: Callable[[str], None]):
        super().__init__(name="PipeServer", daemon=True)
        self.state = state
        self.on_command = on_command
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()
        # Wake the blocking ConnectNamedPipe by opening a dummy client.
        try:
            h = win32file.CreateFile(
                PIPE_NAME,
                win32file.GENERIC_WRITE,
                0, None, win32file.OPEN_EXISTING, 0, None,
            )
            win32file.WriteFile(h, b"SHUTDOWN\n")
            win32file.CloseHandle(h)
        except pywintypes.error:
            pass

    def run(self) -> None:
        log = logging.getLogger("pipe")
        log.info(f"Listening on {PIPE_NAME}")
        while not self._stop.is_set():
            handle = win32pipe.CreateNamedPipe(
                PIPE_NAME,
                win32pipe.PIPE_ACCESS_DUPLEX,
                win32pipe.PIPE_TYPE_MESSAGE
                | win32pipe.PIPE_READMODE_MESSAGE
                | win32pipe.PIPE_WAIT,
                win32pipe.PIPE_UNLIMITED_INSTANCES,
                PIPE_BUFFER_SIZE,
                PIPE_BUFFER_SIZE,
                0,
                None,
            )
            try:
                win32pipe.ConnectNamedPipe(handle, None)
            except pywintypes.error as e:
                if e.winerror == winerror.ERROR_PIPE_CONNECTED:
                    pass  # client connected before we waited
                else:
                    log.error(f"ConnectNamedPipe error: {e}")
                    win32file.CloseHandle(handle)
                    continue

            try:
                _, data = win32file.ReadFile(handle, PIPE_BUFFER_SIZE)
                msg = data.decode("utf-8", errors="replace").strip()
                if not msg:
                    continue
                if self._stop.is_set() and msg == "SHUTDOWN":
                    return
                t0 = time.monotonic()
                response = self.on_command(msg) or ""
                latency_ms = (time.monotonic() - t0) * 1000
                log.info(f"cmd={msg!r} dispatch_ms={latency_ms:.1f}")
                if response:
                    try:
                        win32file.WriteFile(handle, response.encode("utf-8"))
                    except pywintypes.error:
                        pass
            except pywintypes.error as e:
                log.error(f"pipe IO error: {e}")
            finally:
                try:
                    win32file.FlushFileBuffers(handle)
                    win32pipe.DisconnectNamedPipe(handle)
                except pywintypes.error:
                    pass
                win32file.CloseHandle(handle)


# ----------------------------------------------------------------------
# Command dispatch
# ----------------------------------------------------------------------

def make_dispatcher(state: DaemonState, shutdown_event: threading.Event) -> Callable[[str], str]:
    def dispatch(msg: str) -> str:
        cmd = msg.strip().upper()
        if cmd == "START":
            try:
                _start_recording(state)
                return "OK\n"
            except Exception as e:
                logging.exception("START failed")
                return f"ERR {e}\n"
        if cmd == "STOP":
            try:
                _stop_recording(state)
                return "OK\n"
            except Exception as e:
                logging.exception("STOP failed")
                return f"ERR {e}\n"
        if cmd == "SHUTDOWN":
            logging.info("SHUTDOWN requested via pipe")
            shutdown_event.set()
            return "OK\n"
        if cmd == "STATUS":
            return json.dumps({
                "recording": state.recording,
                "model_loaded": state.stt_model is not None,
                "keystroke_enabled": state.keystroke_enabled,
                "device": state.device,
            }) + "\n"
        if cmd == "PING":
            return "PONG\n"
        return f"ERR unknown command: {msg!r}\n"

    return dispatch


# ----------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-keystroke", action="store_true",
                    help="Log transcripts to console instead of SendInput "
                         "(safe testing without random keystrokes everywhere)")
    ap.add_argument("--device", type=int, default=None,
                    help="sounddevice input device id (default: system default)")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    setup_logging(verbose=args.verbose)
    log = logging.getLogger("main")
    log.info(f"voice_dictation_daemon starting (PID {os.getpid()}, log={LOG_PATH})")

    state = DaemonState()
    state.keystroke_enabled = not args.no_keystroke
    state.device = args.device

    # Bootstrap models (synchronous so we don't accept a START before warm).
    load_models(state)

    # Wire the emitter callback that the STT worker invokes per chunk.
    # Phase 4 default = SendInput Unicode keystroke. Phase 5 wraps with
    # active-window safety + clipboard fallback.
    try:
        from voice.voice_dictation_emitter import keystroke_emitter
        from voice.voice_dictation_safety import safe_emit_factory
        state.extras["emitter"] = safe_emit_factory(keystroke_emitter)
    except ImportError:
        # Phase 4 alone (safety module not yet present): bare keystroke.
        from voice.voice_dictation_emitter import keystroke_emitter
        state.extras["emitter"] = keystroke_emitter

    log.info("Daemon ready — waiting for hotkey commands "
             f"(keystroke_enabled={state.keystroke_enabled})")

    shutdown_event = threading.Event()
    dispatcher = make_dispatcher(state, shutdown_event)

    server = PipeServer(state, dispatcher)
    server.start()

    try:
        while not shutdown_event.is_set():
            shutdown_event.wait(timeout=1.0)
    except KeyboardInterrupt:
        log.info("KeyboardInterrupt — shutting down")
    finally:
        if state.recording:
            try:
                _stop_recording(state)
            except Exception:
                logging.exception("error during forced stop")
        server.stop()
        server.join(timeout=2.0)
        log.info("Daemon exited cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
