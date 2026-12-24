# Progress

- [x] Phase 0: Foundations
- [x] Phase 1: Text brain, registry, safety skeleton
- [x] Phase 2: Voice I/O with push-to-talk
- [x] Phase 3: Core PC actions and policy matrix (demo by hand still to do, see below)
- [x] Phase 4: Overlay HUD and approval cards

The user then asked for a complete overhaul. Its stages replace phases 5 to 8; see `docs/OVERHAUL.md`.
- [x] Stage 1: Local AI, instant commands, restart and shutdown
- [x] Stage 2: Hover interface (check on the real screen still to do, see below)
- [x] Stage 3: Hands-free (check with a real voice still to do, see below)
- [x] Stage 4: Memory and daily tools (check with sound still to do, see below)
- [x] Stage 5: Hand gestures (check with a real hand still to do, see below)
- [x] Stage 6: Installer (check on another PC still to do, see `docs/TEST_REPORT.md`)

## Decisions
These may make the safety invariants in `docs/BUILD_PROMPT.md` stricter, never looser. Only the user can
loosen one, as with restart, shutdown and opening apps.

- `sounddevice` was added in Phase 0 because its acceptance criteria require listing audio devices.
- `open_app` is Tier 1, which is allowed without approval, but the Phase 1 acceptance criteria send
  "open notepad" through approval. Resolution: policy supports a per-tool override that can only
  make a tool stricter (allow -> ask -> block), and Phase 1 shipped with `open_app` set to ask.
- Replaced on 2026-12-23 by the user: opening an app never asks, not even after the model has read text
  from outside, and every installed app is allowed. The app must be in the Start menu list or the
  settings, and never gets arguments, so such text could at most open one of the user's own apps.
  Read only and a stricter override still win. Closing an app asks every time, and websites still ask.
- Decided on 2026-12-23 by the user, who wants Halo to do anything they ask without safety prompts: a
  third mode, Full control, next to Safety (still the default) and Read only. It replaces invariant 5 of
  `CLAUDE.md` for that mode only. On 2026-12-24 the user also removed the questions
  before final actions and the windows that were off limits. `docs/THREAT_MODEL.md` says what remains.
- A click has to be quick in every program: the window is read once, its text and its controls at the same
  time. Right before the click only the target is looked at again, by its pixels or its element, and only
  if that does not settle it, the whole window is read again. Afterwards two pictures are compared.
- Windows straightens a picture that seems tilted and gives places in the straightened one. They are
  turned back, or clicks land up to 100 pixels off.
- In Full control a model on this PC gets the app and title of the open windows with each request, without
  the private ones, because it otherwise asks which window is meant. A cloud model has to ask for them.
- Small models close programs that nobody mentioned. In Full control the AI can only close, lock, sleep,
  restart or shut down if the user's words say so. The user still gets everything they ask for.
- `play_video` finds the first YouTube result itself, opens it and presses play, because browsers often do
  not let a video start alone. `play_on_spotify` opens the search or the liked songs in the Spotify web
  player and presses play there, also if the Spotify app is installed. A browser describes no page that
  is covered from the start, so a new window that cannot be read is brought to the front once. Both know
  the page by its address and the button by marks that do not depend on the language. They work in every
  mode, because the user asked to go past these limits, and nothing that they read goes to the model
  except the title of what plays.
- The AI clicks by name in one step with `click`, because each step of the model takes about half a second.
- Halo starts games but does not play them. Automated input can get an account banned.
- Some programs, such as Steam and Opera, often describe none of their buttons. Halo then also reads the
  text in the picture of the window with the recognition that is part of Windows (`ocr.py`), on this PC
  and in memory, and clicks on it. It needs no download. Icons without text cannot be clicked this way.
- An opened app is brought to the front once its window is there, because Windows can open it behind others.
- An AI that says it cannot do something without trying a tool is told once to try. The limits per request
  went from 5 to 8 steps and calls, because finding and clicking something takes three or four.
