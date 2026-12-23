# Progress

- [x] Phase 0: Foundations
- [ ] Phase 1: Text brain, registry, safety skeleton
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

## Next
Phase 1. It can be built and tested with `MockLLM`. Live chat needs an Anthropic API key in `.env`
or an Ollama provider; a Claude Pro plan does not include API access.

## Blockers
None.
