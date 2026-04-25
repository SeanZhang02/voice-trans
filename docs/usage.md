# System 1 — Voice Dictation (hold-to-talk → current window)

Sean's "press and dictate Chinese into whatever window has focus right now"
utility. Streams transcript chunks via Win32 SendInput Unicode keystrokes —
text appears in the prompt input *while you are still talking*, not after.

This is **System 1**. It is a deliberately tiny, single-purpose dictation
tool. It does **not** wake-listen, route intent through an LLM, or write to
`wiki/raw/` — that is the separate System 2 (Second Brain voice agent). The
two share the SenseVoice install on disk and nothing else.

## What it does

```
Hold Ctrl+Alt+V  →  daemon records mic
   ↓ silero-vad chops at silence breaks (0.5–3s chunks)
   ↓ each chunk → SenseVoice STT → strip <|zh|> control tokens
   ↓ SendInput Unicode keystroke → foreground window prompt
Release Ctrl+Alt+V  →  flush final chunk, return to idle
```

Hot-path latency target: **< 100ms** from key-press to mic-live (no model
cold-load on every press, daemon is long-running).

## What it explicitly does *not* do

| Out of scope                  | Why                                                |
|-------------------------------|----------------------------------------------------|
| Wake-word listener            | That's System 2. Sean wants explicit hotkey here.  |
| TTS reply playback            | Spec says no, terminal output is enough.           |
| Voice → `wiki/raw/` archive   | System 2's job (Day 3 runbook).                    |
| LLM intent routing            | Violates Preactive Daemon — hotkey *is* the intent.|
| Toggle hotkey / VAD auto-stop | Sean explicitly chose hold-to-talk semantics.      |
| Clipboard as primary output   | Kept only as fallback when window is unsafe.       |

## Components

| File                                            | Role                                                   |
|-------------------------------------------------|--------------------------------------------------------|
| `voice/voice_dictation_daemon.py`               | Long-running process. Loads models, listens on named pipe, dispatches START/STOP. |
| `voice/voice_dictation_recorder.py`             | sounddevice → silero-vad chunker → STT worker thread.  |
| `voice/voice_dictation_emitter.py`              | Win32 SendInput KEYEVENTF_UNICODE keystroke injector.  |
| `voice/voice_dictation_safety.py`               | Active-window class whitelist + clipboard fallback + ding. |
| `voice/voice_dictation_client.py`               | Tiny CLI for manual pipe testing (`START`, `STOP`, `STATUS`, `PING`, `SHUTDOWN`). |
| `capture/voice_dictation.ahk`                   | AHK v2 hold-to-talk hotkey → writes to named pipe.     |
| `scheduler/voice_dictation_daemon_install.ps1`  | Register daemon with Windows Task Scheduler at logon.  |
| `tests/test_voice_dictation_daemon.py`          | 18 behavior tests (no real mic / model required).      |

## Architecture quick-tour

The daemon (`voice_dictation_daemon.py`) is the only long-lived process.
On boot it loads silero-vad + SenseVoice, warms each with one second of
silence, then spawns a Win32 named-pipe server on `\\.\pipe\sb-voice-dict`.

The AHK script (`capture/voice_dictation.ahk`) does *not* spawn Python on
each press. It opens the pipe directly via `FileOpen` and writes a single
line `START\n` or `STOP\n`, which the daemon dispatches synchronously.
Python startup cost is ~250ms, which would have killed hold-to-talk
responsiveness. AHK pipe write is < 5ms.

