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
| Speech from TV, music or other people | Voice never approves Tier 2 or 3; pressing the talk key at an approval prompt denies it |
| Always-open microphone while `jarvis listen` or `jarvis ui` runs | Only the last 5 s are held, in memory; speech is recognised locally and only after a key press; the transcript goes to the chosen AI, by default on this PC; the settings window can keep it closed |
| Global key monitoring | Polls only the talk key and Esc; no keyboard hook |
| Tampered speech models | Pinned revision and SHA-256, checked on download |
| Model picks a harmful or malformed action | Typed schemas, app allowlist, step limit, no shell tool |
| Path traversal or access to sensitive folders | Real paths, with links resolved, inside configured roots; hidden and system items, `AppData`, browser profiles, credential stores and Jarvis's own code and logs blocked |
| Opening or creating a file that runs code | Only documents, pictures, sound and video open; only `.txt`, `.md` and `.csv` are created; renaming keeps the type |
| Data carried out in a web address | `open_url` ships set to ask, and the approval shows the exact address |
| An accidental or early click or key on the approval card | Approve works 1 s after the card shows and clicks before that restart the delay; Cancel has the focus; Enter never approves; held keys are ignored; the card takes no focus from other programs |
| Text that disguises what is being approved | The card shows every argument as plain text, with invisible and reordering characters spelled out |
| Jarvis approving its own request or changing its settings | Its windows are hidden from the window tools of every running Jarvis; no tool changes settings; saved settings pass the same checks and cannot hold policy changes or the API key |
| Typed text that acts as a command or message | One line, Enter never pressed, terminals refused |
| Typing into the wrong place | Approval names the window; it is checked again, then the front window and the text field before every character |
| A key left held down | Each press and its release go to Windows in one call |
| Secret leakage | Env or Windows Credential Manager only; redacted audit log; the key is removed from the environment that opened apps inherit |
| Runaway automation | Stop phrases, Esc, double-Esc, tray stop, pause on physical mouse movement; typing stops on any key, mouse button, or the pointer in a screen corner (the `pyautogui.FAILSAFE` rule) |
| Damage beyond the user's own rights | Runs as a standard user, never as administrator |
| Typing into a password field or private window | Detected and blocked, best effort. Unknown text fields are refused. Private windows are recognised by English names only |
| Clipboard secrets sent to the model | Reading needs approval every time; text marked by a password manager, or that looks like a secret, is refused |
| Private windows or password managers in lists and screenshots | Left out of lists; no screenshot while one is open and not minimized |

## Risk tiers

| Tier | Examples | Default |
|---|---|---|
| 0 | time, battery, list windows | allow |
| 1 | open allowlisted app or http(s) URL, volume, media keys, focus window, write clipboard, open/search sandboxed files, screenshot to local disk | allow |
| 2 | type text, close app, create/rename file, read clipboard, lock/sleep, restart/shutdown, settings changes, computer-use click/type, screenshot sent to a cloud model | approval every time |
| 3 | delete, shell, uninstall, registry, network config, send messages/email, purchases, password managers | block |

Every tier is audited. Configuration may make a tool stricter, never looser than its tier.

## Out of scope
Malware already running as the user, and physical access to an unlocked PC.
Speaker verification is a convenience, not authentication.