- Windows does not let a normal program control one that runs as administrator, such as Task Manager.
  Halo says so. It is not run as administrator itself.
- The time is given to the AI only with requests that may be about time, because it kept repeating it.
- Several clear requests in one sentence, clicks on a named control, and words in passing such as "okay"
  are handled without the AI. An AI that only announces an action is told once to carry it out.
- Uninstallers, installers, documents and web links in the Start menu are left out of the app list.
- The VoiceStudio voice uses its local speech API, only on a loopback address. While VoiceStudio is
  closed or loads its model, Kokoro speaks, which is also the default.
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
- `open_url` is Tier 1 but ships set to ask, because an address can carry data out.
  `HALO_TOOL_OVERRIDES` can set it to allow.
- Delete and shell have no code at all, so asking for them is logged as an unknown tool.
- "Block private windows" covers every window tool and screenshots, not only typing.
- Listing windows is Tier 0 and sends their titles to the model. Private ones are left out.
- `ActionResult.data` is not logged. The clipboard and file lists use it. Text that is typed, copied or
  saved is logged by length only, or reusing clipboard text would log it after all. The user's own
  request is logged in full, apart from recognised secrets.
- File tools use `data/files` until `HALO_FILE_ROOTS` names more folders. Any path part that starts
  with a dot is blocked, and so is the project itself.
- `close_app` compares program names, not full paths, because Windows 11 starts Notepad through a stub.
- `pyautogui` is not used, because it cannot type every character and sends press and release
  separately. Its corner stop is copied for typing. `pygetwindow` and `uiautomation` are not used
  either: a few direct Windows calls do the same.
- New dependencies: `pycaw` (volume), `comtypes` (UI Automation; `pycaw` needs it anyway), `mss`
  (screenshots) and `pyperclip` (clipboard). All are MIT or BSD.

Phase 4:
- One Esc is already the emergency stop, so double-Esc works too.
- Mouse movement over 6 px pauses typing until the mouse is still for 0.5 s, and ends it after 10 s.
  No other action lasts long enough to pause.
- Approve works 1 s after the card shows, and Enter never approves. The card does not take the focus
  from other programs, so its keys work only after a click on it. Esc works everywhere.
- `awaiting_approval` can also lead back to `thinking`, and every state to `idle` or `error`.
- The overlay has a text box, so Halo works without a microphone. It starts without the microphone
  or voice if either is missing, and says why.
- Settings are saved in `data/settings.json`. The environment and `.env` win, and lock the field.
- The API key is stored through keyring's Windows backend, named directly, because keyring could
  otherwise be configured to use a plain text file.
- Halo's windows are left out of every window tool, also in a second Halo process, through a mark
  on the window. File choosers and the start error message carry no mark.
- `data/settings.json` may not hold `tool_overrides` or the API key. If the file is damaged, Halo
  says so and does not start, because defaults could switch the microphone back on.
- After an error that ends the session, the next typed request starts a new one.
- Devices are looked for again whenever a session opens, but not while a stream is open. So a device
  plugged in later appears in the settings window only after the next start or saved change.
- The talk key is shown in the settings window but changed only through `HALO_PTT_KEY`.
- New dependencies: `pyside6-essentials` (LGPL; the smaller package without the web engine) and
  `keyring` (MIT).

Overhaul stage 1:
- The user decided on 2026-12-23: approval prompts stay for everything that asks today, and restart and
  shutdown become available with an on-screen confirmation every time. They moved from Tier 3 to Tier 2,
  so no setting can skip the question. Windows is never told to force programs to close.
- Ollama is the default AI and is asked at a fixed local address. Models that Ollama runs remotely are
  refused by name and by the remote fields it reports. Halo never switches to Claude by itself, and
  does not read the saved API key while the local AI is chosen.
- After a tool returned text from outside (window titles, file names, the clipboard), actions above
  Tier 0 that the model picks ask first, until a new conversation. Instant commands are exempt, because
  they come only from the user's own words.
