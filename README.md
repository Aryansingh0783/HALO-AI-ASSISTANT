<div align="center">

# Halo

A voice assistant for Windows that runs on your own PC.<br>
Say "Hey Halo", and it opens apps, clicks, plays music, reminds you and answers questions.

<img src="docs/images/session.png" alt="The Halo window with the microphone button, the text box and the last requests" width="860">

</div>

Speech recognition, the voice and the AI all run on your PC, free and without an account. You can choose an
online model instead. The pictures here show example data.

## What it does

| | Say or type |
|---|---|
| **Open and close apps** | "Open Notepad", "close Spotify", "play Counter-Strike 2" |
| **See the screen** | "What's on my screen?", "what does this error mean?", "who is winning in this game?" |
| **Click and type in any window** | "Go to my library in Steam", "click Save", "type hello" |
| **Windows** | "Maximize the window", "put Notepad on the left", "take a screenshot" |
| **Music and videos** | "Play lo-fi beats on YouTube", "play my liked songs on Spotify", "volume 30" |
| **Reminders, alarms, timers** | "Remind me to call Anna at 5", "wake me up at 7", "set a timer for 10 minutes" |
| **To-dos and notes** | "Add milk to my to-do list", "remember that the car is on level three" |
| **Daily briefing** | "Give me my briefing every weekday at 8" |
| **Weather and sums** | "Will it rain tomorrow?", "what's 15% of 80" |
| **Files** | "Find my travel notes", "create a file called ideas" (only in folders that you allow) |
| **The PC** | "Lock the PC", "restart the PC", "what's my battery" |

Common commands work at once, without the AI. Halo starts games, but does not play them.

### Hands-free

Turn on "Listen for Hey Halo" in Connections, Voice. After an answer you can add something for a few seconds
without saying the name again. "That's all" ends the conversation. Without it, hold Right Ctrl and speak, or
press Ctrl+Alt+Space and type in the command bar.

<img src="docs/images/bar.png" alt="The command bar with a question about the weather and its answer" width="420">

### It can see your screen

Ask about what is in front of you: an error, a photo, a chart, a video or a game. Halo takes one picture when a
question needs it, looks at it and forgets it. A second free model on your PC does the looking (3.3 GB, "Screen vision"
in Set-up). An online model that you chose looks itself. Turn on "Read the active window" in Connections, Desktop
access first; Full control includes it.

<img src="docs/images/vision.png" alt="The command bar with a question about a failed backup and the answer from the screen" width="420">

### Hand gestures

With a camera, Halo follows your hand: thumbs up and it listens, a fist stops everything, a swipe turns the page
of its window. The camera is off until you turn this on. Pictures never leave the PC and are not kept.

<img src="docs/images/gestures.png" alt="The Gestures page with the outline of an open hand" width="760">

### Plans and memory

Reminders, alarms, briefings, to-dos and notes are kept on your PC, and you can change all of them by hand.
They go off while Halo runs; what was missed is told at the next start.

<img src="docs/images/plans.png" alt="The Plans page with three reminders and a to-do list" width="760">

### You decide what it may do

<img src="docs/images/approval.png" alt="A card that asks before Notepad is closed, with Cancel and Approve once" width="380" align="right">

- **Safety** (default) asks with a card before sensitive actions, such as closing an app or typing.
- **Full control** does what you ask in any window without asking, also buying, sending or shutting down.
- **Read only** answers questions and changes nothing.

Esc or the Stop button stops speech and actions at once. Every action goes into a log on your PC.
The [threat model](docs/THREAT_MODEL.md) has the rules in detail.

<br clear="right">

## Install

You need Windows 10 or 11 (64-bit) and about 1.8 GB for Halo with speech. The AI on your PC needs another 2.5 to
5 GB, and a graphics card with 8 GB of memory is recommended for it.

There is no finished download yet. [Build the Setup.exe](#build-the-installer) or run Halo from the code:

1. Install [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com/download/windows).
2. Get the code and start it:

   ```powershell
   git clone https://github.com/Aryansingh0783/HALO-AI-ASSISTANT.git
   cd HALO-AI-ASSISTANT
   uv sync
   uv run halo ui
   ```

3. The Set-up page opens. Press **Download** next to Speech (990 MB) and Local AI (2.5 or 5.2 GB, chosen for your
   PC). A download that stops goes on where it ended, and every file is checked.

<img src="docs/images/setup.png" alt="The Set-up page with the progress of a download and the hardware of the PC" width="760">

The [user guide](docs/USER_GUIDE.md) explains the settings, updates, repair and removal.

## Where your data goes

| | |
|---|---|
| Speech, camera, notes, reminders, chats | Stay on this PC |
| Requests | Stay on this PC with the local AI. An online model that you choose gets them |
| Pictures of the screen | Looked at on this PC and not kept. An online model that you choose gets them; Safety asks each time |
| Weather | The name of your city goes to [Open-Meteo](https://open-meteo.com), once you set one |
| Research, Studio | Go to Firecrawl and Google, once you add a key |
| Keys | In Windows Credential Manager |

## For developers

```powershell
uv run halo ui --mock     # the app without an AI
uv run halo chat --mock   # the same in a terminal
uv run halo check         # tries speech, hand tracking and saved keys silently
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify.ps1   # ruff, mypy, pytest
```

`.env.example` lists the settings that are not in the window. To change the pages, run `npm ci` and `npm run build` in `web`. See
[the architecture](docs/ARCHITECTURE.md), [the progress](PROGRESS.md) and [the test report](docs/TEST_REPORT.md).

### Build the installer

Needs [Inno Setup 6](https://jrsoftware.org/isinfo.php).

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File installer/build.ps1
```

This writes `dist/Halo-Setup-<version>.exe`, which installs for the current user, without an administrator. It is
not signed, so Windows warns before it runs.

## Credits

- The interface is that of [Hover](THIRD_PARTY_NOTICES.md) 0.9.10 by Prompt Advisers (MIT), adapted.
- Speech recognition: [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) by NVIDIA (CC BY
  4.0, [ONNX conversion](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx)) and
  [Silero VAD](https://github.com/snakers4/silero-vad) (MIT).
- Voice: [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) (Apache 2.0,
  [ONNX conversion](https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX)) with four British voices. The
  pronunciation comes from espeak-ng in [Piper](https://github.com/OHF-Voice/piper1-gpl) (GPL-3.0-or-later). If the
  VoiceStudio app runs on this PC, Halo can also use its voices.
- Local AI: [Ollama](https://ollama.com) with Qwen3 and Qwen3-VL.
