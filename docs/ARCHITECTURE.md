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
| `audio` | Capture, VAD, STT, TTS, wake word, voice loop | config |
| `brain` | LLM providers, router, fast path, memory | `actions` registry |
| `actions` | Tool specs, registry, OS adapters | `safety` |
| `safety` | Risk policy, approval, audit | config |
| `ui` | Overlay, approval card, tray, settings | controller |

- The LLM and the fast path both produce a tool name and arguments. Neither can call a handler.
- The registry is the only caller of handlers, so policy and audit cannot be skipped.
- Hardware, LLM and OS access sit behind interfaces with fakes, so tests run headless.
- Audio runs on its own thread and never waits on STT, the LLM or TTS.
