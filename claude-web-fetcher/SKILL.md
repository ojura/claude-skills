---
name: claude-web-fetcher
description: Fetch conversations, files, artifacts, Claude Code-web sessions, and account data exports from claude.ai, including thinking-block signatures (in the export, or in the Code session's events for a conversation whose tools ran as Claude Code). Lists/reads conversations and Code-web (epitaxy) sessions, finds and downloads every file a conversation refers to (uploads, pasted images, tool-result images, files Claude sent, sandbox artifacts), triggers + downloads data exports. By default drives the user's real logged-in Chrome via the cdp-daemon (no Cloudflare, no sessionKey); headless patchright fallback available. Use when the user wants to retrieve a file, conversation, Code-web session, or signed-thinking export from their claude.ai history.
---

# Claude.ai Web Fetcher

Retrieves conversations, files, Claude Code-web sessions, and account data
exports from claude.ai.

## Backends

- **`backend="cdp"` (default)** drives the user's real, logged-in Chrome via the
  **cdp-daemon** (`127.0.0.1:7799`; see the cdp-daemon skill). No Cloudflare
  friction, no `session_key` needed. The daemon is **auto-started** if it isn't
  running, and a parked one (a connect attempt expired un-Allowed, e.g. after
  overnight socket drops) is **auto-revived** with one `/reconnect` kick
  (`_ensure_daemon()`). The daemon's in-process presser handles Chrome's "Allow
  remote debugging?" dialog itself; a manual Allow click is only ever needed if
  AT-SPI genuinely cannot see Chrome.
- **`backend="patchright"`** is the headless fallback; it launches its own browser and
  needs a `session_key`. Cloudflare-prone (patchright currently flaky); use only if
  the real-Chrome path is unavailable.

```python
import sys, os
sys.path.insert(0, os.path.expanduser("~/.claude/skills/claude-web-fetcher"))
from claude_web import ClaudeWeb

# Default: real Chrome via the cdp-daemon, so no session key is needed.
with ClaudeWeb() as c:
    convos = c.list_conversations(limit=10)

# Fallback: headless patchright (needs a session key).
from claude_web import acquire_session_key
with ClaudeWeb(acquire_session_key(), backend="patchright") as c:
    ...
```

## Usage

```python
from pathlib import Path

with ClaudeWeb() as c:
    convos = c.list_conversations(limit=10)

    # Full conversation tree (a forest; its thinking blocks come without signatures)
    full = c.get_conversation(convos[0]["uuid"])

    # Files in a conversation, each listed once. Names repeat (a file sent in several
    # versions, outputs of the same name), so give each its own file name;
    # dump/files.py does this for a whole conversation.
    out = Path("/tmp/convo-files"); out.mkdir(exist_ok=True)
    for i, f in enumerate(c.find_files(convos[0]["uuid"], convo=full)):
        c.download_file_to(f, out / f"{i:04d}_{Path(f.name).name or f.kind}")

    # Account data export: trigger -> poll signed url -> download every part (the downloads
    # use plain urllib). Date-scope to cut size. Returns the paths written; the conversations
    # part holds conversations.json, the source of the thinking signatures.
    c.export_account("/tmp/export", start_date="2026-06-14",
                     end_date="2026-06-22", skip_files=True)
```

## API summary

### Client
- `ClaudeWeb(session_key=None, backend="cdp", daemon=None)` is a context manager.
  `session_key` is only needed for `backend="patchright"`.
- `verify()` returns the org name, uuid, billing_type, capabilities and rate_limit_tier

### Conversations
- `list_conversations(limit=60)`
- `get_conversation(uuid, full=True)` returns the full message tree
- `find_files(conversation_uuid, convo=None)` → `[FileRef]`, every file the conversation refers
  to, on every branch of the tree, each once. Pass the `get_conversation` result as `convo`
  to avoid fetching it twice. `list_files(convo)` does the same for a tree you already have,
  such as one conversation of the export.
- `fetch_file(ref)` → `Download(data, endpoint, media_type)`: the bytes, the endpoint they came
  from (`files/contents`, `files/preview`, `wiggle/download-file` or `wiggle/download-files`)
  and the media type. `download_file(ref)` returns only the bytes, and
  `download_file_to(ref, dest)` writes them to `dest` through a temporary file.
- `file_contents(file_uuid)` returns the original bytes of any file claude.ai keeps under a
  file uuid, including the images inside tool results, from
  `/api/organizations/{org}/files/{uuid}/contents` (the endpoint claude.ai's own download
  button uses). It sends an empty Content-Type, so `fetch_file` takes an image's type from
  its first bytes. `file_preview(file_uuid)` reads `/api/{org}/files/{uuid}/preview`, which
  returns 404 for Files API files and a smaller WebP re-encoding of an image.
  `vm_file(conversation_uuid, path)` reads a path on the conversation's sandbox VM.
- A request answered with a status outside 200-299 raises `HTTPError`, whose `status` holds
  the status.

### Account data export
- `trigger_export(start_date=None, end_date=None, skip_file_content=True)` → `nonce`
  (dates `YYYY-MM-DD` or ISO; omit both to export everything; a date-only `end_date` is end-day-inclusive)
- `export_signed_url(nonce)` returns a signed GCS url, or `None` while the export is still building. A 200 uses up the nonce, so a 200 without a url raises, and so does a nonce that was already used (`export_link_used`).
- `poll_export(nonce, timeout=900, interval=5)` → url (blocks until ready; raises TimeoutError after `timeout`s, or RuntimeError if the link is spent)
- `download_export(signed_url, dest_dir)` → `[Path]`, every file it wrote. It downloads with
  plain `urllib`, since the signed GCS URLs work without the browser's cookies. The export's
  signed URL leads to a JSON part list, saved as `export-manifest.json`, with one
  `export_url` per part (`light_metadata`, `projects`, `memories`, `feedback`, `frames`,
  `claude_code_cloud`, `conversations`). Each `export_url` is a claude.ai page,
  `https://claude.ai/export/{org}/download/{part_nonce}`. A plain fetch of it returns HTML;
  in the browser, the page posts `part_nonce` to the same `export_signed_url` endpoint and
  downloads the GCS zip it gets back, and `download_export` does the same for each part.
  - The part list's `instructions` say each link expires 24 hours after it is created and may
    stop working before then once it has been used. So each part nonce is posted once, and a
    download that breaks off is retried with the signed URL from that post, asking for the
    rest with a `Range` header. Whether a signed URL accepts a second GET could not be
    checked without starting an export.
  - A part is written as `<name>.part` and renamed when it is complete and a readable zip. A
    part already in `dest_dir` as a readable zip is skipped, so running `download_export`
    again with the same signed URL fetches only the missing parts.
  - Every part is attempted. When any fails, `ExportIncomplete` is raised afterwards; its
    `failed` maps each failed part to its `export_url`, the signed URL if one was obtained,
    and the error, and its `paths` lists the files written.
  - A signed URL that leads straight to a zip is saved as `export.zip`. Any other response is
    saved as `export-response.bin` and raises `ValueError`.
- `export_account(dest_dir, start_date=None, end_date=None, skip_files=True, timeout=900)` does the whole export in one call
  trigger→poll→download every part; `conversations-000.zip` holds `conversations.json`.

  Flow: `POST /api/organizations/{org}/export_data` → `POST .../export_signed_url/{nonce}?include_files=true`
  → GET the signed `storage.googleapis.com` part list → per part, `POST .../export_signed_url/{part_nonce}?include_files=true`
  → GET its signed zip. See `claude_ai_vs_cc_format.md`.
- Where the thinking signatures are. The live read (`get_conversation`) returns thinking
  blocks without a `signature` key. The export includes the signatures (in an earlier
  145-conversation export, 84% of the thinking blocks had a non-empty one), except for a
  conversation whose tools run as Claude Code on claude.ai (`integration_name: "Claude
  Code"` on its tool blocks, messages sent through `SendUserMessage`). In the export, such
  conversations had every thinking block empty and unsigned (3,028 blocks in 3
  conversations), whether or not the block was marked `thinking_hidden`, and so did the live
  read of the one checked (2,747 blocks). The Code session's events of such a conversation
  (below) hold the signatures: in the session checked, 2,729 of the main thread's 2,745
  thinking blocks and all 6,195 of the subagents'; the other 16 belong to replies that were
  interrupted. As thinking text the events hold only the `summaries` titles, one per line,
  followed by "…", so of these sources only the signature holds the reasoning, encrypted.

### Claude Code-web sessions (epitaxy / cowork)
- `list_sessions()` / `get_session(id)` / `get_session_events(id, limit=1000, after_id=None)`
  read `/v1/sessions`. For a Code session, `get_session_events` returns the same events as
  `code_session_events`, oldest first, each as its bare payload without the sequence number.
- `conversation_session(conversation_uuid)` returns the Code session that runs a claude.ai
  conversation's tools (when its tool blocks say `integration_name: "Claude Code"`), found by
  the session tag `bard-conversation:<conversation uuid>`.
- `code_session_events(session_id, cursor=None, limit=500)` pages through
  `/v1/code/sessions/{id}/events` newest first; pass `next_cursor` back until it is empty.
  The stream records what the session's worker and its clients sent: the user and assistant
  messages of the main thread and of the subagents (marked `agent_id`), tool results, system
  events, results, and control requests and responses such as rewinds and recalled messages.
  It is not the container's transcript: the server numbers events as they arrive, and many
  transcript lines are not in the stream (`dump/session_transcripts.py` describes the
  differences). Its thinking blocks hold the signatures (see "Where the thinking signatures
  are" above).
- `code_session_teleport_events(session_id, cursor=None, limit=1000, subagents=False,
  session_agent_id=None)` pages through `/v1/code/sessions/{id}/teleport-events` oldest
  first: transcript lines as Claude Code wrote them in the container, with their own
  `parentUuid`. Without options it returns the main transcript from its last compaction on;
  with `subagents=True`, each subagent's transcript, from its prompt line when the agent
  never compacted and from its last compaction otherwise.
- `session_file(session_id, path)` reads a file synced from the session's environment, also
  while the session is disconnected. Only paths under `/mnt/user-data/outputs`,
  `/mnt/user-data/working` and `/mnt/project-files` are accepted; for a path elsewhere, such
  as under `/home/claude`, the server answers 400.
- These calls send `CCR_HEADERS` (`anthropic-version`, `anthropic-beta: ccr-byoc-2025-07-29`,
  `anthropic-client-feature: ccr`), the values claude.ai's page sends; without
  `anthropic-version` the endpoints return 400. The patchright backend captures the page's
  headers live instead.
- For a conversation whose tools run in a Code session, `wiggle/download-file` and
  `wiggle/list-files` return 404 or 400; its synced files are read with `session_file`.

## Dumping one conversation in full

`dump/` turns one conversation into a folder with the raw JSON, every file, and a Markdown
transcript that writes out every block in full (text, thinking summaries, each tool call's
complete input, each tool result, images, pasted text, injected prompts) and every branch.
Put the output in its own new directory, and run the scripts from `dump/` with `python3 -I`:

1. `fetch.py <conversation_uuid> <dir>` writes `<dir>/conversation.json`, the live tree, and
   lists its files.
2. `files.py <dir>/conversation.json <dir>` downloads every file `find_files` lists, including
   the tool-result images, into `<dir>/files/<kind>/` (delivered files go under their send
   time, so each version is kept), and writes `files/manifest.json` after every file with
   the endpoint the bytes came from. A file never replaces another one: a name that is taken
   gets a prefix, and names are cut to fit the file-name limit. Run it again to fetch only
   what is missing, also after an interruption; it exits with status 1 when a file failed.
3. Optional, for the content only the export has: `export_account(<export_dir>, start_date,
   end_date)` covering the conversation's dates, unzip the conversations part, then
   `extract_export.py <conversations.json> <dir>/conversation.json <dir>/conversation.export.json`.
4. For a conversation whose tools ran as Claude Code: `session_events.py <conversation_uuid>
   <dir>` writes `session.json`, `session-events.jsonl` (every event of the session's stream,
   including the subagents' events, which the claude.ai conversation does not contain) and
   `teleport-events.jsonl` (the transcript lines Claude Code wrote in the container, for each
   transcript from its last compaction on, or from its start if it never compacted); run it
   again to add newer events. Then
   `session_thinking.py <dir>` matches each claude.ai thinking block to its event and
   writes `thinking.json`: the event's signature and text, whether that text only repeats
   the summary titles, and the event's `aborted` and `is_virtual` flags.
   `session_transcripts.py <dir>` rebuilds the transcript files Claude Code
   keeps in the container, under `<dir>/container/root/.claude/projects/<slug>/`:
   `<session_id>.jsonl` and `<session_id>/subagents/agent-<id>.jsonl` with
   `agent-<id>.meta.json`. It writes the recorded lines as they are and makes the earlier
   lines from the events: each message goes where the session's `init` and `status` events
   put it, re-sent messages are linked as the rewind responses say, and recalled messages are
   left out. Its docstring states where every line and field comes from and how the files
   differ from the container's.
   `verify_transcripts.py <dir>` checks the rebuilt files against the session's records
   and does not use the splitter's code: the transcript lines
   `GET /v1/code/sessions/{id}/teleport-events` returns (kept by `session_events.py` in
   `<dir>/teleport-events.jsonl`), the rewind and `cancel_async_message` responses, the
   `user_message_uuids` of `init` and `status` events, the event payloads and the claude.ai
   tree. Its docstring lists each rule and the measurements behind it. It prints every
   mismatch on a line of its own and exits with status 1 when there is any.
   `tests/test_verify_transcripts.py <dir> <scratch dir>` runs it on the recorded lines and
   on mutated copies of the rebuilt files.
5. `render.py <dir>` writes `transcript.md` (the conversation's fields, then the active
   branch from the first message to the current leaf) and `branches.md` (every other
   message, with links both ways at each branch point, then the messages that reached the
   Code session from claude.ai and are missing from claude.ai's tree, such as recalled
   messages; `transcript.md` points to each of them). Every block is written with all its
   fields and its timestamps as the source has them; a field that is null, false or empty
   is left out, and the header says so. The header lists the inputs used, since the export,
   `thinking.json` and `session-events.jsonl` are optional. The signatures from
   `thinking.json` are in collapsed sections.
6. `verify.py <dir>` checks the Markdown against the same inputs: the inputs line, where each
   message is in both files, each message's heading and field line, every block in order by
   its heading line with its content inside its own part of the section, the messages only
   the export has, and the messages from the session's events. It lists every mismatch and
   exits with status 1 if there is one. `tests/verify_md_mutations.py [<dir>]` edits the
   rendered Markdown in 19 ways and requires `verify.py` to fail on each.

The live tree supplies the block order, the active leaf, the timestamps and the file uuids.
The export adds the system prompts injected into the first message, the document markers in
human messages, and, for a conversation whose tools run as Claude Code, the
`SendUserMessage` call behind each of Claude's messages (`export_join.py`); the live tree
shows such a message as plain text.

## FileRef kinds
Every kind except `wiggle` has `file_uuid` set and is read from `files/contents`. `FileRef.key`
is `file_uuid`, or the sandbox path for a `wiggle` file.
- `kind="upload"`: files the user attached (blob or document). If `files/contents` returns 404, `fetch_file` tries `files/preview`, then the copy on the sandbox VM (`wiggle/download-file?path=/mnt/user-data/uploads/<name>`). The VM keeps uploads after the asset store has deleted them.
- `kind="image"`: images the user pasted or attached. If `files/contents` returns 404, `fetch_file` falls back to `files/preview`, which is a smaller WebP.
- `kind="tool_image"`: images inside tool results, such as screenshots the model read. `name` is empty. The same fallback to `files/preview` applies.
- `kind="delivered"`: files the model sent with `SendUserFile`, listed in the tool result's `file_deliveries`. `path` is the sandbox path they were sent from. A path sent several times has one entry per send, each with its own `file_uuid`; `created_at` orders the versions.
- `kind="assistant_file"`: files claude.ai attached to an assistant message (its `files` array).
- `kind="wiggle"`: sandbox `present_files` outputs, read from `wiggle/download-files` as a zip; a zip that holds one file is unpacked.

## Session key acquisition (patchright backend only)

`acquire_session_key()` tries, in order: `~/claude_desktop_login`, Claude Desktop
Cookies SQLite, Firefox cookies, Chrome via CDP; else raises with paste
instructions. Standalone `extract_from_chrome.py` for manual one-time use (keeps
the value out of conversation context).

## Architecture

- **CDP (default):** every API call is a `fetch(...)` run inside a real claude.ai tab
  via the cdp-daemon (`Runtime.evaluate`; `_evaluate()` dispatches `_get`/`_post`).
  The real session already holds `cf_clearance` + cookies, so Cloudflare and
  TLS-fingerprint issues vanish and no key handling is needed. `_cdp_attach()` finds
  (or opens) a live `claude.ai` tab and `Target.activateTarget`s it (un-freezing
  Memory-Saver tabs). `download_export` bypasses the browser entirely (the signed GCS
  URL is public).
- **patchright (fallback):** requests go through a headless browser context;
  Cloudflare solved on page load. On init it navigates to `/code` and captures the
  CCR headers from the first `/v1/sessions` request, reused for Code-web calls.

## Dependencies
- Default (CDP): the **cdp-daemon** skill + a Chrome with remote debugging (the
  daemon handles it). No Python deps beyond the stdlib.
- Fallback: `patchright` (`pip install patchright && python3 -m patchright install chromium`).

## Notes
- The export is async; `poll_export` waits for the signed URL. `export_signed_url` is
  **single-use**: a successful call consumes the link, and posting again returns 404 `export_link_used`.
- Thinking signatures are in the export, except for a conversation whose tools ran as Claude
  Code, whose signatures are in its Code session's events and `teleport-events` instead; and
  they are in local Claude Code JSONL. The conversation reads (`get_conversation` and the
  completion stream) leave them out. Full format/signature map: `claude_ai_vs_cc_format.md`.
- Reads have the same scope as the logged-in user on claude.ai.
- patchright caveat: do NOT use `add_init_script` on claude.ai (breaks DNS resolution).
