# Jarvis

A Windows voice assistant that controls the PC only through typed, policy-gated tools.
Early development: see [PROGRESS.md](PROGRESS.md).

```powershell
uv sync
uv run jarvis --version
uv run jarvis devices
uv run jarvis chat --mock   # offline demo
uv run jarvis chat          # needs ANTHROPIC_API_KEY in .env, see .env.example
uv run jarvis setup-voice   # asks, then downloads 726 MB of speech models into data/models
uv run jarvis mic-test
uv run jarvis listen --mock # hold Right Ctrl and speak; without --mock it needs the key too
```

Speech runs locally: [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) by
NVIDIA (CC BY 4.0, [ONNX conversion](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx)),
[Silero VAD](https://github.com/snakers4/silero-vad) (MIT) and
[Piper](https://github.com/OHF-Voice/piper1-gpl) (GPL-3.0-or-later) with its public domain voice
`en_US-john`.
