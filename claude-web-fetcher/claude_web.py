"""
Claude.ai web session client.

Fetches conversations, the files they refer to, Claude Code-web (epitaxy) sessions and
their event streams, and triggers and downloads account data exports. The live conversation
read returns thinking blocks without their signatures. The account export includes them,
except for a conversation whose tools ran as Claude Code: there the export's thinking blocks
are empty and unsigned, and the Code session's events hold the signatures.

By default it drives the user's real logged-in Chrome via the cdp-daemon (127.0.0.1:7799,
see the cdp-daemon skill), so Cloudflare does not interfere and a session_key is not needed.
Pass backend='patchright' for the headless fallback, which launches its own browser and
needs a session_key; Cloudflare often blocks it.
"""

import json
import urllib.parse
import urllib.request
import urllib.error
import zipfile
import io
import base64
import mimetypes
from pathlib import Path
from dataclasses import dataclass


BASE = "https://claude.ai"

# The headers claude.ai's own page sends to /v1/sessions and /v1/code/sessions. Without
# anthropic-version those endpoints return 400. The patchright backend captures the
# page's headers live instead; the CDP backend sends these.
CCR_HEADERS = {
    "anthropic-version": "2023-06-01",
    "anthropic-beta": "ccr-byoc-2025-07-29",
    "anthropic-client-feature": "ccr",
    "content-type": "application/json",
}


@dataclass
class FileRef:
    """One file a conversation refers to. `kind` says where it came from:

    upload           a file the user attached (blob or document); `path` is its file uuid
    image            an image the user pasted or attached; `path` is its file uuid
    assistant_file   a file claude.ai attached to an assistant message; `path` is its file uuid
    tool_image       an image inside a tool result, such as a screenshot the model read;
                     `path` is its file uuid and `name` is empty
    delivered        a file the model sent with SendUserFile; `path` is the sandbox path it was
                     sent from. The same path is often sent several times, once per revision,
                     and each send has its own file uuid, so `created_at` orders the versions.
    wiggle           a present_files output; `path` is its /mnt/user-data/outputs/... path

    `file_uuid` is set for every kind except wiggle."""
    name: str
    path: str
    kind: str
    conversation_uuid: str
    message_uuid: str = ""
    size: int = 0
    file_uuid: str = ""
    created_at: str = ""

    @property
    def key(self) -> str:
        """The identifier of the file within its conversation: its file uuid, or for a wiggle
        file, which has none, its sandbox path."""
        return self.file_uuid or self.path


class HTTPError(RuntimeError):
    """A claude.ai request answered with a status outside 200-299. `status` is that status."""

    def __init__(self, status: int, url: str, body: str):
        self.status, self.url, self.body = status, url, body
        super().__init__(f"HTTP {status} from {url}: {body[:500]}")


class ExportIncomplete(RuntimeError):
    """Some parts of an export could not be downloaded. `paths` lists the files written;
    `failed` maps each failed part's file name to its export_url, the signed url if one was
    obtained, and the error."""

    def __init__(self, paths: list, failed: dict):
        self.paths, self.failed = paths, failed
        super().__init__(f"{len(failed)} export part(s) failed: " + "; ".join(
            f"{name}: {v['error'][:200]}" for name, v in failed.items()))


# download_export follows only https urls, which the signed GCS urls are.
_DOWNLOAD_URL_PREFIXES = ("https://",)


@dataclass
class Download:
    """The bytes of a file and where they came from. `endpoint` is one of FILE_ENDPOINTS.
    `media_type` is the Content-Type the server sent, without parameters. files/contents
    sends an empty Content-Type (seen for a PDF upload and a PNG tool-result image); for such
    bytes the type comes from image_type, and stays empty for bytes that are not an image. A
    file unpacked from a wiggle/download-files zip gets the type guessed from its name."""
    data: bytes
    endpoint: str
    media_type: str


# The image formats image_type recognises: (leading bytes, media type, file extension). WebP
# also needs "WEBP" at offset 8, after the RIFF header.
IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
    (b"RIFF", "image/webp", ".webp"),
)


def image_type(data: bytes) -> tuple[str, str]:
    """(media type, file extension) of PNG, JPEG, GIF or WebP bytes, or ("", "") for others."""
    for head, media_type, ext in IMAGE_SIGNATURES:
        if data.startswith(head) and (head != b"RIFF" or data[8:12] == b"WEBP"):
            return media_type, ext
    return "", ""


# The endpoints fetch_file reads a file from, in the order it tries them:
#   files/contents          the original bytes of a file stored under a file uuid
#   files/preview           a re-encoding claude.ai shows in the page (a smaller WebP for an image)
#   wiggle/download-file    one path on the conversation's sandbox VM
#   wiggle/download-files   a zip of sandbox paths, used for present_files outputs
FILE_ENDPOINTS = ("files/contents", "files/preview", "wiggle/download-file", "wiggle/download-files")


