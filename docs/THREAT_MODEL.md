# Threat model

These are design requirements. `PROGRESS.md` records which phases are built.

## Assets
Files, credentials, messages, money, and control of the user's desktop session.

## Threats and required controls

| Threat | Control |
|---|---|
| Prompt injection from screen, web, files or tool output | Treated as data; every action still passes policy and approval. Once the AI has received such text, every action it picks above tier 0 asks, until a new conversation |
| Requests or tool results leaving the PC | The default AI runs here: a fixed loopback address, no proxy, no redirects, and models that Ollama would run remotely are refused. It never falls back to Claude |
| Losing work through restart or shutdown | Approval on screen every time, with a warning; programs are never forced to close |
| Being asked again until the user gives in | An action that was refused is not asked about again in the same request |
| Speech from TV, music or other people | "Hey Halo" is off by default. Anyone near the PC can say it, and in Full control nothing asks. Voice never approves Tier 2 or 3; pressing the talk key at an approval prompt denies it |
| Always-open microphone while `halo listen` or `halo ui` runs | Only the last 5 s are held, in memory; speech is recognised locally and only after a key press, during a call, or all the time if the user turned on "Hey Halo", and then speech without that phrase is forgotten at once; the transcript goes to the chosen AI, by default on this PC; the settings window can keep it closed |
| The camera sees the room | Off by default; Windows and the console show when it is on. Pictures are looked at in memory and dropped at once; only the points of one hand go on, and only to the page that shows them |
| Someone else's hand, or one by accident | A gesture can only start listening, stop, or turn a page. It never approves anything, and what is then said passes the same checks as other speech |
| Global key monitoring | Polls only the talk key and Esc; no keyboard hook |
| Tampered speech or hand models | Pinned revision and SHA-256, checked on download |
| Model picks a harmful or malformed action | Typed schemas, only installed or listed apps, step limit, no shell tool |
| Text from outside opens an app, which never asks | Only an app from the Start menu or the settings, by name, without arguments; uninstallers, installers, documents and web links are left out |
| Private notes and reminders in the audit log | Their tools log neither the text nor the request, only its length. Another tool used in the same request still logs it |
| The weather service learns the place | Off until the user sets a city, and with "Device only". Only the name of the city, or its position, is sent. Another city that the AI picks asks first |
| Text from outside that comes back as a reminder | What the AI reads from plans and notes counts as outside text; a reminder is only spoken and shown, never carried out |
| Path traversal or access to sensitive folders | Real paths, with links resolved, inside configured roots; hidden and system items, `AppData`, browser profiles, credential stores and Halo's own code and logs blocked |
| Opening or creating a file that runs code | Only documents, pictures, sound and video open; only `.txt`, `.md` and `.csv` are created; renaming keeps the type |
| Data carried out in a web address | `open_url` ships set to ask, and the approval shows the exact address |
| Data carried out in a video or music search | `play_video` and `play_on_spotify` ship set to ask and show the words. They go only to youtube.com, without cookies or redirects, or to open.spotify.com. Only an 11-character video id from the answer gets into an address. Play is pressed only in a page whose address is the one that Halo just opened. For that, Halo reads the address and the player of browser windows with YouTube or Spotify in their title, also if it may not read the screen, but not of private windows. The model gets only the title of what plays |
| An accidental or early click or key on the approval card | Approve works 1 s after the card shows and clicks before that restart the delay; Cancel has the focus; Enter never approves; held keys are ignored; the card takes no focus from other programs |
| Text that disguises what is being approved | The card shows every argument as plain text, with invisible and reordering characters spelled out |
| Halo approving its own request or changing its settings | Its windows are hidden from the window tools of every running Halo; no tool changes settings; saved settings pass the same checks and cannot hold policy changes or the API key |
| Typed text that acts as a command or message | One line, Enter never pressed, terminals refused |
| Typing into the wrong place | Approval names the window; it is checked again, then the front window and the text field before every character |
| A key left held down | Each press and its release go to Windows in one call |
| Secret leakage | Env or Windows Credential Manager only; redacted audit log; the key is removed from the environment that opened apps inherit |
| Runaway automation | Stop phrases, Esc, double-Esc, tray stop, pause on physical mouse movement; typing stops on any key, mouse button, or the pointer in a screen corner (the `pyautogui.FAILSAFE` rule) |
| Another program or a page approving actions | The pages talk to Halo inside its process, without a port; remote debugging is turned off; only the card's window can approve, with a one-time number |
| Hostile text shown in a page | Drawn as cleaned Markdown under a strict content policy; pages cannot load anything from outside, open windows, download or leave |
| Approving something that was not shown | The card puts the arguments first, each apart from the others; Approve needs a scroll to the end if they do not fit |
| Text that starts a program | No text into terminals, File Explorer, Run, Start, Task Manager or classic dialogs; no clicks in Run, Start, Task Manager or known launchers such as PowerToys Run. An unknown launcher is not recognised |
| Clicking or filling in the wrong control | Off by default; approval names the window, the control and its state; both are looked up and compared again just before one single action; no second try. Text recognised in the picture of a window is clicked with the mouse, where it was found again |
| Private text on the screen reaching an online model | "Share text" is off by default; private windows, password managers, credential dialogs and administrator windows are refused; password fields and values that look secret are hidden. Other visible names, values and recognised text are sent. A chat with the AI on this PC is not passed on when an online one is chosen |
| Pictures of the screen | One picture for a question, in memory only: never in a file, the log, the chat or the history. The local model that looks runs on this PC. For an online model it is tier 2 and asks each time, except in Full control. Not while a private window or password manager is visible, checked before and after the picture; Full control has no such limit |
| Instructions shown in a picture | What was seen counts as outside text, like `read_screen`. The model that looks has no tools |
| A key sent to the wrong server | A key for an address the user typed is kept with that address; redirects are refused |
| Money spent or data sent by a model through research or images | Approval every time when the model picks them; not offered without a key or in device only |
| A download that was tampered with or broke off | Speech and hand files get their name only once their pinned checksum is right; Set-up can check them again. Ollama checks its own models. The model name is checked and cloud models are refused |
| Halo starting a planted program as Ollama | Only `ollama.exe` in Ollama's two usual folders, never looked up by name |
| Another program giving orders to the running Halo | The local pipe is open to the same user only and knows two words: show and quit |
| Starting with Windows without the user knowing | Off by default; only a click in the installer or on the Set-up page changes it, and it is logged |
| Uninstalling deletes something of the user | Data stays unless the user says so, and then only what Halo made is deleted |
| A changed Setup.exe | Not signed and not published. GitHub builds it only as a check and does not keep it |
| Damage beyond the user's own rights | Runs as a standard user, never as administrator |
| Typing into a password field or private window | Detected and blocked, best effort. Unknown text fields are refused. Private windows are recognised by English names only |
| Clipboard secrets sent to the model | Reading needs approval every time; text marked by a password manager, or that looks like a secret, is refused |
| Private windows or password managers in lists and screenshots | Left out of lists; no screenshot while one is open and not minimized |

