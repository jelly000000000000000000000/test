# TEESimulator-RS GitHub Watcher

This project watches the GitHub repository `Enginex0/TEESimulator-RS` and sends an email to `2565124475@qq.com` as soon as a new commit or release is detected.

## Features

- Polls the target GitHub repository on a fixed interval
- Tracks both commit feed and release feed
- Sends alerts through QQ Mail SMTP
- Avoids duplicate alerts by storing the last seen feed item locally
- Supports startup automation on Windows

## Files

- `main.py`: watcher and mail sender
- `.env.example`: configuration template
- `run_watcher.bat`: background launcher
- `start_watcher.vbs`: silent launcher for Windows startup
- `install_autostart.ps1`: installs Windows autostart
- `uninstall_autostart.ps1`: removes Windows autostart

## Setup

1. Create a `.env` file from `.env.example`
2. Fill in:
   - `SMTP_SENDER_EMAIL`
   - `SMTP_AUTH_CODE`
3. Test mail delivery:

```powershell
venv\Scripts\python.exe main.py --test-email
```

4. Run the watcher:

```powershell
venv\Scripts\python.exe main.py
```

## Autostart

Install Windows autostart:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1
```

The script uses the current Windows user's Startup folder automatically.
It does not use your GitHub username, repository name, or GitHub profile path.

Remove Windows autostart:

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall_autostart.ps1
```

## Notes

- `.env` is intentionally ignored and should never be committed
- If the QQ Mail authorization code is exposed, invalidate it in QQ Mail and generate a new one