def list_files(convo: dict, conversation_uuid: str = "") -> list[FileRef]:
    """The files a conversation refers to, on every branch of its tree, each listed once.
    `convo` is a conversation as get_conversation returns it, or one conversation of the
    account export; the export's files[] entries lack file_kind and count as uploads."""
    conversation_uuid = conversation_uuid or convo.get("uuid", "")
    files: list[FileRef] = []
    seen = set()

    for msg in convo.get("chat_messages", []):
        msg_uuid = msg.get("uuid", "")
        created = msg.get("created_at", "")

        for f in msg.get("files") or []:
            # Live conversations tag each entry with file_kind blob, document or image. The
            # export's files[] holds only {file_uuid, file_name}, so an entry without
            # file_kind counts as an upload.
            fk = f.get("file_kind")
            if not (fk in ("blob", "document", "image") or (fk is None and f.get("file_uuid"))):
                continue
            fid = f.get("file_uuid") or f.get("uuid", "")
            if fid in seen:
                continue
            seen.add(fid)
            kind = ("assistant_file" if msg.get("sender") == "assistant"
                    else "image" if fk == "image" else "upload")
            files.append(FileRef(
                name=f.get("file_name", ""),
                path=fid,
                kind=kind,
                conversation_uuid=conversation_uuid,
                message_uuid=msg_uuid,
                size=f.get("size_bytes") or 0,
                file_uuid=fid,
                created_at=f.get("created_at") or created,
            ))

        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            # SendUserFile results list what they sent in file_deliveries: [{file_uuid, path}]
            for d in block.get("file_deliveries") or []:
                fid = d.get("file_uuid", "")
                if not fid or fid in seen:
                    continue
                seen.add(fid)
                files.append(FileRef(
                    name=d.get("path", "").rsplit("/", 1)[-1],
                    path=d.get("path", ""),
                    kind="delivered",
                    conversation_uuid=conversation_uuid,
                    message_uuid=msg_uuid,
                    file_uuid=fid,
                    created_at=created,
                ))
            if block.get("type") != "tool_result" or not isinstance(block.get("content"), list):
                continue
            for item in block["content"]:
                if not isinstance(item, dict):
                    continue
                # Images inside tool results: {type: image, file_uuid}, plus preview_url and
                # thumbnail_url in the live read.
                if item.get("type") == "image" and item.get("file_uuid"):
                    fid = item["file_uuid"]
                    if fid in seen:
                        continue
                    seen.add(fid)
                    files.append(FileRef(
                        name="",
                        path=fid,
                        kind="tool_image",
                        conversation_uuid=conversation_uuid,
                        message_uuid=msg_uuid,
                        file_uuid=fid,
                        created_at=created,
                    ))
                elif block.get("name") == "present_files" and item.get("type") == "local_resource":
                    fpath = item.get("file_path", "")
                    if ("wiggle", fpath) in seen:
                        continue
                    seen.add(("wiggle", fpath))
                    files.append(FileRef(
                        name=item.get("name", ""),
                        path=fpath,
                        kind="wiggle",
                        conversation_uuid=conversation_uuid,
                        message_uuid=msg_uuid,
                    ))

    return files


def _to_iso(d, end=False):
    """'YYYY-MM-DD' -> midnight-UTC ISO8601; for an end date, advance one day so the
    end day is inclusive (mirrors claude.ai's export UI). Full ISO passes through."""
    if isinstance(d, str) and len(d) == 10 and d[4] == "-" and d[7] == "-":
        import datetime
        day = datetime.date.fromisoformat(d) + (datetime.timedelta(days=1) if end else datetime.timedelta())
        return day.isoformat() + "T00:00:00.000Z"
    return d


def _find_gcs_url(obj):
    """Recursively find a storage.googleapis.com URL in a parsed JSON response."""
    if isinstance(obj, str):
        return obj if obj.startswith("https://") and urllib.parse.urlparse(obj).netloc.endswith("storage.googleapis.com") else None
    if isinstance(obj, dict):
        for v in obj.values():
            u = _find_gcs_url(v)
            if u:
                return u
    elif isinstance(obj, list):
        for v in obj:
            u = _find_gcs_url(v)
            if u:
                return u
    return None


