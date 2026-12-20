# Lessons from building it

Real findings on Windows 11, measured, not guessed.

- `os.path.exists(r"\\.\pipe\name")` is always False in Python on Windows: named pipes are invisible to it. List the pipe folder instead: `name in os.listdir(r"\\.\pipe")`. This is how the Docker engine pipe is detected.
- Plain `python` can take 2 s or more to start (user site and `.pth` processing). `python -I -S` starts in a fraction of that. Use it for any hook or script that needs only the standard library; a hook that runs on every session start pays this cost every time.
- `docker ps` (up to 5 s cold) and `tasklist` (about 2 s) are too slow for a hook. Probe TCP ports in parallel with short timeouts (0.3 s), and read the process list with a Toolhelp snapshot through `ctypes` (a few milliseconds).
- A status hook must never fail the session: wrap everything, print `{}` and exit 0.
- Never print a server config: MCP entries often contain API keys in `env`. Print names only, and test that a planted secret never appears in the output.
- Write JSON atomically (temp file plus `os.replace`) with LF endings, and copy the old file to a backup folder first.
- When moving a config entry between two files, write the destination first: if the second write fails, the entry is parked, not lost.
