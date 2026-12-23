# Overhaul plan

Goal: turn Jarvis into the full desktop assistant that the user's product prompt describes, with the
look of Hover, on top of the engine that already works. This replaces phases 5 to 8 of
`BUILD_PROMPT.md`. `PROGRESS.md` shows which stages are done.

The first reference repo has no licence. Its ideas may be used, but no code, styles, shaders, logo or
images. On 2026-12-23 the user chose Hover 0.9.10 (MIT) as the interface instead, "exactly like" it, with
useful parts of Hover 0.2.13 (MIT). Its code may be reused with its notice in `THIRD_PARTY_NOTICES.md`.

## Decided
- Approval prompts stay for everything that asks today (user, 2026-12-23).
- Restart and shutdown become available, with an on-screen confirmation every time (user, 2026-12-23).
  Voice cannot confirm. Deleting files and running commands stay blocked.
- Existing speech recognition (Parakeet), Piper, registry, policy, audit and file sandbox are kept.

## Departures from the product prompt
| Prompt | Here | Reason |
|---|---|---|
| Electron and Node at run time | Hover's own web page, built by esbuild, in Qt WebEngine | No Node at run time |
| FastAPI, WebSockets, local port | Qt WebChannel inside the process | No port that other programs can use to approve actions |
| Faster-Whisper | Parakeet, already built and faster here | Faster-Whisper stays an option |
| `qwen3.5:4b` for everyone | `qwen3:8b` by default; smaller model chosen by hardware at setup | Measured with the real tools |

Measured on the development PC, 2026-12-23:
- Qt WebEngine 6.12.1, 1920x1080, 60,000 moving points: 60 fps, 21 % of one CPU core, 260 MB of memory,
  about 340 MB on disk. The page's own network access was blocked. A bare test page, not the dashboard.
- `qwen3:8b` in Ollama with 5 sample tools: 10 of 10 sensible replies, 0.2 to 0.4 s each once loaded,
  22 s for the first load, 7.6 GB of graphics memory in use in total. One run, not a full evaluation.
- `mediapipe` 1.5.0 resolves together with `numpy` 2.5.5. Not yet run.

## Stages
Each stage ends with working software, tests, a check on the real PC and a commit.

1. **Local brain and quick commands.** Ollama provider beside Anthropic, loopback only, no cloud models,
   clear "not running" and "model missing" messages, preload, cancel. Fixed commands that skip the model
   but still go through the registry. Tier 1 actions ask once untrusted text
   was read, until the conversation is reset. A call denied in this turn is not asked again. Restart and shutdown with confirmation.
2. **Hover interface.** The four windows of Hover 0.9.10 (console, command bar, target marker, approval
   card) with its pages: session, voice, research, studio, code, memory, connections. Python answers each
   thing a page asks for. Hands-free calls, chats, notes, reading and clicking controls in the front
   window, and more model providers came with it. This replaced the planned globe dashboard.
   Left out: Google Workspace, the phone companion, the connection for other AI apps, signing in with a
   ChatGPT or Claude subscription, and Hover's cloud voices. Hover's mode without approval became
   "Read only", because approval prompts stay.
3. **Hands-free.** "Hey Jarvis" by wake model, then a check of the recognised text; muted while speaking;
   follow-up window; chime; sleep and wake.
4. **Memory and daily tools.** Notes exist since stage 2, unencrypted. Edit and export; reminders,
   timers, alarms, to-do; weather (off until a city is set); calculations and units; daily briefing.
5. **Hand gestures.** Camera off by default, separate worker, skeleton preview, globe control, swipes,
   thumbs-up to listen, fist to sleep. A gesture can never approve an action.
6. **Installer.** One `Setup.exe` per user, first-run window with hardware check and resumable, verified
   downloads, diagnostics and repair, autostart, updates that keep data, uninstaller, build script and
   GitHub Actions, user guide, test report with PASS, FAIL and NOT TESTED.

Computer use from the old Phase 6 came with stage 2, one approved step at a time and without pictures.

## Checked details
- Never fall back from the local model to a cloud one. Also refuse Ollama models that run remotely, by
  their reported remote fields and not only by name.
- With the local model, no API key is needed or read. Texts that say data leaves the PC must follow the
  chosen model. Clipboard reading still asks.
- Set the context length and answer length ourselves. Make the time the model stays loaded a setting, and
  unload it on exit, because it uses about 8 GB of graphics memory.
- Put the current time in the newest user message. Consider speaking the first finished sentence early.
- "Pause" now sends a play/pause toggle and can start music. Use separate commands.
- Dashboard commands go through the controller's worker, never straight to the registry on the UI thread.
- Notes: the audit log records the whole request, so an encrypted note would still be readable there.
  Hide the request for these tools. Offer an export, since a key tied to Windows does not move to a new PC.
- Weather needs two tools: the saved city without a question, and any other city with one.
- The installer lets the user choose the data folder. Settle the wake model's licence before stage 3.

## Open before anything is published
- Piper is GPL-3.0-or-later: publish the project under a compatible licence, or replace Piper.
- J.A.R.V.I.S. is a Marvel/Disney character name. Choose a public name and an original logo.
- The ready-made "hey_jarvis" wake model is believed to be non-commercial. Check, or train our own.
- Terms of the voices, Parakeet and Open-Meteo for a public, monetised release.
- An unsigned installer triggers Windows warnings. Signing costs money.
- Clean Windows 10 and 11 tests need virtual machines.
