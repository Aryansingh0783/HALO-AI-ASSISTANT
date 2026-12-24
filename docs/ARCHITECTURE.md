# Architecture

```
mic -> push-to-talk / wake word -> VAD -> STT -> text cleanup
    -> fast-path parser OR LLM tool loop
    -> tool registry -> safety policy -> approval -> handler -> audit log
    -> TTS + overlay
```

This is the target design. `PROGRESS.md` records which phases are built.

| Package | Responsibility | May depend on |
|---|---|---|
| `audio` | Capture, VAD, STT, TTS, wake word, voice loop | config, `brain` and `safety` interfaces |
| `brain` | LLM providers, router, fast path, memory; `eyes.py` asks a model about a picture | `actions` registry |
| `actions` | Tool specs, registry, OS adapters | `safety`, config |
| `safety` | Risk policy, approval, audit, file sandbox | config |
| `controller` | State machine, and the worker thread that runs one session at a time | `audio` and `safety` interfaces |
| `services` | Model lists, research, images, code proposals; `pc.py` hardware, Ollama and autostart; `check.py` the self-test | `brain` providers, config |
| `store.py` | Chats, activity and notes in `data/halo.db` | - |
| `ui` | Plain windows, approval card, tray, settings | controller, `audio`, `safety`, config, `actions/win32.py` |
| `ui/web` | The web windows, and `desk.py`, which answers them | `ui`, `services`, `store.py`, `actions` |

- The LLM and the fast path both produce a tool name and arguments. Neither can call a handler.
- The registry is the only caller of handlers, so policy and audit cannot be skipped.
- One call runs in this order: look up, decide policy, validate arguments, ask for approval if
  required, write an `intent` audit record, run the handler, write the outcome.
- Approval shows the validated arguments as JSON, and the handler gets objects rebuilt from that JSON.
- `actions/catalog.py` lists every tool. Adding one there also needs a row in the policy matrix test.
- A result has a `message`, which is spoken and logged, and `data`, which goes only to the model.
  Text read from the clipboard and lists of files or windows are `data`.
- Text to type, copy or save is shown for approval, but only its length is logged.
- A window argument is resolved to its id, app and title before approval, so approval shows the exact
  window. The handler checks all three again and does nothing if one has changed.
- Paths are resolved to their real location before approval and again in the handler.
- If a record cannot be written, nothing runs and chat stops. If only the outcome record fails, the
  true result is still reported so the model does not repeat the action.
- History only grows. Editing old turns makes the API reject it, so a long chat starts over instead.
- A turn is limited to 5 model steps and 5 tool calls.
- Hardware, LLM and OS access sit behind interfaces with fakes, so tests run headless.
- Audio runs on its own thread and never waits on STT, the LLM or TTS.
- The voice loop, like chat, runs turns and tools on the main thread. In `halo ui` that is the
  controller's worker thread, because Qt needs the main one. The windows hear from it only through
  queued signals.
- A key thread only marks a turn as cancelled; playback, the model wait, tools and the approval
  prompt all watch that mark.
- The displayed state follows the audit log: an `intent` record means acting, its outcome ends it.
- The approval card gets a `PendingApproval`. The first answer counts, none counts after 45 s or after
  a stop, and the worker enforces both, so a frozen window ends in a denial.
- Saving audio settings ends the session, which cancels what is running, and opens a new one. Other
  settings only replace the assistant before the next request (`Relay` in `ui/app.py`).
- `desk.py` answers the pages. Work that takes long runs in its own small thread pool and reports back
  through queued signals.
- A turn starts at the key press minus 300 ms. Audio captured while Halo was audible is dropped.
- Speech model files are pinned by revision and SHA-256 in `audio/models.py`.
