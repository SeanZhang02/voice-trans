"""Behavior tests for System 1 voice dictation modules.

Covers the design properties spec'd in
~/.claude/projects/C--Claude-Code-Beta/memory/project_system1_voice_dictation.md
Phase 5 acceptance:

- Phase 3: SenseVoice control tokens (<|zh|> etc.) are stripped before
  the emitter sees the text (gotchas #5).
- Phase 2: StreamingVADChunker emits chunks only when the buffered audio
  >= MIN_CHUNK_S, force-flushes at MAX_CHUNK_S, and merges short utterances
  across silence rather than emitting noise-sized fragments.
- Phase 5: safe_emit_factory routes to the inner emitter when the active
  window class is whitelisted, falls back to clipboard when not, and
  fails closed (clipboard fallback) when window detection raises.
"""
from __future__ import annotations

import sys
import types
from unittest import mock

import numpy as np
import pytest


# ----------------------------------------------------------------------
# Stub Windows-only modules so this test file runs on any platform CI.
# pywin32 / winsound only exist on Windows; the modules under test import
# them lazily inside functions, so we install stubs before importing.
# ----------------------------------------------------------------------

def _install_win_stubs() -> None:
    if "win32gui" not in sys.modules:
        win32gui = types.ModuleType("win32gui")
        win32gui.GetForegroundWindow = lambda: 0
        win32gui.GetClassName = lambda hwnd: ""
        win32gui.GetWindowText = lambda hwnd: ""
        sys.modules["win32gui"] = win32gui
    if "winsound" not in sys.modules:
        winsound = types.ModuleType("winsound")
        winsound.MB_OK = 0
        winsound.MB_ICONASTERISK = 0
        winsound.MessageBeep = lambda *_a, **_k: None
        sys.modules["winsound"] = winsound
    if "pyperclip" not in sys.modules:
        pyperclip = types.ModuleType("pyperclip")
        pyperclip._buffer = {"text": ""}
        def _copy(s):
            pyperclip._buffer["text"] = s
        pyperclip.copy = _copy
        sys.modules["pyperclip"] = pyperclip


_install_win_stubs()

from voice.voice_dictation_daemon import strip_control_tokens, strip_trailing_punct  # noqa: E402
from voice import voice_dictation_safety as safety  # noqa: E402


# ----------------------------------------------------------------------
# Phase 3 — control token stripping
# ----------------------------------------------------------------------

class TestStripControlTokens:
    def test_strips_sensevoice_prefix(self):
        raw = "<|zh|><|NEUTRAL|><|Speech|><|woitn|>你好测试"
        assert strip_control_tokens(raw) == "你好测试"

    def test_strips_mid_string_tokens(self):
        raw = "前段<|EVENT|>后段"
        assert strip_control_tokens(raw) == "前段后段"

    def test_no_tokens_passthrough(self):
        assert strip_control_tokens("普通文本") == "普通文本"

    def test_empty(self):
        assert strip_control_tokens("") == ""

    def test_only_tokens(self):
        assert strip_control_tokens("<|zh|><|NEUTRAL|>") == ""

    def test_strips_whitespace(self):
        assert strip_control_tokens("  <|zh|>hello   ") == "hello"


# ----------------------------------------------------------------------
# Trailing-punctuation strip — keeps streaming chunks fluent.
# SenseVoice tacks "。" / "?" / "!" onto every chunk; multi-chunk
# concatenation reads as carved-up sentences ("你好。测试测试。") instead
# of one fluent line. Strip the trailing mark; preserve internal commas.
# ----------------------------------------------------------------------

class TestStripTrailingPunct:
    def test_strips_chinese_period(self):
        assert strip_trailing_punct("你好。") == "你好"

    def test_strips_chinese_question(self):
        assert strip_trailing_punct("能听到我吗？") == "能听到我吗"

    def test_strips_chinese_exclamation(self):
        assert strip_trailing_punct("好厉害！") == "好厉害"

    def test_strips_english_period(self):
        assert strip_trailing_punct("hello world.") == "hello world"

    def test_strips_multiple_terminal_marks(self):
        assert strip_trailing_punct("really?!") == "really"

    def test_preserves_internal_commas(self):
        # Internal punctuation reflects a real pause inside the chunk —
        # keep it so the merged sentence reads naturally.
        assert strip_trailing_punct("呃，cloud 你能听到我吗？") == "呃，cloud 你能听到我吗"

    def test_passthrough_when_no_trailing(self):
        assert strip_trailing_punct("没标点") == "没标点"

    def test_empty_string(self):
        assert strip_trailing_punct("") == ""

    def test_only_punctuation(self):
        assert strip_trailing_punct("。。。") == ""

    def test_pipeline_with_control_tokens(self):
        raw = "<|zh|><|NEUTRAL|>测试测试。"
        assert strip_trailing_punct(strip_control_tokens(raw)) == "测试测试"


