# Progress

- [x] Phase 0: Foundations
- [x] Phase 1: Text brain, registry, safety skeleton
- [ ] Phase 2: Voice I/O with push-to-talk
- [ ] Phase 3: Core PC actions and policy matrix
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

## Next
Phase 2: Voice I/O with push-to-talk.

## Not yet checked
- Live chat against the Anthropic API, which needs a key in `.env`. A Claude Pro plan has no API access.
- Approval by hand in Windows Terminal: a pasted "open notepad" + "y" must not be approved. With
  simulated console input the paste was denied and a separate "y" was approved.
- Ctrl+C with a physical key press during a live request.

## Blockers
None.
