# Jarvis

A Windows voice assistant that controls the PC only through typed, policy-gated tools.
Early development: see [PROGRESS.md](PROGRESS.md).

```powershell
uv sync
uv run jarvis --version
uv run jarvis devices
uv run jarvis ui --mock     # the app: console, command bar, tray icon and approval cards
uv run jarvis chat --mock   # offline demo; type help for its commands
uv run jarvis ui            # uses the AI on this PC, see below
uv run jarvis chat          # the same in a terminal
uv run jarvis setup-voice   # asks, then downloads 726 MB of speech models into data/models
uv run jarvis mic-test
uv run jarvis listen --mock # hold Right Ctrl and speak
```

The AI runs on this PC with [Ollama](https://ollama.com), free and without an account. Install and start
it, then get the model (about 5 GB; a graphics card with 8 GB or more of memory is recommended):

```powershell
ollama pull qwen3:8b
```

The Connections page can switch to another local server, Claude, OpenAI or a compatible service instead.
The online ones need an API key and receive your requests. Common commands such as "what time is it", "volume up", "open notepad" and
"restart the PC" work at once, without the AI. So do "play Counter-Strike 2", "open Steam and start
Counter-Strike 2", "go to my library in Steam", "search for lo-fi beats on YouTube", "play lo-fi beats on YouTube", "play my liked songs on Spotify",
"maximize the window" and "speak slower".

Turn on "Listen for Hey Jarvis" in Connections, Voice, to talk without a click or key: "Hey Jarvis, open Notepad".
You can add something for a few seconds after an answer. "That's all" ends the conversation. Other speech is
checked on this PC and forgotten at once.

Jarvis can also remind you: "remind me to call Anna at 5", "set a timer for 10 minutes", "wake me up at 7",
"add milk to my to-do list", "remember that the car is on level three", "what's 15% of 80" and "give me my
briefing every weekday at 8". The Plans and Memory pages show and change all of it. Reminders go off only while
Jarvis runs; one that was missed is told at the next start. Stop, Esc or the talk key ends an alarm. For the
weather, set your city in Connections, Integrations. Its name is then sent to
[Open-Meteo](https://open-meteo.com).

With a camera, Jarvis can also follow your hand: thumbs up and it listens to one sentence, a fist stops
everything, and a swipe with an open hand turns the page of its window. Turn it on in Connections, Gestures,
which downloads 8 MB once. The camera is off until then. Pictures never leave this PC and are not kept.

Jarvis finds the apps installed on this PC and opens them without asking. It can also close them, set the volume, press media keys, lock, restart or shut down
the PC or put it to sleep, save screenshots, manage windows, type a line of text, use the clipboard, open web addresses,
and find, open, create and rename files in `data/files` and the folders you list in
`JARVIS_FILE_ROOTS`. Anything sensitive needs your approval each time: a click on a card in
`jarvis ui`, or a typed yes in a terminal. Esc or the Stop button stops speech and actions at once.

Without a microphone or speech models, `jarvis ui` still works by typing. Its settings are kept in
`data/settings.json` and the API key in Windows Credential Manager. See `.env.example` for all
settings and [the threat model](docs/THREAT_MODEL.md) for the rules.

The interface is that of [Hover](THIRD_PARTY_NOTICES.md) 0.9.10 by Prompt Advisers (MIT), adapted.
"Safety" asks before sensitive actions, "Full control" does what you ask in any window without
approval, also buying, sending or shutting down, and "Read only" blocks every change. With "Share text" on, Jarvis
can read, click and fill in the controls of the window in front, one approved step at a time. Research
needs a Firecrawl key and Studio a Google key. To change the pages, run `npm ci` and `npm run build` in
`web`.

Speech runs locally: [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) by
NVIDIA (CC BY 4.0, [ONNX conversion](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx)),
[Silero VAD](https://github.com/snakers4/silero-vad) (MIT) and
[Piper](https://github.com/OHF-Voice/piper1-gpl) (GPL-3.0-or-later) with its public domain voice
`en_US-john`. If the VoiceStudio app runs on this PC, choose one of its voices under Settings > Voice for
a more natural sound.