# ----------------------------------------------------------------------
# Phase 2 — VAD chunker behaviour
# ----------------------------------------------------------------------

class _FakeVADIterator:
    """Stand-in for silero-vad VADIterator. We control the events directly."""

    def __init__(self, scripted_events):
        self.scripted = list(scripted_events)
        self.calls = 0

    def __call__(self, frame_tensor, return_seconds=False):
        ev = self.scripted[self.calls] if self.calls < len(self.scripted) else None
        self.calls += 1
        return ev

    def reset_states(self):
        self.calls = 0


@pytest.fixture
def chunker_module(monkeypatch):
    """Patch silero_vad.VADIterator + torch.from_numpy so we can drive
    StreamingVADChunker without the real models."""
    import torch
    fake_silero = types.ModuleType("silero_vad")
    fake_silero.VADIterator = lambda *a, **k: _FakeVADIterator([])
    monkeypatch.setitem(sys.modules, "silero_vad", fake_silero)
    monkeypatch.setattr(torch, "from_numpy", lambda x: x)

    # Re-import recorder under the patched silero_vad
    if "voice.voice_dictation_recorder" in sys.modules:
        del sys.modules["voice.voice_dictation_recorder"]
    from voice import voice_dictation_recorder as rec
    return rec


def _make_frame(rec_mod):
    return np.zeros(rec_mod.VAD_FRAME_SAMPLES, dtype=np.float32)


def test_chunker_too_short_does_not_emit(chunker_module):
    rec = chunker_module
    chunker = rec.StreamingVADChunker.__new__(rec.StreamingVADChunker)
    chunker.vad_iter = _FakeVADIterator([
        {"start": 0.0},   # frame 0: speech start
        None, None,       # 2 frames buffered (~96ms < 0.5s)
        {"end": 0.1},     # frame 3: speech end (still under MIN_CHUNK_S)
    ])
    chunker.min_chunk_samples = int(rec.MIN_CHUNK_S * rec.SAMPLE_RATE)
    chunker.max_chunk_samples = int(rec.MAX_CHUNK_S * rec.SAMPLE_RATE)
    chunker.buffer = []
    chunker.buffered_samples = 0
    chunker.in_speech = False

    results = [chunker.feed(_make_frame(rec)) for _ in range(4)]
    # Last event is "end" but buffered < MIN_CHUNK_S → returns None and keeps
    # buffer for next utterance instead of emitting a noise fragment.
    assert all(r is None for r in results)