def _deep_find(obj, key):
    """First non-container value for `key` anywhere in a nested dict/list."""
    if isinstance(obj, dict):
        if key in obj and not isinstance(obj[key], (dict, list)):
            return obj[key]
        for v in obj.values():
            r = _deep_find(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _deep_find(v, key)
            if r is not None:
                return r
    return None


class ClaudeWeb:
    DAEMON = "http://127.0.0.1:7799"

    def __init__(self, session_key: str | None = None, backend: str = "cdp",
                 daemon: str | None = None):
        """backend='cdp' (default): drive the user's real logged-in Chrome via the
        cdp-daemon (auto-started if not already running). backend='patchright':
        headless fallback, needs a session_key."""
        self.backend = backend
        if backend == "cdp":
            self.daemon = daemon or self.DAEMON
            self._ccr_headers = {}
            self._cdp_sid = self._cdp_attach()
        elif backend == "patchright":
            self._init_patchright(session_key)
        else:
            raise ValueError("backend must be 'cdp' or 'patchright'")
        self.org_id = self._ccr_headers.get("x-organization-uuid") or self._discover_org()
        if not self._ccr_headers:
            self._ccr_headers = {**CCR_HEADERS, "x-organization-uuid": self.org_id}

    def _init_patchright(self, session_key):
        from patchright.sync_api import sync_playwright
        if not session_key:
            raise ValueError("the patchright backend requires a session_key")
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._context = self._browser.new_context()
        self._context.add_cookies([{
            "name": "sessionKey", "value": session_key, "domain": ".claude.ai",
            "path": "/", "httpOnly": True, "secure": True, "sameSite": "Lax",
        }])
        self._page = self._context.new_page()
        with self._page.expect_response(
            lambda r: '/v1/sessions' in r.url and 'watch' not in r.url and 'events' not in r.url,
            timeout=20000,
        ) as resp_info:
            self._page.goto(f"{BASE}/code", wait_until="domcontentloaded", timeout=30000)
        req = resp_info.value.request
        self._ccr_headers = {
            k: v for k, v in req.all_headers().items()
            if k.startswith("anthropic-") or k == "x-organization-uuid"
        }

    # --- CDP backend: talk to the cdp-daemon, drive a real claude.ai tab ---

    def _daemon(self, path, payload=None, timeout=90):
        if payload is None:
            req = urllib.request.Request(self.daemon + path)
        else:
            req = urllib.request.Request(
                self.daemon + path, data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read() or b"{}")
            except Exception:
                body = {}
            # Any non-2xx from the daemon is a failure and has to be raised, never turned into a
            # body that would degrade to a silent None downstream)
            err = body.get("error") if isinstance(body, dict) else None
            raise RuntimeError(f"cdp-daemon {path} HTTP {e.code}: {err or str(body)[:200]}")
        except OSError as e:
            raise ConnectionError(str(e))

    def _cdp(self, method, params=None, sid=None, timeout=60):
        body = {"method": method, "timeout_seconds": timeout}
        if params is not None:
            body["params"] = params
        if sid:
            body["sessionId"] = sid
        return self._daemon("/cdp", body, timeout + 10)

    def _cdp_eval(self, sid, js, await_promise=True, timeout=90):
        r = self._cdp("Runtime.evaluate",
                      {"expression": js, "returnByValue": True, "awaitPromise": await_promise},
                      sid=sid, timeout=timeout)
        res = (r or {}).get("result", {})
        if "exceptionDetails" in res:
            raise RuntimeError("CDP eval exception: " + json.dumps(res["exceptionDetails"])[:300])
        return res.get("result", {}).get("value")

    def _ensure_daemon(self, wait=60):
        """Return /status once the daemon is connected, auto-starting cdp_daemon.py
        if it isn't running and kicking a parked daemon back into a connect attempt.

        The daemon parks itself (state 'failed') when a connect attempt expires
        un-Allowed - e.g. after overnight socket drops with the screen locked.
        One POST /reconnect revives it: the daemon's in-process presser presses
        the Allow dialog as soon as AT-SPI can see Chrome, so this normally
        completes hands-free within a few seconds."""
        import time, os, subprocess
        try:
            st = self._daemon("/status")
            if st.get("connected"):
                return st
        except ConnectionError:
            script = os.path.expanduser("~/.claude/skills/cdp-daemon/cdp_daemon.py")
            if os.path.exists(script):
                subprocess.Popen(["python3", script], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.time() + wait
        st, kicked = None, False
        while time.time() < deadline:
            try:
                st = self._daemon("/status")
                if st.get("connected"):
                    return st
                # Parked after a failed/expired attempt: kick ONE reconnect and let
                # the daemon's presser handle the dialog. Never kick repeatedly -
                # each kick is a fresh connect attempt (= potentially a dialog).
                if not kicked and st.get("state") in ("failed", "disconnected", "no_chrome"):
                    self._daemon("/reconnect", {})
                    kicked = True
            except ConnectionError:
                pass
            time.sleep(1)
        state = st.get("state") if st else "?"
        diag = (st or {}).get("diag") or ""
        raise RuntimeError(
            f"cdp-daemon not connected after {wait}s (state={state}). {diag} "
            "If the Allow dialog is visible in Chrome, clicking it completes the "
            "still-held connect attempt - then just retry.")

    def _cdp_attach(self):
        import time
        self._ensure_daemon()
        targets = self._daemon("/targets")
        pages = [t for t in (targets or [])
                 if t.get("type") == "page" and "claude.ai" in t.get("url", "")]
        # fast path: first tab already live at the claude.ai origin
        for t in pages:
            try:
                sid = (self._daemon("/attach", {"targetId": t["targetId"]}) or {}).get("sessionId")
                if not sid:
                    continue
                self._cdp("Target.activateTarget", {"targetId": t["targetId"]}, timeout=8)
                if self._cdp_eval(sid, "location.origin", await_promise=False, timeout=6) == BASE:
                    return sid
            except Exception:
                continue  # this tab is stale, frozen or just slow, so try the next one
        # none responded instantly: reuse existing tabs, polling their async un-freeze/
        # reload round-robin BEFORE opening a duplicate (a discarded tab reloads, not
        # instant). Poll every claude.ai tab rather than only the first, because the one that
        # may not be pages[0].
        sids = []
        for t in pages:
            try:
                sid = (self._daemon("/attach", {"targetId": t["targetId"]}) or {}).get("sessionId")
                if sid:
                    self._cdp("Target.activateTarget", {"targetId": t["targetId"]}, timeout=8)
                    sids.append(sid)
            except Exception:
                continue
        for _ in range(20):
            for sid in sids:
                try:
                    if self._cdp_eval(sid, "location.origin", await_promise=False, timeout=6) == BASE:
                        return sid
                except Exception:
                    pass
            time.sleep(0.5)
        # last resort: open a new tab
        r = self._cdp("Target.createTarget", {"url": f"{BASE}/new"}, timeout=15)
        tid = _deep_find(r, "targetId")
        if not tid:
            raise RuntimeError("could not open a claude.ai tab via the cdp-daemon")
        sid = (self._daemon("/attach", {"targetId": tid}) or {}).get("sessionId")
        if not sid:
            raise RuntimeError("could not attach to the opened claude.ai tab")
        try:
            self._cdp("Target.activateTarget", {"targetId": tid}, timeout=8)
        except Exception:
            pass
        for _ in range(20):
            try:
                if self._cdp_eval(sid, "location.origin", await_promise=False, timeout=6) == BASE:
                    return sid
            except Exception:
                pass
            time.sleep(0.5)
        raise RuntimeError(f"claude.ai tab never reached {BASE}")

    def _evaluate(self, js, timeout=90):
        """Run an invoked-IIFE JS string in a claude.ai page context; return its value."""
        if self.backend == "cdp":
            return self._cdp_eval(self._cdp_sid, js, await_promise=True, timeout=timeout)
        return self._page.evaluate(js)

    def close(self):
        if self.backend == "patchright":
            self._browser.close()
            self._pw.stop()
        # the cdp backend drives the user's own Chrome, so there is nothing to tear down

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _discover_org(self) -> str:
        return self._get_json("/api/organizations")[0]["uuid"]

    def verify(self) -> dict:
        org = self._get_json("/api/organizations")[0]
        return {
            "name": org.get("name"),
            "uuid": org["uuid"],
            "billing_type": org.get("billing_type"),
            "capabilities": org.get("capabilities", []),
            "rate_limit_tier": org.get("rate_limit_tier"),
        }

    def _request(self, path: str, headers: dict | None = None) -> tuple[bytes, str]:
        """GET `path` from inside the claude.ai tab. Returns the body and the Content-Type
        without parameters. A status outside 200-299 raises HTTPError with that status."""
        url = f"{BASE}{path}" if path.startswith("/") else path
        hdrs = json.dumps(headers or {})
        res = json.loads(self._evaluate(f"""(async () => {{
            const r = await fetch({json.dumps(url)}, {{ headers: {hdrs} }});
            const ct = r.headers.get('content-type') || '';
            if (!r.ok) return JSON.stringify({{ status: r.status, ct, text: (await r.text()).slice(0, 2000) }});
            const bytes = new Uint8Array(await r.arrayBuffer());
            let binary = '';
            const CH = 0x8000;
            for (let i = 0; i < bytes.length; i += CH) binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
            return JSON.stringify({{ status: r.status, ct, b64: btoa(binary) }});
        }})()"""))
        if "b64" not in res:
            raise HTTPError(res["status"], url, res.get("text") or "")
        return base64.b64decode(res["b64"]), res["ct"].split(";")[0].strip()

    def _get(self, path: str, headers: dict | None = None) -> bytes:
        return self._request(path, headers)[0]

    def _get_json(self, path: str, headers: dict | None = None):
        return json.loads(self._get(path, headers))

    def _post(self, path: str, body: dict | None = None, headers: dict | None = None) -> dict:
        """POST JSON via the browser context. Returns {'status': int, 'body': str}."""
        url = f"{BASE}{path}" if path.startswith("/") else path
        hdrs = json.dumps({**(headers or {}), "Content-Type": "application/json"})
        body_js = json.dumps(json.dumps(body or {}))
        res = self._evaluate(f"""(async () => {{
            const r = await fetch({json.dumps(url)}, {{ method: 'POST', headers: {hdrs}, body: {body_js} }});
            return JSON.stringify({{ status: r.status, body: await r.text() }});
        }})()""")
        return json.loads(res)

    # --- Conversations ---

    def list_conversations(self, limit=60):
        return self._get_json(
            f"/api/organizations/{self.org_id}/chat_conversations?limit={limit}"
        )

    def get_conversation(self, uuid: str, full=True):
        params = "?tree=True&rendering_mode=messages&render_all_tools=true" if full else ""
        return self._get_json(
            f"/api/organizations/{self.org_id}/chat_conversations/{uuid}{params}"
        )

    # --- Code-web sessions ---

    def _ccr(self):
        """Headers for /v1/sessions and /v1/code/sessions (see CCR_HEADERS)."""
        return self._ccr_headers

    def list_sessions(self):
        return self._get_json("/v1/sessions", self._ccr()).get("data", [])

    def get_session(self, session_id: str):
        return self._get_json(f"/v1/sessions/{session_id}", self._ccr())

    def get_session_events(self, session_id: str, limit=1000, after_id: str | None = None):
        """One page of /v1/sessions/{id}/events, oldest first: {data, first_id, has_more,
        last_id}; pass last_id as after_id for the next page. For a Code session these are the
        events code_session_events returns, each as its bare payload with created_at, without
        the sequence_num, event_type, source and received_at that session_transcripts.py
        needs."""
        params = f"?limit={limit}"
        if after_id:
            params += f"&after_id={urllib.parse.quote(after_id)}"
        return self._get_json(f"/v1/sessions/{session_id}/events{params}", self._ccr())

    def conversation_session(self, conversation_uuid: str) -> dict | None:
        """The Claude Code session that runs a claude.ai conversation's tools, or None. The
        server tags that session bard-conversation:<conversation uuid>."""
        tag = urllib.parse.quote(f"bard-conversation:{conversation_uuid}", safe="")
        q = f"tags={tag}&statuses=active&statuses=paused&statuses=failed&statuses=archived&limit=10"
        data = self._get_json(f"/v1/code/sessions?{q}", self._ccr()).get("data", [])
        return data[0] if data else None

    def code_session_events(self, session_id: str, cursor: str | None = None, limit=500) -> dict:
        """One page of /v1/code/sessions/{id}/events, newest first: {data, next_cursor,
        resume_cursor}. Pass next_cursor back to get the page before it; an empty next_cursor
        ends the stream.

        Each event is {event_id, event_type, sequence_num, created_at, source, payload}, and an
        event a client sent also has received_at. The stream records what the session's worker
        and its clients sent: the main thread's and the subagents' (marked agent_id) user and
        assistant messages, system events, results, and control requests and responses. It is
        not the transcript Claude Code writes in the container: the server numbers events as
        they arrive, the worker sends some lines in batches, and many transcript lines have no
        event (session_transcripts.py describes both). Thinking blocks hold their signatures,
        and as text the block's summary titles followed by "…"."""
        q = f"?limit={limit}" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
        return self._get_json(f"/v1/code/sessions/{session_id}/events{q}", self._ccr())

    def code_session_teleport_events(self, session_id: str, cursor: str | None = None, limit=1000,
                                     subagents=False, session_agent_id: str | None = None) -> dict:
        """One page of /v1/code/sessions/{id}/teleport-events, oldest first: {data,
        next_cursor}. Pass next_cursor back for the next page; a missing next_cursor ends it.

        Each row is {created_at, event_id, event_type, is_compaction, payload}, and payload is a
        transcript line as Claude Code wrote it in the session's container, with its own
        parentUuid. Without options the rows are the main transcript from its last compaction
        on: the lines that compaction preserved, the boundary (is_compaction true) and every
        later line. subagents=True returns the subagents' transcripts instead, sorted by agent
        and with session_agent_id on each row: an agent that never compacted from its prompt
        line, one that compacted from its last compaction on. session_agent_id returns one
        agent's rows. Asked through this client for from_first_event=true, the server returned
        the same rows; Claude Code's own client sends that option with its sign-in token, and
        whether the server returns earlier lines to it was not checked."""
        q = {"limit": limit}
        if cursor:
            q["cursor"] = cursor
        if subagents:
            q["subagents"] = "true"
        if session_agent_id:
            q["session_agent_id"] = session_agent_id
        return self._get_json(f"/v1/code/sessions/{session_id}/teleport-events?{urllib.parse.urlencode(q)}",
                              self._ccr())

    def session_file(self, session_id: str, path: str) -> bytes:
        """A file synced from a Code session's environment, readable while the session is
        disconnected. The server accepts only paths under /mnt/user-data/outputs,
        /mnt/user-data/working and /mnt/project-files (400 otherwise), and returns 404 when it
        has not synced the path."""
        q = urllib.parse.urlencode({"path": path})
        return self._get(f"/v1/code/sessions/{session_id}/file?{q}", self._ccr())

    # --- Files ---

    def find_files(self, conversation_uuid: str, convo: dict | None = None) -> list[FileRef]:
        """list_files for a conversation. Pass `convo` (the result of get_conversation) to use
        it instead of fetching the tree again."""
        return list_files(convo if convo is not None else self.get_conversation(conversation_uuid),
                          conversation_uuid)

    def _file_url(self, endpoint: str, file_uuid: str = "", conversation_uuid: str = "",
                  path: str = "") -> str:
        """The URL of one of FILE_ENDPOINTS for a file uuid, or for a sandbox path of a
        conversation."""
        conv = f"/api/organizations/{self.org_id}/conversations/{conversation_uuid}"
        return {
            "files/contents": f"/api/organizations/{self.org_id}/files/{file_uuid}/contents",
            "files/preview": f"/api/{self.org_id}/files/{file_uuid}/preview",
            "wiggle/download-file": f"{conv}/wiggle/download-file?path={urllib.parse.quote(path, safe='')}",
            "wiggle/download-files": f"{conv}/wiggle/download-files?paths={urllib.parse.quote(path)}",
        }[endpoint]

    def _fetch(self, endpoint: str, **where) -> Download:
        data, media_type = self._request(self._file_url(endpoint, **where))
        return Download(data, endpoint, media_type or image_type(data)[0])

    def file_contents(self, file_uuid: str) -> bytes:
        """The original bytes of a file claude.ai stores under a file uuid: uploads, pasted
        images, images inside tool results, SendUserFile deliveries and assistant message
        files. claude.ai's own download button uses this endpoint for Files API files."""
        return self._fetch("files/contents", file_uuid=file_uuid).data

    def file_preview(self, file_uuid: str) -> bytes:
        """The re-encoding claude.ai shows in the page: a smaller WebP for an image. It returns
        404 for Files API files, and for uploads once the asset store has deleted them."""
        return self._fetch("files/preview", file_uuid=file_uuid).data

    def vm_file(self, conversation_uuid: str, path: str) -> bytes:
        """One file from the conversation's claude.ai sandbox VM, by absolute path. A
        conversation whose tools ran as Claude Code runs them in a Code session instead of a
        sandbox VM, and for it this returns 404."""
        return self._fetch("wiggle/download-file", conversation_uuid=conversation_uuid, path=path).data

    def fetch_file(self, ref: FileRef) -> Download:
        """The bytes of a file and the endpoint they came from.

        A present_files output comes from wiggle/download-files, a zip that is unpacked when
        it holds one file; the media type is then guessed from the file name. Every other
        kind comes from files/contents. When that returns 404, an image (pasted, attached or
        in a tool result) falls back to files/preview, which is a smaller WebP, and an upload
        falls back to files/preview and then to the copy on the sandbox VM under
        /mnt/user-data/uploads, which stays there after the asset store has deleted the
        upload. claude.ai stores an upload on the VM with spaces in its name replaced by
        underscores, so both spellings are tried."""
        if ref.kind == "wiggle":
            d = self._fetch("wiggle/download-files", conversation_uuid=ref.conversation_uuid, path=ref.path)
            zf = zipfile.ZipFile(io.BytesIO(d.data))
            names = zf.namelist()
            if len(names) != 1:
                return d
            return Download(zf.read(names[0]), d.endpoint,
                            mimetypes.guess_type(names[0])[0] or "application/octet-stream")
        try:
            return self._fetch("files/contents", file_uuid=ref.key)
        except HTTPError as e:
            if e.status != 404 or ref.kind not in ("upload", "image", "tool_image"):
                raise
            tried = [str(e)]
        try:
            return self._fetch("files/preview", file_uuid=ref.key)
        except HTTPError as e:
            if e.status != 404 or ref.kind != "upload":
                raise
            tried.append(str(e))
        for nm in dict.fromkeys(n for n in (ref.name, (ref.name or "").replace(" ", "_")) if n):
            try:
                return self._fetch("wiggle/download-file", conversation_uuid=ref.conversation_uuid,
                                   path=f"/mnt/user-data/uploads/{nm}")
            except HTTPError as e:
                tried.append(str(e))
        raise RuntimeError(f"upload {ref.name!r} could not be read: " + " | ".join(t[:300] for t in tried))

    def download_file(self, ref: FileRef) -> bytes:
        return self.fetch_file(ref).data

    def download_file_to(self, ref: FileRef, dest) -> Path:
        """Write the file to `dest`. The bytes go to a temporary file first, so `dest` holds
        either the whole file or what it held before."""
        dest = Path(dest)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(self.download_file(ref))
        tmp.replace(dest)
        return dest

    # --- Account data export ---

    def trigger_export(self, start_date=None, end_date=None, skip_file_content=True) -> str:
        """Start an account data export. start/end are 'YYYY-MM-DD' (or full ISO); omit
        both to export everything. A date-only end_date is made inclusive of the whole end
        day (+1 day); a full-ISO end_date is sent verbatim. Returns a one-time `nonce`.
        Endpoint: POST /api/organizations/{org}/export_data."""
        body: dict = {}
        if skip_file_content:
            body["skip_file_content"] = True
        if start_date:
            body["conversations_start_date"] = _to_iso(start_date)
        if end_date:
            body["conversations_end_date"] = _to_iso(end_date, end=True)
        r = self._post(f"/api/organizations/{self.org_id}/export_data", body)
        if r["status"] not in (200, 202):
            raise RuntimeError(f"export_data failed: HTTP {r['status']}: {r['body'][:300]}")
        try:
            nonce = json.loads(r["body"]).get("nonce")
        except Exception:
            nonce = None
        if not nonce:
            raise RuntimeError(f"export_data: no nonce in HTTP {r['status']}: {r['body'][:300]}")
        return nonce

    def export_signed_url(self, nonce: str) -> str | None:
        """POST for the signed download URL. Returns the GCS url, or None while the export is
        still being built (a status other than 200). A 200 uses up the nonce, and the server
        answers a used nonce with export_link_used, so a 200 without a URL raises instead of
        polling again. Endpoint: POST /api/organizations/{org}/export_signed_url/{nonce}."""
        r = self._post(f"/api/organizations/{self.org_id}/export_signed_url/{nonce}?include_files=true")
        st = r["status"]
        if st != 200:
            body = r.get("body") or ""
            if "export_link_used" in body:
                raise RuntimeError(f"export link already spent (nonce used): {body[:200]}")
            # polling will not turn a terminal failure into a success, so stop now instead of
            # spinning until poll_export's timeout.
            if st in (400, 401, 403) or st >= 500:
                raise RuntimeError(f"export_signed_url HTTP {st}: {body[:300]}")
            return None  # still processing (e.g. 404/202 while the export builds)
        try:
            url = _find_gcs_url(json.loads(r["body"]))
        except Exception:
            url = None
        if not url:
            raise RuntimeError(
                f"export ready (HTTP 200) but no download URL in body: {r['body'][:300]}")
        return url

    def poll_export(self, nonce: str, timeout=900, interval=5) -> str:
        """Poll export_signed_url until it returns the signed download url, and return it."""
        import time
        deadline = time.time() + timeout
        while time.time() < deadline:
            url = self.export_signed_url(nonce)
            if url:
                return url
            time.sleep(interval)
        raise TimeoutError(f"export {nonce} not ready within {timeout}s")

    @staticmethod
    def _download_url(signed_url: str, dest: Path, check=None, attempts=4, timeout=300) -> Path:
        """Download a signed GCS url, which needs no cookies, to `dest` with plain urllib.

        The bytes go to `<dest>.part`, which is renamed to `dest` only when the whole body has
        arrived: as many bytes as Content-Length or Content-Range says, when the server sends
        one, and accepted by `check(path)` when that is given. A failed attempt is retried with
        the same url, asking for the missing bytes with a Range header; a server that answers
        200 instead of 206 sends the whole body again. A body of the announced size that
        fails `check` is not retried, since the url would send the same bytes again; one whose
        size was not announced is downloaded again from the start. A 4xx answer other than
        408, 416 or 429 ends the retries, since the url itself was refused. When the download
        fails, the error is raised and `<dest>.part` stays for inspection."""
        import shutil, time, http.client
        if not signed_url.startswith(_DOWNLOAD_URL_PREFIXES):
            raise ValueError(f"refusing a download url that is not https: {signed_url[:80]}")
        dest = Path(dest)
        tmp = dest.with_name(dest.name + ".part")
        tmp.unlink(missing_ok=True)
        last, restart = None, False
        for attempt in range(1, attempts + 1):
            if restart:
                tmp.unlink(missing_ok=True)
                restart = False
            have = tmp.stat().st_size if tmp.exists() else 0
            req = urllib.request.Request(signed_url, headers={"Range": f"bytes={have}-"} if have else {})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    total = None
                    if r.status == 206:
                        whole = r.headers.get("Content-Range", "").rsplit("/", 1)[-1]
                        total = int(whole) if whole.isdigit() else None
                    else:
                        have = 0                      # a 200 is the whole body, from the start
                        if r.headers.get("Content-Length"):
                            total = int(r.headers["Content-Length"])
                    with open(tmp, "ab" if have else "wb") as f:
                        shutil.copyfileobj(r, f)
                size = tmp.stat().st_size
                if total is not None and size != total:
                    raise IOError(f"received {size} of {total} bytes")
                if check is not None and not check(tmp):
                    last = IOError(f"the {size} bytes received failed the check of {dest.name}")
                    if total is not None:
                        break
                    restart = True
                    raise last
                tmp.replace(dest)
                return dest
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 416:
                    restart = True                    # the range no longer fits: start again
                elif 400 <= e.code < 500 and e.code not in (408, 429):
                    break
            except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
                last = e
            if attempt < attempts:
                time.sleep(min(2 ** attempt, 30))
        raise RuntimeError(f"download of {dest.name} failed after {attempt} attempt(s): {last}")

    def download_export(self, signed_url: str, dest_dir) -> list[Path]:
        """Download an export into `dest_dir` and return the paths written.

        The url export_signed_url returns for an export's nonce leads to a JSON part list,
        saved as export-manifest.json: {"instructions", "data_files": [{"category",
        "filename", "export_url": "https://claude.ai/export/{org}/download/{part_nonce}"},
        ...]}. Each export_url is a claude.ai page; the page posts its part nonce to the same
        export_signed_url endpoint and downloads the GCS zip it gets back, and this does the
        same. The conversations part holds conversations.json.

        The part list's instructions say each link expires 24 hours after it is created and
        may stop working before then once it has been used. So each part nonce is posted
        once, and a failed download is retried only with the signed url that post returned
        (_download_url). Whether a signed url accepts a second GET could not be checked
        without starting an export. A part whose file is already in `dest_dir` as a readable
        zip is skipped, so its nonce is not posted again. Every part is attempted; when any
        fails, ExportIncomplete is raised after the others, listing each failed part with its
        export_url, the signed url if one was obtained, and the error.

        A url that leads straight to a zip is saved as export.zip. Any other response is
        saved as export-response.bin and refused with ValueError."""
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        first = self._download_url(signed_url, dest_dir / "export-response")
        if zipfile.is_zipfile(first):
            return [first.replace(dest_dir / "export.zip")]
        try:
            man = json.loads(first.read_bytes())
        except (UnicodeDecodeError, ValueError):
            man = None
        if not (isinstance(man, dict) and isinstance(man.get("data_files"), list)):
            kept = first.replace(dest_dir / "export-response.bin")
            raise ValueError(f"the export url returned neither a zip nor a part list; kept as {kept}")
        paths = [first.replace(dest_dir / "export-manifest.json")]
        failed = {}
        for part in man["data_files"]:
            part_nonce = part["export_url"].rstrip("/").rsplit("/", 1)[-1]
            name = Path(part.get("filename") or f"{part_nonce}.zip").name
            dest = dest_dir / name
            if zipfile.is_zipfile(dest):
                paths.append(dest)
                continue
            url = None
            try:
                url = self.poll_export(part_nonce, timeout=300)
                paths.append(self._download_url(url, dest, check=zipfile.is_zipfile))
            except Exception as e:
                failed[name] = {"export_url": part["export_url"], "signed_url": url, "error": str(e)}
        if failed:
            raise ExportIncomplete(paths, failed)
        return paths

    def export_account(self, dest_dir, start_date=None, end_date=None, skip_files=True,
                       timeout=900) -> list[Path]:
        """Trigger an export, wait for its signed url and download every part into `dest_dir`
        (download_export). The trigger and the polling run in the claude.ai tab; the downloads
        use plain urllib. The conversations part holds conversations.json, whose thinking
        blocks include their signatures, except in a conversation whose tools ran as Claude
        Code: there they are empty and unsigned, and the Code session's events hold the
        signatures."""
        nonce = self.trigger_export(start_date, end_date, skip_file_content=skip_files)
        return self.download_export(self.poll_export(nonce, timeout=timeout), dest_dir)


# --- Session key acquisition ---

def acquire_session_key(save_to: str = "~/claude_desktop_login") -> str:
    """Try all available sources. Saves to file for future use."""
    save_path = Path(save_to).expanduser()

    for loader in (_load_from_file, _load_from_desktop, _load_from_firefox, _load_from_chrome_cdp):
        try:
            key = loader()
            if key:
                # create/tighten to 0600 BEFORE writing the secret (no world-readable window)
                save_path.touch(mode=0o600, exist_ok=True)
                save_path.chmod(0o600)
                save_path.write_text(f"sessionKey={key}\n")
                return key
        except Exception:
            continue

    raise RuntimeError(
        "Could not find sessionKey. Extract manually:\n"
        "  1. Open https://claude.ai in Chrome\n"
        "  2. DevTools > Application > Cookies > claude.ai\n"
        "  3. Copy 'sessionKey' value\n"
        f"  4. echo 'sessionKey=<value>' > {save_path}"
    )


def _load_from_file() -> str | None:
    p = Path("~/claude_desktop_login").expanduser()
    if not p.exists():
        return None
    for line in p.read_text().splitlines():
        if line.startswith("sessionKey="):
            return line.split("=", 1)[1]
    return None


def _load_from_desktop() -> str | None:
    import sqlite3
    db = Path("~/.config/Claude/Cookies").expanduser()
    if not db.exists():
        return None
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT value FROM cookies WHERE host_key='.claude.ai' AND name='sessionKey'"
    ).fetchone()
    conn.close()
    return row[0] if row and row[0] else None


def _load_from_firefox() -> str | None:
    import sqlite3, glob
    for db_path in glob.glob(str(Path("~/.mozilla/firefox/*/cookies.sqlite").expanduser())):
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            row = conn.execute(
                "SELECT value FROM moz_cookies WHERE host='.claude.ai' AND name='sessionKey'"
            ).fetchone()
            conn.close()
            if row and row[0]:
                return row[0]
        except Exception:
            continue
    return None


def _load_from_chrome_cdp() -> str | None:
    """Extract from running Chrome via CDP. Requires websocket-client."""
    import websocket

    port_file = Path("~/.config/google-chrome/DevToolsActivePort").expanduser()
    if not port_file.exists():
        return None

    lines = port_file.read_text().strip().split("\n")
    ws = websocket.create_connection(
        f"ws://127.0.0.1:{lines[0]}{lines[1]}", suppress_origin=True
    )

    def call(mid, method, params=None, **kw):
        ws.send(json.dumps({"id": mid, "method": method, "params": params or {}, **kw}))
        for _ in range(20):
            m = json.loads(ws.recv())
            if m.get("id") == mid:
                return m
        return {}

    targets = call(1, "Target.getTargets").get("result", {}).get("targetInfos", [])
    target = next((t for t in targets if "claude.ai" in t.get("url", "") and t["type"] == "page"), None)
    if not target:
        ws.close()
        return None

    sid = call(2, "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})
    session_id = sid.get("result", {}).get("sessionId")
    if not session_id:
        ws.close()
        return None

    call(3, "Network.enable", sessionId=session_id)
    cookies_resp = call(4, "Network.getCookies", {"urls": ["https://claude.ai"]}, sessionId=session_id)
    ws.close()

    cookies = cookies_resp.get("result", {}).get("cookies", [])
    sk = next((c["value"] for c in cookies if c["name"] == "sessionKey"), None)
    return sk