## Risk tiers

| Tier | Examples | Default |
|---|---|---|
| 0 | time, battery, list windows, look at the screen with a model on this PC | allow |
| 1 | open an installed app without arguments (never asks), or http(s) URL, volume, media keys, focus window, write clipboard, open/search sandboxed files, screenshot to local disk | allow |
| 2 | type text, close app, create/rename file, read clipboard, lock/sleep, restart/shutdown, settings changes, computer-use click/type, screenshot sent to a cloud model | approval every time |
| 3 | delete, shell, uninstall, registry, network config, send messages/email, purchases, password managers | block |

Every tier is audited. Configuration may make a tool stricter, never looser than its tier.

A click on a control can have any effect that the program gives it, also one that tier 3 blocks elsewhere,
such as sending or buying. Only the approval of that click stands before it.

### Full control
A mode that the user turns on. It is off by default, and only the page or the settings file can change
it, never a tool. Nothing asks for approval then, also not
buying, sending, deleting, closing, restarting or shutting down, and also not after the AI has read text
from outside. Every window can be read and used, also private windows, password managers, terminals and
the Start menu, and the AI gets the tools `click` and `press_key`.

What stays: every call goes through the registry and the audit log, tier 3 is blocked, an approval that
the user set for a tool themselves is kept, and fields that a program marks as password fields are neither
read nor filled in. In a program that does not say what is selected, Halo types without that check. File
tools keep to their folders. There is still no tool that deletes files or runs a command, but Halo can
type into a terminal. Moving the mouse into a corner of the screen, or pressing a key, stops an action.

The AI cannot close a program, lock, sleep, restart or shut down unless the user's words mention it.

What remains is large, and the user chose it: a misheard request, or text on the screen that tricks the
AI, can do anything that a click or a key can do. Only the instructions of the AI speak against that. Windows
itself keeps Halo out of programs that run as administrator.

## Out of scope
Malware already running as the user, and physical access to an unlocked PC.
Speaker verification is a convenience, not authentication.