- An action refused by the user is not asked about again within the same request, however the model
  words it. The registry compares the arguments that the approval showed.
- Instant commands match whole sentences only; anything else goes to the model. They use the same
  registry, policy, approval and audit. Their tool calls are kept in the conversation: with only the
  answers in it, `qwen3:8b` began to claim actions without calling the tool (5 of 13 requests).
- The newest request carries the current time for the local model, which otherwise repeats an old one.
- "Bare" words such as "restart" or "shut down" go to the model, since they may mean an app.
- New direct dependency: `httpx2` (BSD), already installed by the Anthropic SDK.

Overhaul stage 2:
- On 2026-12-24 the user asked for a better look and no plain "J". Hover's layout and behaviour stay. The
  look on top is Halo's own, in `web/public/halo.css`: its mark (also drawn in `ui/theme.py` for
  Windows), neutral colours and one accent.
- The user chose the look and behaviour of Hover 0.9.10. Its own page runs in Qt WebEngine, and only the
  engine behind it is Halo's. `web/` holds the source, `ui/web/page/` the built page, so Node is
  needed only to change it: `npm ci`, `npm run build` and `npm test` in `web`.
- A page can only call `control(op, data)`. `desk.py` allows a fixed list of operations per window, and
  the window is known from the Python object, not from what the page says. No local port is opened. The
  pages have no network, file or microphone access.
- Only the approval card's window can approve, with the card's one-time number, 1 s after it shows. If its
  page fails, the request is denied and the plain Qt card is used from then on.
- What the buttons on the pages do (research, images, code, export, notes) runs as tools through the
  same policy, audit log and read-only mode. If the model picks research or an image, it asks each time.
- "Read only" blocks everything above tier 0. "Device only" refuses every model that is not on this PC.
- `read_screen` and its tools are off until the user turns on "Share text". Clicking and filling in ask
  every time, name the control, and check it again before acting. No picture of the screen is used for that.
- The card shows the arguments first and grows with them. If they still do not fit, Approve works only
  after scrolling to the end.
- Text is never entered into File Explorer, Run, Start, Task Manager or a classic Windows dialog, because
  their address bars and search boxes start programs. That rules out naming a file in some "Save as"
  windows. Run, Start and Task Manager cannot be clicked either.
- What was said to the AI on this PC is not given to an online one after a switch, though the page still
  shows it. Passwords and keys that are recognised are removed before a chat is saved.
- Saved chats are shown again and given to the model as text. Then tier 1 actions ask, as after other
  outside text, since what the tools returned is not known any more.
- The new model providers use the Chat Completions API over plain HTTP, without a new SDK. A key for a
  server the user typed in is kept with that address and is not sent to another one.
- Python's garbage collector runs only on the window thread in `halo ui`. On the worker thread it
  destroyed Qt objects there, and both threads then waited for each other for good.
- If the web engine is missing, `halo ui` opens the plain windows of Phase 4.
- New dependency: `pyside6-webengine` (LGPL, about 340 MB on disk).

Overhaul stage 3:
- "Hey Halo" is found in the text that Parakeet recognises, not by a wake model. That needs no download
  and no licence, and checking 15 s of other speech takes about 0.2 s. Close misspellings also count.
  The name alone does not, because people also talk about Halo.
- It is off until the user turns it on in Connections, because Halo then recognises everything that is
  said near the PC. Speech without the phrase is not shown, logged or sent anywhere.
- After an answer, more can be said for 6 s without the phrase, at most 5 times in a row, and not while
  another program plays sound, because the microphone would hear a song or film as a request.
- "Go to sleep", "stop listening" and "that's all" end that, and also a call. The phrase works again at once.
- A microphone that stops sending turns only the phrase off, not the session. The app looks for it again when
  one is plugged in, or after 30 s, then after longer and longer pauses.
