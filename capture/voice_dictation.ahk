; Second Brain — System 1 Voice Dictation hotkey (AutoHotKey v2)
;
; Self-contained launcher: double-click this file and it
;   1. spawns voice_dictation_daemon as a child Python process,
;   2. polls until model load finishes (~7-10s on first run, faster after),
;   3. registers Ctrl+Alt+V hold-to-talk *only after the daemon is ready*
;      (so an early keypress can't fire a pipe-error TrayTip),
;   4. when you exit AHK (right-click systray → Exit), shuts the daemon
;      down too so nothing lingers in RAM.
;
; Use case: opt-in dictation. No daemon at boot, no Task Scheduler — model
; only loads when you double-click. Reverse install path of the Task
; Scheduler approach (preferred when you want full control over when the
; daemon is alive).
;
; Verified against AutoHotkey v2.0.11+

#Requires AutoHotkey v2.0
#SingleInstance Force

PIPE_PATH := "\\.\pipe\sb-voice-dict"

; Repo root = parent of this script's directory.
; A_ScriptDir = …\second-brain\capture; OutDir of SplitPath is the parent.
SplitPath(A_ScriptDir, , &RepoRoot)

; python.exe must be on PATH.
; -u disables stdout buffering so the console window streams in real time.
DaemonCmd := 'python.exe -u -m voice.voice_dictation_daemon'

global DaemonPid := 0
global DaemonOwned := false  ; true = we spawned it; we shut it down on exit

PingDaemon() {
    ; Quick liveness probe: open the named pipe, immediately close. If
    ; the daemon's pipe server isn't listening (still loading, or never
    ; spawned), FileOpen returns 0 / throws.
    global PIPE_PATH
    try {
        f := FileOpen(PIPE_PATH, "w")
        if !f
            return false
        f.Close()
        return true
    } catch {
        return false
    }
}

SendDaemonCommand(cmd) {
    global PIPE_PATH
    try {
        f := FileOpen(PIPE_PATH, "w")
        if !f {
            TrayTip("Voice Dictation", "daemon not running", "Mute")
            SetTimer(() => TrayTip(), -3000)
            return
        }
        f.Write(cmd "`n")
        f.Close()
    } catch as e {
        TrayTip("Voice Dictation", "pipe error: " e.Message, "Mute")
        SetTimer(() => TrayTip(), -3000)
    }
}

EnsureDaemonRunning() {
    global DaemonPid, DaemonOwned, DaemonCmd, RepoRoot

    ; Already up (e.g. you launched the daemon manually from a terminal,
    ; or via Task Scheduler)? Attach without spawning a duplicate.
    if PingDaemon() {
        TrayTip("Voice Dictation", "daemon already running — attached", "Iconi")
        SetTimer(() => TrayTip(), -3000)
        return true
    }

    ; Spawn. Console window is visible on purpose so the model-load
    ; progress is observable. Change the third arg to "Hide" if you
    ; prefer it silent (you can still tail %TEMP%\sb_voice_dict.log).
    try {
        Run(DaemonCmd, RepoRoot, , &DaemonPid)
        DaemonOwned := true
    } catch as e {
        TrayTip("Voice Dictation", "failed to spawn daemon: " e.Message, "Error")
        return false
    }

    ; Poll for readiness. Cold load on a fresh boot ≈ 7-10s; warm
    ; subsequent runs (model already in OS file cache) ≈ 3-5s. 30s
    ; timeout is generous.
    TrayTip("Voice Dictation", "starting daemon (model load ~7-10s)…", "Iconi")
    Loop 60 {
        Sleep(500)
        if PingDaemon() {
            SetTimer(() => TrayTip(), -1500)
            TrayTip("Voice Dictation", "ready — Hold Ctrl+Alt+V to dictate", "Iconi")
            SetTimer(() => TrayTip(), -3000)
            return true
        }
    }
    TrayTip("Voice Dictation", "daemon failed to start in 30s — see %TEMP%\sb_voice_dict.log", "Error")
    return false
}

; Register exit handler BEFORE we spawn anything, so a SHUTDOWN propagates
; even if the user closes AHK during model load.
OnExit(ShutdownDaemonOnExit)
ShutdownDaemonOnExit(reason, exitCode) {
    global DaemonOwned
    if DaemonOwned
        SendDaemonCommand("SHUTDOWN")
}

A_IconTip := "Voice Dictation — starting daemon…"

; Spawn / attach. Hotkeys are NOT registered yet, so an early keypress
; can't trigger a pipe error TrayTip during model load.
if !EnsureDaemonRunning() {
    ExitApp(2)
}

; Daemon is ready — register hotkeys dynamically (only fires from now on).
;   ~ = pass-through (don't block the original Ctrl+Alt+V combo)
;   ^ = Ctrl, ! = Alt; the " Up" variant fires on key release.
Hotkey "~^!v",    (*) => SendDaemonCommand("START")
Hotkey "~^!v Up", (*) => SendDaemonCommand("STOP")

A_IconTip := "Voice Dictation — Hold Ctrl+Alt+V (right-click → Exit to stop daemon)"
