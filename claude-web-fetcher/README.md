# Claude Web Fetcher

Retrieves your own conversations, their files, Claude Code-web (epitaxy) sessions and
account data exports from claude.ai. Every request runs inside your logged-in claude.ai tab
in Chrome, through the cdp-daemon skill, so Cloudflare and the login are handled the way they
are for the tab itself; it calls the same web endpoints the claude.ai app uses. A headless
patchright browser with a `sessionKey` cookie is the fallback.

## What it does

- Lists your claude.ai conversations and reads full message trees.
- Finds every file a conversation refers to, on every branch: files you attached and
  pasted images, images inside tool results, files the model sent with `SendUserFile`, files
  attached to assistant messages, and sandbox outputs from `present_files` ("wiggle" files).
- Downloads them, reading the original bytes and recording which endpoint they came from.
  When the original is gone it falls back to claude.ai's preview (a smaller WebP for an
  image) and, for an upload, to the copy on the conversation's sandbox VM.
- Triggers an account data export, follows its part list and downloads every part,
  resuming a download that breaks off and reporting the parts that failed.
- Finds the Claude Code session a conversation's tools ran in and reads its event stream,
  which includes the subagents' work and the thinking-block signatures, and the files the
  session synced.
- `dump/` turns one conversation into a folder: the raw JSON, every file, the Code
  session's events and the transcript files rebuilt from them, and a Markdown transcript of
  every block and branch. `SKILL.md` lists the steps.
- `teleport.py` turns exported conversations into Claude Code sessions you can resume
  locally (`TELEPORT_RECIPE.md`).

## When to use it

For getting your own data back out of claude.ai when the UI does not give you a clean
path: pulling a file out of an old chat, archiving a conversation with everything it refers
to, or reading a Code-web session's events programmatically. It acts entirely as you, on
your own account.

## Quick start

```python
import sys
from pathlib import Path
sys.path.insert(0, "/path/to/claude-web-fetcher")
from claude_web import ClaudeWeb

with ClaudeWeb() as client:                 # your logged-in Chrome, via the cdp-daemon
    convos = client.list_conversations(limit=10)
    tree = client.get_conversation(convos[0]["uuid"])
    out = Path.home() / "convo-files"; out.mkdir(exist_ok=True)
    for i, f in enumerate(client.find_files(convos[0]["uuid"], convo=tree)):
        d = client.fetch_file(f)            # bytes, the endpoint they came from, media type
        (out / f"{i:04d}_{Path(f.name).name or f.kind}").write_bytes(d.data)
```

See [`SKILL.md`](SKILL.md) for the full API, the `FileRef` kinds, the export and the Code
session calls, and the `dump/` steps.

## Session key (patchright fallback only)

`acquire_session_key()` tries several sources in order: a saved `~/claude_desktop_login`
file, the Claude Desktop cookie store, Firefox cookies, and a running Chrome instance over
CDP. A standalone `extract_from_chrome.py` is also provided for a one-time manual grab that
keeps the value out of your terminal scrollback.

## Dependencies

- The default backend needs the cdp-daemon skill and Chrome; the client itself uses only the
  Python standard library.
- The fallback needs `patchright` (`pip install patchright && python3 -m patchright install
  chromium`), and `websocket-client` if you use the Chrome-over-CDP key source.

## Scope and intent

This pulls your own data from your own account using your own session. The `sessionKey`
grants full access to the account, so treat it like a password: do not paste it where it
can be logged, and rotate it if it leaks. The tool does nothing you could not do by hand in
a logged-in browser; it makes it scriptable.