def test_chunker_emits_when_min_reached(chunker_module):
    rec = chunker_module
    # Need >= 0.5s = 8000 samples = 16 frames of 512.
    n_frames = (int(rec.MIN_CHUNK_S * rec.SAMPLE_RATE) // rec.VAD_FRAME_SAMPLES) + 2

    events = [{"start": 0.0}] + [None] * (n_frames - 2) + [{"end": 0.5}]
    chunker = rec.StreamingVADChunker.__new__(rec.StreamingVADChunker)
    chunker.vad_iter = _FakeVADIterator(events)
    chunker.min_chunk_samples = int(rec.MIN_CHUNK_S * rec.SAMPLE_RATE)
    chunker.max_chunk_samples = int(rec.MAX_CHUNK_S * rec.SAMPLE_RATE)
    chunker.buffer = []
    chunker.buffered_samples = 0
    chunker.in_speech = False

    chunks = []
    for _ in range(n_frames):
        out = chunker.feed(_make_frame(rec))
        if out is not None:
            chunks.append(out)
    assert len(chunks) == 1
    assert chunks[0].shape[0] >= chunker.min_chunk_samples


def test_chunker_force_flush_at_max(chunker_module):
    rec = chunker_module
    # Continuous speech > MAX_CHUNK_S forces a flush even without an "end"
    # event. Otherwise a long monologue would never emit until the user
    # paused, breaking streaming UX.
    n_frames = (int(rec.MAX_CHUNK_S * rec.SAMPLE_RATE) // rec.VAD_FRAME_SAMPLES) + 2

    events = [{"start": 0.0}] + [None] * (n_frames - 1)
    chunker = rec.StreamingVADChunker.__new__(rec.StreamingVADChunker)
    chunker.vad_iter = _FakeVADIterator(events)
    chunker.min_chunk_samples = int(rec.MIN_CHUNK_S * rec.SAMPLE_RATE)
    chunker.max_chunk_samples = int(rec.MAX_CHUNK_S * rec.SAMPLE_RATE)
    chunker.buffer = []
    chunker.buffered_samples = 0
    chunker.in_speech = False

    flushed = False
    for _ in range(n_frames):
        out = chunker.feed(_make_frame(rec))
        if out is not None:
            flushed = True
            break
    assert flushed, "should force-flush at MAX_CHUNK_S even with no speech_end"


def test_chunker_flush_pending(chunker_module):
    rec = chunker_module
    chunker = rec.StreamingVADChunker.__new__(rec.StreamingVADChunker)
    chunker.vad_iter = _FakeVADIterator([])
    chunker.min_chunk_samples = int(rec.MIN_CHUNK_S * rec.SAMPLE_RATE)
    chunker.max_chunk_samples = int(rec.MAX_CHUNK_S * rec.SAMPLE_RATE)
    chunker.buffer = [np.ones(100, dtype=np.float32)]
    chunker.buffered_samples = 100
    chunker.in_speech = False

    out = chunker.flush_pending()
    assert out is not None and out.shape[0] == 100
    assert chunker.buffered_samples == 0


# ----------------------------------------------------------------------
# Phase 5 — active window safety + ding
# ----------------------------------------------------------------------

class TestWindowSafety:
    def test_whitelisted_class_is_safe(self):
        with mock.patch.object(safety, "get_active_window_info",
                               return_value=(123, "WindowsTerminal", "PowerShell")):
            safe, cls, _ = safety.is_active_window_safe()
            assert safe is True
            assert cls == "WindowsTerminal"

    def test_unknown_class_is_unsafe(self):
        with mock.patch.object(safety, "get_active_window_info",
                               return_value=(123, "MozillaWindowClass", "Firefox")):
            safe, cls, _ = safety.is_active_window_safe()
            assert safe is False
            assert cls == "MozillaWindowClass"

    def test_extra_whitelist_extends_safe_set(self):
        with mock.patch.object(safety, "get_active_window_info",
                               return_value=(123, "Custom", "x")):
            safe, _, _ = safety.is_active_window_safe(extra_whitelist={"Custom"})
            assert safe is True


class TestSafeEmitFactory:
    def _make_state(self, extras=None):
        s = types.SimpleNamespace()
        s.extras = extras or {}
        return s

    def test_routes_to_inner_when_safe(self):
        inner_calls = []
        def inner(text, *, state, session):
            inner_calls.append(text)
        wrapped = safety.safe_emit_factory(inner)
        with mock.patch.object(safety, "is_active_window_safe",
                               return_value=(True, "WindowsTerminal", "")):
            wrapped("你好", state=self._make_state(), session=None)
        assert inner_calls == ["你好"]

    def test_clipboard_fallback_when_unsafe(self):
        inner_calls = []
        def inner(text, *, state, session):
            inner_calls.append(text)
        wrapped = safety.safe_emit_factory(inner)
        with mock.patch.object(safety, "is_active_window_safe",
                               return_value=(False, "Firefox", "ad")):
            wrapped("乱写到 firefox", state=self._make_state(), session=None)
        # Inner emitter must NOT have been called.
        assert inner_calls == []
        # Clipboard module (stubbed) received the text.
        import pyperclip
        assert pyperclip._buffer["text"] == "乱写到 firefox"

    def test_fail_closed_on_detection_error(self):
        inner_calls = []
        def inner(text, *, state, session):
            inner_calls.append(text)
        wrapped = safety.safe_emit_factory(inner)
        with mock.patch.object(safety, "is_active_window_safe",
                               side_effect=RuntimeError("win32 boom")):
            wrapped("oops", state=self._make_state(), session=None)
        assert inner_calls == []  # never typed into anything
        import pyperclip
        assert pyperclip._buffer["text"] == "oops"  # clipboard fallback fired


class TestDingPlayback:
    def test_play_start_ding_does_not_raise(self):
        # Stub winsound MessageBeep is a no-op; this just exercises the path.
        safety.play_start_ding()

    def test_play_stop_ding_does_not_raise(self):
        safety.play_stop_ding()
