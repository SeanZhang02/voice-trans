"""Recorder + STT pipeline for voice_dictation_daemon.

Phase 2: silero-vad chunked streaming
Phase 3: per-chunk SenseVoice STT + control-token strip + emitter callback

Pipeline:
  sounddevice.InputStream callback (512 samples / ~32ms)
    → StreamingVADChunker.feed() returns chunks at speech_end
       (0.5s ≤ chunk ≤ 3.0s, shorter merged into next via in-utterance pause)
    → chunk_queue
    → STTWorker thread consumes, calls funasr SenseVoiceSmall.generate()
       with numpy input + fs=16000 (skips ffmpeg dependency, gotchas #4)
    → strip_control_tokens removes <|zh|><|NEUTRAL|>… prefix
    → emitter(text) callback (Phase 3 default = log; Phase 4 wires SendInput)

Phase 4 will set state.extras["emitter"] to a SendInput Unicode keystroker.
Phase 5 will add ding playback at start_session + active-window safety in
the emitter.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

# Knobs (mirror voice_dictation_daemon constants)
SAMPLE_RATE = 16000
VAD_FRAME_SAMPLES = 512  # silero-vad expects exactly 512 @ 16kHz
MIN_CHUNK_S = 0.5
MAX_CHUNK_S = 3.0
SILENCE_FLUSH_MS = 200

log = logging.getLogger("recorder")


# ----------------------------------------------------------------------
# Streaming VAD chunker
# ----------------------------------------------------------------------

class StreamingVADChunker:
    """Feeds 512-sample frames to silero-vad VADIterator and yields chunks."""

    def __init__(self, vad_model, *,
                 threshold: float = 0.5,
                 min_silence_ms: int = SILENCE_FLUSH_MS,
                 min_chunk_s: float = MIN_CHUNK_S,
                 max_chunk_s: float = MAX_CHUNK_S):
        from silero_vad import VADIterator
        self.vad_iter = VADIterator(
            vad_model,
            threshold=threshold,
            sampling_rate=SAMPLE_RATE,
            min_silence_duration_ms=min_silence_ms,
            speech_pad_ms=30,
        )
        self.min_chunk_samples = int(min_chunk_s * SAMPLE_RATE)
        self.max_chunk_samples = int(max_chunk_s * SAMPLE_RATE)
        self.buffer: list[np.ndarray] = []
        self.buffered_samples = 0
        self.in_speech = False

    def feed(self, frame: np.ndarray) -> Optional[np.ndarray]:
        """Feed exactly VAD_FRAME_SAMPLES of float32 audio. Returns a chunk
        (numpy float32 1-D) when a speech segment ends, or None otherwise.
        """
        import torch
        if frame.shape[0] != VAD_FRAME_SAMPLES:
            raise ValueError(f"frame must be {VAD_FRAME_SAMPLES} samples, got {frame.shape[0]}")
        # silero-vad expects float32 tensor, raw scale (no normalization).
        event = self.vad_iter(torch.from_numpy(frame), return_seconds=True)

        if self.in_speech or event is not None:
            self.buffer.append(frame.copy())
            self.buffered_samples += frame.shape[0]

        if event is not None:
            if "start" in event:
                self.in_speech = True
            elif "end" in event:
                self.in_speech = False
                if self.buffered_samples >= self.min_chunk_samples:
                    return self._flush_locked()
                # else: too-short utterance, keep accumulating across the
                # silence. The next speech_start will continue the buffer.
                return None

        # Force flush if max chunk size exceeded mid-speech (avoid runaway).
        if self.buffered_samples >= self.max_chunk_samples:
            return self._flush_locked()

        return None

    def flush_pending(self) -> Optional[np.ndarray]:
        """Called by stop_session to emit whatever's left, regardless of size."""
        if self.buffered_samples > 0:
            return self._flush_locked()
        return None

    def _flush_locked(self) -> np.ndarray:
        chunk = np.concatenate(self.buffer)
        self.buffer = []
        self.buffered_samples = 0
        return chunk

    def reset(self) -> None:
        self.vad_iter.reset_states()
        self.buffer = []
        self.buffered_samples = 0
        self.in_speech = False


# ----------------------------------------------------------------------
# Recorder session state (attached to DaemonState.extras)
# ----------------------------------------------------------------------

@dataclass
class _Session:
    chunker: StreamingVADChunker = None
    stream: object = None              # sd.InputStream
    chunk_queue: queue.Queue = field(default_factory=queue.Queue)
    stt_thread: threading.Thread = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    frame_buffer: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))


def _on_audio_callback(indata, frames, time_info, status, *, session: _Session):
    """sounddevice InputStream callback. Slice into VAD frames and feed."""
    if status:
        log.warning(f"sounddevice status: {status}")
    # Single-channel float32 audio
    samples = indata[:, 0].astype(np.float32, copy=False)
    # Maintain a rolling sample buffer so we always feed VAD exactly 512 at a time
    if session.frame_buffer.size:
        samples = np.concatenate([session.frame_buffer, samples])
    n_full_frames = samples.size // VAD_FRAME_SAMPLES
    for i in range(n_full_frames):
        frame = samples[i * VAD_FRAME_SAMPLES:(i + 1) * VAD_FRAME_SAMPLES]
        try:
            chunk = session.chunker.feed(frame)
        except Exception:
            log.exception("VAD feed error")
            continue
        if chunk is not None:
            session.chunk_queue.put(chunk)
    leftover = n_full_frames * VAD_FRAME_SAMPLES
    session.frame_buffer = samples[leftover:].copy()