- Talk without a pause is cut after 15 s. If the phrase is in it, Halo listens up to 15 s more, and otherwise
  hears the last 1.5 s again, so that neither the phrase nor the request is split.
- The microphone test pauses the phrase, because the test sentence would be carried out.
- Halo does not listen while it speaks, so "Hey Halo" cannot interrupt an answer. Esc and the talk
  key can.

Overhaul stage 4:
- Times are parsed in Python, for the instant commands and for the AI, which passes on the user's own words.
  So the current time is not added to each message, which would invite the AI to mention it.
- "At 7" is the next 7 o'clock for a reminder and 7 in the morning for an alarm or a briefing. Repeats and
  hours before 7 are read as daytime, whenever they are said.
- Reminders only go off while Halo runs. One that was missed is told at the next start. Repeats that were
  missed are told once.
- An alarm rings up to 8 times and a timer twice, until Stop, Esc or the talk key. What the user is saying or
  has asked goes first. Stop ends only the one that is being said, and one that a failing speaker cut off is said
  again once in the next session.
- The audit log holds neither the text nor the request for notes, reminders and to-dos, only its length.
  If one request also uses another tool, that tool's entry still holds the request.
- Notes stay unencrypted, like the chats beside them. They can be exported as a text file.
- The weather is off until a city is set, and with "Device only". The saved city needs no question. Another
  city that the AI picks asks, because the name leaves the PC. The briefing cannot be started by the AI.
- "Play" and "pause" look first whether a program makes sound, so "pause" no longer starts music.
- Reminders need the app (`halo ui`). `halo chat` and `halo listen` have no store.

The name:
- On 2026-12-24 the user renamed the assistant from Jarvis to Halo. The package, the command, the settings
  (`HALO_...`), the saved files and the wake phrase changed with it. Keys saved under the old name are not read.
- Speech recognition writes "Hey Halo" as "Hey hello" about half the time, so both wake Halo. Saying "Hey, hello"
  to someone in the room therefore wakes it too. After "hi" or "hello" only "Halo" itself counts.

Overhaul stage 5:
- No `mediapipe` package, which would bring 13 others. Halo runs MediaPipe's two hand models (Apache-2.0, 8 MB,
  OpenCV's ONNX copies) with the ONNX Runtime that it already has, and Qt reads the camera. The user approved
  the download on 2026-12-24.
- The camera is off until the user turns gestures on. Then it runs while Halo runs, and the console says so.
  Pictures stay on the worker thread. The page gets only the 21 points of the hand, and only while it shows them.
- Pictures are converted in `vision/frames.py` and not by Qt. Qt uses the graphics card for it, and its clean-up
  at the end of the thread could freeze the whole program.
- Thumbs up listens to one sentence, a fist stops everything and puts the command bar away, a swipe turns the
  page of the console. While an approval is open only the fist works, and it can only deny.
- A closed hand that hangs or rests on its side is not a fist, nor is the one that ends a thumbs up.
- A fist does not turn off "Hey Halo", because nobody would remember why it no longer answers.
- There is no globe to control, since Hover's interface replaced it.

## Phase 2 measurements
Real microphone and speaker timing, key polling and models, with a recorded question fed into the
microphone stream and the offline demo model. 7 turns, from key release:
- First sound: median 293 ms (275 to 304). Speech recognition takes 60 to 77 ms of that.
- With a simulated 2.5 s model delay (5 turns): "One moment." after 1045 ms, the answer after 2796 ms.
  So an answer within 1.5 s needs the model and its tool calls to finish in about 1.2 s.
- Speech stops after a key press: median 105 ms, at most 117 ms, by the driver's reported delay.
- `halo listen` writes every turn to `data/latency.jsonl` and prints the medians on exit.

## Next
Every stage of `docs/OVERHAUL.md` is built. Open: the checks marked NOT TESTED in `docs/TEST_REPORT.md`.

