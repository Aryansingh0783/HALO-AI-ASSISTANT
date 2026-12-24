# User guide

## Install

Run `Halo-Setup-<version>.exe`. It is not signed, so Windows shows "Windows protected your PC": check that you
built it yourself or trust its source, then choose More info, Run anyway. It installs for you only.

You choose two folders. The program folder is emptied by every update. The data folder holds your settings,
chats, notes and the speech files (1 GB), and updates never touch it. The local AI is kept by Ollama.

## First start

Halo opens Connections, Set-up:

- **Speech**: needed to hear you and to speak. Download it once.
- **Local AI**: the button gets you to Ollama if it is missing. After you installed it, press Refresh, then
  Download. Halo picks a model that fits the PC, and starts Ollama by itself from then on.
- **Screen vision**: optional, 3.3 GB. Lets Halo see pictures, videos and games on the screen.
- **Hand gestures**: optional.
- **Start with Windows**: Halo then starts in the tray next to the clock.

A download goes on in the background while you use Halo. Pause it, or quit Halo, and it continues where it
ended after you press Download again.

Without Ollama, choose an online model in Execution and add its key in API keys. It then gets your requests.

## Use

| | |
|---|---|
| Ctrl+Alt+Space | Opens the command bar |
| Hold Right Ctrl | Speak, and let go |
| "Hey Halo" | After you turned it on in Connections, Voice |
| Esc | Stops speech, actions and alarms. Downloads go on |

Closing the window leaves Halo in the tray. Quit it from the tray icon. Starting Halo again shows the window of
the one that runs.

Safety, Full control and Read only under the text box set what Halo may do. In Full control nothing asks.

Ask "What's on my screen?", or anything about what you see. The first look after a while takes a few seconds,
because the model that looks has to be loaded. In Safety, turn on "Read the active window" in Connections, Desktop
access; Halo does not look while a private browsing window or a password manager is open. It looks when you ask,
and does not watch.

Halo speaks with one of four British voices. Choose another one in the settings, Voice, or say "speak slower" or
"speak faster".

## If something does not work

1. **Connections, Check Halo** tests the parts that you use and says what is missing.
2. **Connections, Set-up, Check files** compares every downloaded file with its checksum and removes damaged
   ones. Then press Download.
3. `Halo.exe check` in the program folder tries speech and hand tracking without a sound, and writes
   `logs\check.txt` in the data folder.
4. `logs\halo.log` in the data folder says where an unexpected error happened. It holds no messages, because
   they could contain what you said.

| | |
|---|---|
| Halo does not hear you | Windows Settings, Privacy, Microphone has to allow desktop apps. Choose the microphone in Connections, Voice |
| Answers are slow | Choose a smaller model in Execution, or an online one |
| A program ignores clicks | It may run as administrator, which Windows does not let Halo control |

## Update

Run the newer Setup.exe. It ends the running Halo, replaces the program and keeps the data folder.

## Remove

Windows Settings, Apps, Halo, Uninstall. It asks whether to delete your data too; No keeps it. Your own files in
`files` inside the data folder always stay. Keys stay in Windows Credential Manager under "Halo" until you remove
them in Halo, API keys, before you uninstall. Ollama and its models are a program of their own.