def _stt_worker(state, session: _Session) -> None:
    """Phase 3: run SenseVoice on each chunk and emit cleaned text.

    Latency reality on CPU PyTorch: ~150-250ms per 1-3s chunk (CPU-bound model
    forward). On GPU PyTorch (RTX 5090): expect 20-50ms per chunk. Either way
    the streaming feel comes from the chunk boundary, not the model latency:
    user sees text appear within ~200ms after each natural phrase pause.
    """
    from voice.voice_dictation_daemon import strip_control_tokens, strip_trailing_punct

    emitter = state.extras.get("emitter") or _default_log_emitter

    while not session.stop_event.is_set():
        try:
            chunk = session.chunk_queue.get(timeout=0.1)
        except queue.Empty:
            continue
        if chunk is None:
            break
        duration_s = chunk.shape[0] / SAMPLE_RATE
        peak = float(np.abs(chunk).max()) if chunk.size else 0.0
        try:
            t0 = time.monotonic()
            res = state.stt_model.generate(
                input=chunk,
                fs=SAMPLE_RATE,
                language="zh",
                use_itn=True,
            )
            stt_ms = (time.monotonic() - t0) * 1000
        except Exception:
            log.exception("STT generate() failed; dropping chunk")
            continue

        if isinstance(res, list) and res and isinstance(res[0], dict):
            raw_text = res[0].get("text", "")
        else:
            raw_text = str(res or "")
        text = strip_trailing_punct(strip_control_tokens(raw_text))

        log.info(
            "chunk dur=%.2fs peak=%.3f stt=%.0fms text=%r",
            duration_s, peak, stt_ms, text,
        )
        if not text:
            continue
        try:
            emitter(text, state=state, session=session)
        except Exception:
            log.exception("emitter(%r) failed", text)


def _default_log_emitter(text: str, *, state, session) -> None:
    """Default emitter: just log. Phase 4 replaces with SendInput keystroker."""
    log.info("[transcript] %s", text)


# ----------------------------------------------------------------------
# Public entry points called from voice_dictation_daemon
# ----------------------------------------------------------------------

def start_session(state) -> None:
    """Open audio stream + VAD chunker + STT worker."""
    if "session" in state.extras and state.extras["session"] is not None:
        log.warning("start_session called while a session is already active; ignoring")
        return

    if state.vad_model is None:
        raise RuntimeError("VAD model not loaded")

    import sounddevice as sd

    session = _Session()
    session.chunker = StreamingVADChunker(state.vad_model)

    def _callback(indata, frames, time_info, status):
        _on_audio_callback(indata, frames, time_info, status, session=session)

    session.stream = sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="float32",
        blocksize=VAD_FRAME_SAMPLES,
        device=state.device,
        callback=_callback,
    )
    session.stt_thread = threading.Thread(
        target=_stt_worker, args=(state, session),
        name="STTWorker", daemon=True,
    )
    session.stt_thread.start()
    session.stream.start()

    state.extras["session"] = session
    log.info("audio stream + VAD + STT worker started (device=%s)", state.device)

    # Phase 5: ding so user knows the mic is live (non-blocking).
    try:
        from voice.voice_dictation_safety import play_start_ding
        play_start_ding()
    except ImportError:
        pass


def stop_session(state) -> None:
    """Close stream, flush remaining audio, drain STT worker, cleanup."""
    session: Optional[_Session] = state.extras.pop("session", None)
    if session is None:
        log.warning("stop_session called with no active session")
        return

    try:
        session.stream.stop()
    finally:
        session.stream.close()

    # Flush any leftover frame_buffer through VAD (best-effort: pad with zeros)
    leftover = session.frame_buffer
    if leftover.size > 0:
        pad = np.zeros(VAD_FRAME_SAMPLES - leftover.size, dtype=np.float32)
        try:
            tail_chunk = session.chunker.feed(np.concatenate([leftover, pad]))
            if tail_chunk is not None:
                session.chunk_queue.put(tail_chunk)
        except Exception:
            log.exception("error flushing leftover frame buffer")

    final = session.chunker.flush_pending()
    if final is not None:
        session.chunk_queue.put(final)
        log.debug("queued final chunk on stop: %.2fs", final.shape[0] / SAMPLE_RATE)

    # Wait briefly for STT worker to drain, then signal stop.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if session.chunk_queue.empty():
            break
        time.sleep(0.05)
    session.stop_event.set()
    session.chunk_queue.put(None)
    session.stt_thread.join(timeout=2.0)
    log.info("audio stream + STT worker stopped")

    try:
        from voice.voice_dictation_safety import play_stop_ding
        play_stop_ding()
    except ImportError:
        pass