## Voice decisions
The user found the Piper voice robotic, and chose Lewis from four samples on 2026-12-24.
- Kokoro 82M speaks, on the processor through onnxruntime. The Piper voice is gone, and a saved "john" means Lewis.
- espeak-ng inside `piper-tts` turns text into sounds, so no package was added. Its signs are changed to those that
  Kokoro was trained with. The GPL question of Piper stays.
- Short sentences are spoken together, because one word alone sounds clipped. A part has at most
  180 signs, so that the first one comes soon and a stop is noticed.
- Measured: the first sound comes 0.1 to 0.9 s after the answer, about ten times faster than real time. The files
  take 328 MB.
- "I" gets a light stress, since the voices swallowed it, and prices, times and titles are written out first.
- Checked by letting the speech recognition hear eight typical answers in each of the four voices.

## Screen vision decisions
Asked for by the user on 2026-12-24, who also chose the model. It replaces "No picture of the screen is used" below.
- `look_at_screen` sends one picture and one question to a model that understands pictures, and gets text back. The
  picture is never in the history, so it costs its size only once and is not sent again.
- A chosen model in Ollama that sees looks itself. For others, `qwen3-vl:4b-instruct` looks and is dropped after two
  minutes, because it does not fit into 8 GB of graphics memory next to `qwen3:8b`.
- For clicking, `read_screen` stays the way: names and places from Windows are exact, those of a small model are not.
- Pictures are at most 1600 pixels wide or high, which keeps normal text readable.
- Checked with the real models on a drawn picture: the text of an error, colours, places and "is there a cat" were
  right. An answer took 2 to 3.5 s including the change of models, and 10 s when neither was loaded.

## Stage 6 decisions
- One folder made by PyInstaller, packed by Inno Setup, for the current user only. A single file would unpack
  700 MB at every start.
- The installer writes the data folder into `data-folder.txt` next to the program. Without it, `%LOCALAPPDATA%\Halo`.
- The Setup.exe is not published: it is unsigned, Halo has no licence yet, and Piper is GPL-3.0-or-later, whose
  terms a published program would have to meet. The name also has to be checked first, see `docs/OVERHAUL.md`.
- Stop, Esc and a fist leave downloads alone, because they are for what Halo does. Pause ends one.
- Halo starts Ollama only from its two usual folders, and ends it only if it started it.
- The crash log has the kind and place of an error but not its message, which could hold what the user said.

## Stage 5 checks
A drawn hand was found at five angles and three sizes, on average within 8 % of a palm width of its drawn points.
Finding a hand takes about 3 ms per picture. The real camera was turned on for a few seconds at a time, also
several times in quick succession, and used about 10 % of one processor core. No picture was saved or looked at.

## Stage 4 checks
About 200 phrases for times, sums, conversions and instant commands were tried by hand. The fields of a real
Open-Meteo answer for an example city were compared with the code. The Plans and Memory pages were looked at
in both themes. Nothing was played aloud.

## Stage 3 checks
A spoken scene from the synthetic voice, in real time, with the real speech detection and recognition:
talk before the phrase was ignored, requests with the phrase, after the chime and after an answer
arrived about 0.5 s after the last word, and "that's all" ended the conversation. None of ten phrases that
sound similar woke Halo.

## Stage 2 checks
The real pages, windows, `desk.py`, controller and router ran together without a visible screen and with
a pretend PC: each page opens, a typed question is answered, and an app opens after a click on the
approval card. Session, connections, voice and the card were compared with Hover's own pictures.
All requests to online services were tested with fakes only.

## Stage 1 live checks
Done on the development PC with the real `qwen3:8b` and all tools, on a simulated PC, so no action was
carried out: 14 varied requests, run twice, chose the right tool or answer each time, 0.5 s on average
once loaded. Also stopping a long answer, the message while Ollama is not running, instant commands
without it, and freeing the graphics memory on exit.