`START` opens a sounddevice `InputStream` callback that feeds 512-sample
frames into a `StreamingVADChunker`. Whenever silero-vad returns a
`speech_end` event *and* the buffered audio is ≥ 0.5s, the chunk is pushed
to a queue. A worker thread pops chunks, calls `SenseVoiceSmall.generate()`
with **numpy + fs=16000** (skipping torchcodec/ffmpeg — Windows has no
ffmpeg by default; see `feedback_voice_stack_windows_gotchas.md` #4), then
strips SenseVoice's control-token prefix `<|zh|><|NEUTRAL|>…` (gotchas #5).

The cleaned text is passed to the configured emitter. The default emitter
is `safe_emit_factory(keystroke_emitter)` — it inspects the foreground
window's class name, calls SendInput when the class is whitelisted, or
copies to clipboard + logs a warning when it isn't. Detection failures
fail closed to clipboard so a transient win32 hiccup never injects
keystrokes into the wrong app.

## Setup

### 1. Install Python dependencies

```powershell
pip install silero-vad pywin32
# already installed by Week 0: funasr sounddevice torch numpy pyperclip
```

### 2. Verify SenseVoice model is on disk

The model lives at the funasr cache dir (`~/.cache/modelscope/hub/iic/SenseVoiceSmall/`).
If you've already passed Gate 2 (`voice/gate2_stt_latency.py`), it's there.

### 3. Launch the AHK script

Double-click `capture\voice_dictation.ahk` (AHK v2.0+ required). The
script:

- spawns the daemon as a child Python process (visible console window so
  you can watch model load),
- polls for daemon readiness (`Ctrl+Alt+V` doesn't fire until the pipe is
  up — the systray TrayTip tells you "ready" when it's safe to talk),
- shuts the daemon back down when you exit AHK (right-click systray →
  Exit). Nothing lingers in RAM.

That's the entire flow. **No boot-time daemon, no Task Scheduler.** The
model loads when you opt in by launching the AHK script and unloads when
you exit it.

If you'd rather have the daemon ready the instant you log in (always-on
mode), see "Alternative: Task Scheduler at logon" below.

### Alternative: Task Scheduler at logon

For an always-on setup where the daemon loads at user logon and the AHK
script just attaches:

```powershell
& .\scheduler\voice_dictation_daemon_install.ps1 -Run
```

`-Run` launches it once for verification. After that it auto-starts at
every Windows logon. Tail `%TEMP%\sb_voice_dict.log` to see model load
progress.

To remove:

```powershell
& .\scheduler\voice_dictation_daemon_install.ps1 -Uninstall
```

When the Task Scheduler daemon is already running, double-clicking the
AHK script just attaches to it (no second daemon spawned, AHK exit will
**not** shut it down).

## Daily usage

```
Focus the window you want to type into  (terminal, VS Code, Claude Code, Notepad, …)
Hold Ctrl+Alt+V
   ↓ start ding (winsound MB_OK)
Speak Chinese normally
   ↓ chunks land in the prompt as you talk
Release Ctrl+Alt+V
   ↓ stop ding (winsound MB_ICONASTERISK)
   ↓ final chunk flushes
Review what landed → press Enter
```

## Manual control (no AHK)

When AHK isn't running you can still talk to the daemon:

```powershell
python -m voice.voice_dictation_client PING       # check daemon alive
python -m voice.voice_dictation_client STATUS     # JSON status
python -m voice.voice_dictation_client START      # begin recording
# ... speak ...
python -m voice.voice_dictation_client STOP       # flush + idle
python -m voice.voice_dictation_client SHUTDOWN   # exit daemon process
```

You can also run the daemon foregrounded for debugging:

```powershell
python -m voice.voice_dictation_daemon --no-keystroke --verbose
```

`--no-keystroke` logs transcripts to console instead of typing them — safe
for testing without random keystrokes leaking everywhere.

## Whitelisted foreground apps

These window classes get keystroke injection. Anything else falls back to
clipboard + warn. Edit `voice/voice_dictation_safety.py` `WHITELIST` to
add more.

| Class                           | App                                              |
|---------------------------------|--------------------------------------------------|
| `WindowsTerminal`, `CASCADIA_HOSTING_WINDOW_CLASS` | Windows Terminal (PowerShell, cmd, WSL panes) |
| `ConsoleWindowClass`            | Classic conhost (cmd.exe / legacy PowerShell)    |
| `mintty`                        | Git Bash / MSYS2                                 |
| `Chrome_WidgetWin_1`            | VS Code, Cursor, Claude Code Desktop, Obsidian, Notion (all Electron) |
| `AutoHotkey`, `AutoHotkeyGUI`   | AHK GUI windows                                  |
| `Notepad`                       | Notepad                                          |

## Troubleshooting

### Hotkey does nothing

```powershell
python -m voice.voice_dictation_client PING
```

`PONG` → daemon is up; check AHK is loaded (systray tooltip exists).
Anything else → daemon is not running, run the install script with
`-Run`, or start manually:

```powershell
python -m voice.voice_dictation_daemon
```

### Text appears in the wrong app / nowhere visible

Foreground window class isn't whitelisted. Look at
`%TEMP%\sb_voice_dict.log` for a line like:

```
WARNING active window class='MozillaWindowClass' title='…' not in whitelist;
copied transcript to clipboard instead of keystroking: …
```

Either paste from clipboard, or add the class to `WHITELIST` and reload
the daemon (`SHUTDOWN` then re-run install or manual start).

### Chinese accuracy looks worse than `gate2_stt_latency.py`

Make sure you're not passing `--no-keystroke` and that you're holding the
hotkey for ≥ 0.5s (chunks shorter than that get merged forward; really
short utterances may end up in the next chunk). SenseVoice quality drops
on chunks < 0.3s — the chunker enforces a 0.5s minimum.

### English code-switching turns into pinyin

Known SenseVoice limitation (gotchas #5). Acronyms like "API" become
"a p i" and tier labels like "L0" become "l 零". If you need to dictate
heavy English, type or copy-paste — System 1 is Chinese-first by design.

### Daemon crashes / model load fails

Tail `%TEMP%\sb_voice_dict.log`. Common causes:
- ffmpeg error from funasr — should not happen because we pass numpy
  arrays, but if it does, your daemon is loading an older copy of
  `voice_dictation_recorder.py`. Restart.
- silero-vad hash mismatch on first run — `pip install --upgrade
  silero-vad`.
- CUDA OOM — set `CUDA_VISIBLE_DEVICES=` to force CPU; SenseVoice runs
  fine on CPU at ~150–250 ms per 1–3s chunk.

## Tests

```powershell
python -m pytest tests/test_voice_dictation_daemon.py -v
```

18 behavior tests, each pinned to one design property (control-token
strip, chunk size invariants, whitelist routing, fail-closed on win32
detection error). They stub `win32gui` / `winsound` / `pyperclip` so they
run on any platform.

## Future work (not in v1)

- Multi-language toggle (zh ↔ en)
- Custom vocabulary boost (so "claude code" / "gstack" don't get
  mangled)
- Voice command macros à la Wispr Flow ("send", "delete that", "new
  line")
- Recording history / replay

Track these in a follow-up issue if Sean ends up wanting them after
dogfooding.

## Related

- `feedback_voice_stack_windows_gotchas.md` — the 7 Windows / Py 3.13 /
  RTX 5090 gotchas this implementation routes around.
- `voice/gate2_stt_latency.py` — the SenseVoice load + numpy-input
  pattern reused by the daemon.
- `capture/hotkey_v2.ahk` — System 2 capture hotkey (Ctrl+Alt+W). Lives
  in the same repo; orthogonal feature.
- `scheduler/dream.ps1` — Task Scheduler registration pattern this
  installer follows.
