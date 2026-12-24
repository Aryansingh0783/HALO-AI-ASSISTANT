# Test report

Stage 6, 2026-12-24, on one Windows 11 PC. PASS was seen to work, NOT TESTED was not tried.

## Installer

Tried with a trial build that installs under another name, in a folder with a space in its path.

| | |
|---|---|
| Installs without an administrator, into the chosen program and data folders | PASS |
| Start menu entry, entry in Windows Settings, start with Windows | PASS |
| Update while Halo runs: ends it, removes old program files, keeps data and choices | PASS |
| Uninstall keeps the data | PASS |
| Uninstall with `/REMOVEDATA` deletes only what Halo made, not the user's files | PASS |
| The pages of the wizard, clicked by hand | NOT TESTED |
| A PC on which Halo, Python and Ollama were never installed | NOT TESTED |
| Windows 10 | NOT TESTED |
| Starting at a real sign-in to Windows | NOT TESTED |

## Installed program

| | |
|---|---|
| Opens its windows, and stores everything in the data folder | PASS |
| `check`: speech, recognition, hand tracking and saved keys | PASS |
| A second start shows the first one; `quit` ends it | PASS |
| Starts Ollama, and ends it again | PASS |
| Real microphone and speaker in the installed program | NOT TESTED |

## Downloads

| | |
|---|---|
| Resumes, starts over if the server cannot resume, refuses a wrong checksum | PASS (made-up server) |
| huggingface.co answers a request to resume | PASS (16 bytes) |
| Ollama downloads a model with progress, and goes on after a pause | PASS (3.3 GB from ollama.com) |
| Errors of a model download | PASS (made-up server) |
| A complete first download from the Set-up page | NOT TESTED |

## Screen vision

| | |
|---|---|
| Finds out by itself that a question needs a look, and answers from the picture | PASS (real models, drawn picture) |
| Reads an error text, names colours and places, does not see what is not there | PASS (same) |
| Pictures of the whole screen and of one window | PASS (size and speed; 0.06 to 0.25 s) |
| Private windows, approval for online models, nothing in the log | PASS (automated) |
| Claude and OpenAI as the model that looks | PASS (made-up server) |
| Photos, videos and games on a real screen | NOT TESTED |

## When something fails

Automated, with made-up parts: no microphone, a microphone that is unplugged, no network, an AI that does not
answer or answers nonsense, an action that raises an error, damaged settings, missing speech files, and an
unexpected error, which goes to the log without what the user said. All PASS.

## All checks

| | |
|---|---|
| ruff, mypy (strict), pytest, page tests | PASS |
| Known vulnerabilities in the 118 locked packages, from osv.dev | PASS, none |

Earlier stages still need a person for: a real voice saying "Hey Halo", a real hand in front of the camera, and
an alarm heard aloud. See `PROGRESS.md`.