## Phase 4 live checks
Done on this PC in `halo ui --mock`, with simulated clicks and keys in Halo's own windows and a test
window:
- Overlay, typed question, activity log and audit log.
- Approval card: a click 0.3 s after it appeared did not count and a later one approved; Cancel, Enter
  and Esc denied; it closed by itself after 45.0 s and was logged as `timed_out`.
- After approval the text arrived in the test window. Esc stopped typing at 78 of 120 characters.
  Moving the mouse paused typing, which then finished.
- Tray menu: hide, show, stop, settings and quit. Stop silenced speech about 20 ms after the click.
- Settings: all four tabs, saving a setting, and saving, using and removing a test key. The microphone
  test opened the microphone, showed its level and ended with the window.

## Phase 3 live checks
Done on this PC: window list, focus, minimize and close, and typing into a test window with accents
and an emoji; refusal of password, read-only and non-text fields there; the same fields and private windows
recognised in Edge, and private windows in Opera; Notepad's text field is recognised; volume reading; screenshot; the sleep
privilege; time, volume, screenshot, window list and stop in `halo chat --mock`.
Also setting the volume, mute, the media keys (caught before a player saw them) and the clipboard tools
(on a separate clipboard). In `halo chat --mock` in Windows Terminal, with simulated key presses: `y`
approves and the text then arrives in a test window, a `y` typed before the question does not count,
`n` denies, Esc stops typing at once, Notepad opens and closes, and example.com opens.

The demo for the user, in `halo chat --mock` in Windows Terminal, answering `y` when asked:
`what time is it`, `open notepad`, `type hello`, `volume`, `screenshot`, `lock`, `open example.com`,
`stop`.

## Not yet checked
- Stage 5 with a real hand: each gesture, how often everyday movements set one off, poor light, and a camera
  that another app is using.
- Stage 4 with sound: an alarm, stopping it, and a reminder during a call or while music plays. Whether
  "pause" sees every player, for example one that is muted.
- Stage 3 with a real voice and microphone: from across the room, with music on, with an accent, and how
  often a television wakes Halo.
- Stage 2 on the real screen: transparency, dragging, resizing, display scaling, the global shortcut and
  the look with the graphics card in use; the microphone, a call and the local AI in the new windows.
- Stage 2 with real services: OpenAI, OpenRouter, LM Studio, Firecrawl and Google. The field and model
  names for the last two come from Hover's source.
- Reading and clicking controls in real programs, such as Steam. Only the taskbar was read.
- Stage 1: really restarting or shutting down, with and without unsaved work open; the local AI together
  with voice; PCs without a strong graphics card.
- Phase 4 with a real person: the microphone test in the settings window and the talk key with your own
  voice, and reading the card at other display scales or with a screen reader.
- Phase 4 with a real API key and model.
- Unplugging and reconnecting a headset or microphone while `halo ui` runs.
- The final card layout and the file choosers by hand. After the reviews they were checked only by tests
  and one drawn card.
- Phase 3 by hand: the demo above, above all `lock` and typing into Notepad itself. Notepad reopens
  its last file, so open a new tab before `type hello`. Also `sleep`, and a player's reaction to `play`.
- Typing into a program that runs as administrator. Windows may drop the text without saying so.
- Private windows of Chrome, Firefox and Brave, and of any browser in another language than English.
- Phase 2 with the user's own voice: `halo mic-test`, then hold Right Ctrl in `halo listen` and
  say "what time is it"; interrupt an answer; say "yes" at an approval prompt (it must not approve).
- Delay to the real answer with the Anthropic API. Only the demo model has been timed.
- `faster-whisper` with a real model. Its adapter is tested with a fake only.
- Live chat against the Anthropic API, which needs a key in `.env`. A Claude Pro plan has no API access.
- Approval by hand in Windows Terminal: a pasted "open notepad" + "y" must not be approved. With
  simulated console input the paste was denied and a separate "y" was approved.
- Ctrl+C with a physical key press during a live request.

## Blockers
None.
