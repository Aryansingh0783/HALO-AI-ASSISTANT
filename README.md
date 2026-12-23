# Jarvis

A Windows voice assistant that controls the PC only through typed, policy-gated tools.
Early development: see [PROGRESS.md](PROGRESS.md).

```powershell
uv sync
uv run jarvis --version
uv run jarvis devices
uv run jarvis chat --mock   # offline demo
uv run jarvis chat          # needs ANTHROPIC_API_KEY in .env, see .env.example
```
