# ROOT Terminal on Replit

This is the imported Python standard-library web terminal. Keep the existing
`app.py` / `ui.html` structure; no framework migration is needed.

## Run

Use the **Run** button (workflow: **Start application**).
The workflow runs `PORT=5000 python3 app.py`, listening on `0.0.0.0:5000`.
Python 3.12 and Bash are configured in `.replit`. No third-party Python packages
are required. The Docker/Fly.io files are retained for their original environment;
Replit runs the Python entry point directly, not `start.sh`.

## Login and configuration

- Username: `yusf` by default; override with `TERM_USER` if needed.
- Password: set `TERM_PASS` in Replit Secrets. Startup fails if it is missing.
  Never restore the repository's old hardcoded password.
- Optional `TG_TOKEN` and `TG_OWNER` enable the existing Telegram bot. They are
  not required for the web terminal and are not configured by this setup.
- `DATA_DIR` optionally overrides storage. By default, existing `/data` storage
  is used when available; otherwise `.local/terminal/` in this workspace is used.
  This directory is ignored by Git. Shell home, working files, session metadata,
  and output buffers live there. Processes restart when the server restarts;
  session names and recent output are restored, not running jobs.

## Environment and safety

This app gives authenticated users command execution and filesystem access as
the Replit workspace user, **not Linux root**. Only give the password to trusted
users: terminal commands inherit the application's environment and can access
its secrets. Existing login protection remains enabled.

Replit uses Nix, not Debian `apt-get`; the imported apt restore script does not
run here. The app's apt-based package helper cannot install system packages here.
Add required tools through Replit's system dependency configuration instead.
The optional imported npm helper needs Node.js/npm, which this Python-only
setup does not add.

This setup is for the workspace preview. Do not assume workspace files or live
shell processes will persist in a published instance. Publishing this
remote-command terminal needs a separate security and storage review.
