# Progress

- [x] Phase 0: Foundations
- [x] Phase 1: Text brain, registry, safety skeleton
- [x] Phase 2: Voice I/O with push-to-talk
- [x] Phase 3: Core PC actions and policy matrix (demo by hand still to do, see below)
- [ ] Phase 4: Overlay HUD and approval cards
- [ ] Phase 5: Wake word and hands-free
- [ ] Phase 6: Computer use / vision (optional)
- [ ] Phase 7: Memory, routines, fast path
- [ ] Phase 8: Packaging and hardening

## Decisions
These may make the safety invariants in `docs/BUILD_PROMPT.md` stricter, never looser.

- `sounddevice` was added in Phase 0 because its acceptance criteria require listing audio devices.
- `open_app` is Tier 1, which is allowed without approval, but the Phase 1 acceptance criteria send
  "open notepad" through approval. Resolution: policy supports a per-tool override that can only
  make a tool stricter (allow -> ask -> block), and Phase 1 ships with `open_app` set to ask.
- The audit log lives in the project's `data` folder, not `%LOCALAPPDATA%`, because the user wants the
  project kept on E:. Revisit when packaging in Phase 8.
- The SDK never retries and always gets the key and API address explicitly. Anthropic credentials,
  headers and addresses set up for other tools are ignored; the system `HTTPS_PROXY` still applies.
- Model requests run on a daemon thread so that Ctrl+C works at once. Tools stay on the main thread,
  so a cancelled request can never run one.
- The CLI approval prompt has no timeout, since waiting runs nothing. The Phase 4 card adds 45 s.
- Speech models live in `data/models` and are pinned by revision and hash. Parakeet runs as int8 on
  the CPU, which is fast enough that no GPU runtime is needed. `onnx-asr` offers no hotwords for it.
- `silero-vad` from PyPI needs PyTorch, so its ONNX file is run directly with `onnxruntime`.
- `soxr` is not used: Windows converts to and from the device sample rate.
- `faster-whisper` is an optional extra (`--extra whisper`) whose model files are placed by hand.
  `pyttsx3` is left out, since Piper works.
- Piper is GPL-3.0-or-later, and so is its bundled espeak-ng. The repo has no licence yet; choose a
  GPL-compatible one, or replace Piper, before distributing a build (Phase 8).
- Push-to-talk polls two keys instead of installing a keyboard hook. Default: Right Ctrl.
- With push-to-talk, releasing the key ends the utterance; the 600 ms silence rule is used only
  without a key (`mic-test`, later the wake word).
- Pressing the talk key or Esc at an approval prompt denies it.
- The registry checks for cancellation after the `intent` record, so a cancelled action is logged as
  `intent` then `interrupted` and does not run.
- Approval needs a real console. NUL is refused, although Windows reports it as a terminal.
- If there is no answer 0.8 s after transcription, a cached "One moment." is played.

Phase 3. Where the spec disagrees with itself, the stricter reading was taken:
- All typing is Tier 2. Submitting and multi-line text are not offered, even with approval, because
  Enter can send a message or run a command, and both are Tier 3.
- `open_url` is Tier 1 but ships set to ask, like `open_app`, because an address can carry data out.
  `JARVIS_TOOL_OVERRIDES` can set either to allow.
- Shutdown, restart and delete have no code at all, so asking for them is logged as an unknown tool.
- "Block private windows" covers every window tool and screenshots, not only typing.
- Listing windows is Tier 0 and sends their titles to the model. Private ones are left out.
- `ActionResult.data` is not logged. The clipboard and file lists use it. Text that is typed, copied or
  saved is logged by length only, or reusing clipboard text would log it after all. The user's own
  request is logged in full, apart from recognised secrets.
- File tools use `data/files` until `JARVIS_FILE_ROOTS` names more folders. Any path part that starts
  with a dot is blocked, and so is the project itself.
- `close_app` compares program names, not full paths, because Windows 11 starts Notepad through a stub.
- `pyautogui` is not used, because it cannot type every character and sends press and release
  separately. Its corner stop is copied for typing. `pygetwindow` and `uiautomation` are not used
  either: a few direct Windows calls do the same.
- New dependencies: `pycaw` (volume), `comtypes` (UI Automation; `pycaw` needs it anyway), `mss`
  (screenshots) and `pyperclip` (clipboard). All are MIT or BSD.

## Phase 2 measurements
Real microphone and speaker timing, key polling and models, with a recorded question fed into the
microphone stream and the offline demo model. 7 turns, from key release:
- First sound: median 293 ms (275 to 304). Speech recognition takes 60 to 77 ms of that.
- With a simulated 2.5 s model delay (5 turns): "One moment." after 1045 ms, the answer after 2796 ms.
  So an answer within 1.5 s needs the model and its tool calls to finish in about 1.2 s.
- Speech stops after a key press: median 105 ms, at most 117 ms, by the driver's reported delay.
- `jarvis listen` writes every turn to `data/latency.jsonl` and prints the medians on exit.

## Next
Phase 4: Overlay HUD and approval cards.

## Phase 3 live checks
Done on this PC: window list, focus, minimize and close, and typing into a test window with accents
and an emoji; refusal of password, read-only and non-text fields there; the same fields and private windows
recognised in Edge, and private windows in Opera; Notepad's text field is recognised; volume reading; screenshot; the sleep
privilege; time, volume, screenshot, window list and stop in `jarvis chat --mock`.
Also setting the volume, mute, the media keys (caught before a player saw them) and the clipboard tools
(on a separate clipboard). In `jarvis chat --mock` in Windows Terminal, with simulated key presses: `y`
approves and the text then arrives in a test window, a `y` typed before the question does not count,
`n` denies, Esc stops typing at once, Notepad opens and closes, and example.com opens.

The demo for the user, in `jarvis chat --mock` in Windows Terminal, answering `y` when asked:
`what time is it`, `open notepad`, `type hello`, `volume`, `screenshot`, `lock`, `open example.com`,
`stop`.

## Not yet checked
- Phase 3 by hand: the demo above, above all `lock` and typing into Notepad itself. Notepad reopens
  its last file, so open a new tab before `type hello`. Also `sleep`, and a player's reaction to `play`.
- Typing into a program that runs as administrator. Windows may drop the text without saying so.
- Private windows of Chrome, Firefox and Brave, and of any browser in another language than English.
- Phase 2 with the user's own voice: `jarvis mic-test`, then hold Right Ctrl in `jarvis listen` and
  say "what time is it"; interrupt an answer; say "yes" at an approval prompt (it must not approve).
- Delay to the real answer with the Anthropic API. Only the demo model has been timed.
- `faster-whisper` with a real model. Its adapter is tested with a fake only.
- Live chat against the Anthropic API, which needs a key in `.env`. A Claude Pro plan has no API access.
- Approval by hand in Windows Terminal: a pasted "open notepad" + "y" must not be approved. With
  simulated console input the paste was denied and a separate "y" was approved.
- Ctrl+C with a physical key press during a live request.

## Blockers
None.
