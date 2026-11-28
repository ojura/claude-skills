"""
Claude.ai web session client.

Fetches conversations, files (user-uploaded and sandbox-generated), Claude
Code-web (epitaxy) sessions, and triggers account data exports (the only surface
that preserves thinking-block signatures).

By DEFAULT it drives the user's real logged-in Chrome via the cdp-daemon
(127.0.0.1:7799, see the cdp-daemon skill): no Cloudflare friction, no
session_key needed. Pass backend='patchright' for the headless fallback, which
launches its own browser and needs a session_key (Cloudflare-prone).
"""

import json
import urllib.parse
import urllib.request
import urllib.error
import zipfile
import io
import base64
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

    def _get(self, path: str, headers: dict | None = None) -> bytes:
        url = f"{BASE}{path}" if path.startswith("/") else path
        hdrs = json.dumps(headers or {})
        b64 = self._evaluate(f"""(async () => {{
            const r = await fetch({json.dumps(url)}, {{ headers: {hdrs} }});
            if (!r.ok) throw new Error('HTTP ' + r.status + ': ' + (await r.text()).slice(0,500));
            const buf = await r.arrayBuffer();
            const bytes = new Uint8Array(buf);
            let binary = '';
            const CH = 0x8000;
            for (let i = 0; i < bytes.length; i += CH) binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
            return btoa(binary);
        }})()""")
        return base64.b64decode(b64)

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
        params = f"?limit={limit}"
        if after_id:
            params += f"&after_id={urllib.parse.quote(after_id)}"
        return self._get_json(f"/v1/sessions/{session_id}/events{params}", self._ccr())

    def conversation_session(self, conversation_uuid: str) -> dict | None:
        """The Claude Code session a claude.ai conversation's tools run in, or None. The
        session is tagged bard-conversation:<conversation uuid>."""
        tag = urllib.parse.quote(f"bard-conversation:{conversation_uuid}", safe="")
        q = f"tags={tag}&statuses=active&statuses=paused&statuses=failed&statuses=archived&limit=10"
        data = self._get_json(f"/v1/code/sessions?{q}", self._ccr()).get("data", [])
        return data[0] if data else None

    def code_session_events(self, session_id: str, cursor: str | None = None, limit=500) -> dict:
        """One page of /v1/code/sessions/{id}/events, newest first: {data, next_cursor}.
        Pass next_cursor back to get the page before it; an empty next_cursor ends the
        stream. This stream holds the session's transcript: user, assistant, tool results,
        subagent (marked agent_id) and system events. Its thinking blocks carry signatures,
        and as text the block's summary titles followed by "…". It is a different stream from
        get_session_events, which returns environment logs."""
        q = f"?limit={limit}" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
        return self._get_json(f"/v1/code/sessions/{session_id}/events{q}", self._ccr())

    def session_file(self, session_id: str, path: str) -> bytes:
        """A file synced from a Code session's environment, readable while the session is
        disconnected. The server accepts only paths under /mnt/user-data/outputs,
        /mnt/user-data/working and /mnt/project-files (400 otherwise) and returns 404 for a
        path it holds no synced copy of."""
        q = urllib.parse.urlencode({"path": path})
        return self._get(f"/v1/code/sessions/{session_id}/file?{q}", self._ccr())

    # --- Files ---

    def find_files(self, conversation_uuid: str, convo: dict | None = None) -> list[FileRef]:
        """List the files in a conversation, on every branch of its tree. Pass `convo` (the
        result of get_conversation) to skip fetching it again."""
        convo = convo or self.get_conversation(conversation_uuid)
        files: list[FileRef] = []
        seen = set()

        for msg in convo.get("chat_messages", []):
            msg_uuid = msg.get("uuid", "")
            created = msg.get("created_at", "")

            for f in msg.get("files", []):
                # Live conversations tag each entry with file_kind blob, document or image. The
                # export's files[] holds only {file_uuid, file_name}, so a kind-less entry counts
                # as an upload.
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

            for block in msg.get("content", []):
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
                if block.get("type") == "tool_result" and block.get("name") == "present_files":
                    for resource in block.get("content", []):
                        if resource.get("type") != "local_resource":
                            continue
                        fpath = resource.get("file_path", "")
                        if ("wiggle", fpath) in seen:
                            continue
                        seen.add(("wiggle", fpath))
                        files.append(FileRef(
                            name=resource.get("name", ""),
                            path=fpath,
                            kind="wiggle",
                            conversation_uuid=conversation_uuid,
                            message_uuid=msg_uuid,
                        ))

        return files

    def file_contents(self, file_uuid: str) -> bytes:
        """The original bytes of a file claude.ai stores under a file uuid: uploads, pasted
        images, images inside tool results, SendUserFile deliveries and assistant message
        files. This is the endpoint claude.ai's own download button uses for Files API files.
        /api/{org}/files/{uuid}/preview differs: it returns 404 for Files API files and a
        smaller WebP re-encoding of an image."""
        return self._get(f"/api/organizations/{self.org_id}/files/{file_uuid}/contents")

    def download_file(self, ref: FileRef) -> bytes:
        if ref.kind == "wiggle":
            path_param = urllib.parse.quote(ref.path)
            zip_bytes = self._get(
                f"/api/organizations/{self.org_id}/conversations/"
                f"{ref.conversation_uuid}/wiggle/download-files?paths={path_param}"
            )
            zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
            names = zf.namelist()
            return zf.read(names[0]) if len(names) == 1 else zip_bytes
        try:
            return self.file_contents(ref.file_uuid or ref.path)
        except Exception as e:
            if "404" not in str(e) or ref.kind not in ("upload", "image"):
                raise
        # An upload or image that /contents does not have: try the asset store's preview (for an
        # image that is a smaller WebP), then, for an upload, the live VM mount, which keeps
        # uploads after the asset store has deleted them (claude.ai sanitizes the on-mount
        # filename, spaces -> underscores).
        try:
            return self._get(f"/api/{self.org_id}/files/{ref.file_uuid or ref.path}/preview")
        except Exception as e:
            if "404" not in str(e) or ref.kind != "upload":
                raise
        last = None
        for nm in dict.fromkeys(n for n in (ref.name, (ref.name or "").replace(" ", "_")) if n):
            p = urllib.parse.quote(f"/mnt/user-data/uploads/{nm}", safe="")
            try:
                return self._get(
                    f"/api/organizations/{self.org_id}/conversations/"
                    f"{ref.conversation_uuid}/wiggle/download-file?path={p}"
                )
            except Exception as e:
                last = e
        raise RuntimeError(f"upload {ref.name!r}: preview 404 and mount fallback failed: {last}")

    def download_file_to(self, ref: FileRef, dest) -> Path:
        dest = Path(dest)
        dest.write_bytes(self.download_file(ref))
        return dest

    # --- Account data export (the ONLY surface that carries thinking signatures) ---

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
        """POST for the signed download URL. Returns the GCS url, or None if not ready
        yet (non-200). A 200 is the SINGLE-USE success that consumes the link, so it is
        terminal: a 200 carrying no URL raises (never re-poll a consumed link).
        Endpoint: POST /api/organizations/{org}/export_signed_url/{nonce}."""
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
        """Poll export_signed_url until ready; returns the single-use download url."""
        import time
        deadline = time.time() + timeout
        while time.time() < deadline:
            url = self.export_signed_url(nonce)
            if url:
                return url
            time.sleep(interval)
        raise TimeoutError(f"export {nonce} not ready within {timeout}s")

    @staticmethod
    def _download_url(signed_url: str, dest: Path) -> Path:
        """Stream a signed GCS url (public, no auth/Cloudflare) to disk with plain urllib."""
        import shutil
        if not signed_url.startswith("https://"):
            raise ValueError(f"refusing non-https download url: {signed_url[:80]}")
        with urllib.request.urlopen(signed_url, timeout=300) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        return dest

    def download_export(self, signed_url: str, dest_dir) -> list[Path]:
        """Download an export into `dest_dir` and return the paths written.

        The url export_signed_url returns for an export's nonce leads to a JSON part list,
        saved as export-manifest.json: {"data_files": [{"category", "filename",
        "export_url": "https://claude.ai/export/{org}/download/{part_nonce}"}, ...]}. Each
        export_url is a claude.ai page; the page posts its part nonce to the same
        export_signed_url endpoint and downloads the GCS zip it gets back, and this does the
        same. The conversations part holds conversations.json. A url that leads straight to
        a zip is saved as export.zip."""
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        first = self._download_url(signed_url, dest_dir / "export-download.tmp")
        with open(first, "rb") as fh:
            is_zip = fh.read(2) == b"PK"         # a zip can be large; parse only the part list
        man = None
        if not is_zip:
            try:
                man = json.loads(first.read_bytes())
            except (UnicodeDecodeError, ValueError):
                pass
        if not (isinstance(man, dict) and isinstance(man.get("data_files"), list)):
            return [first.rename(dest_dir / "export.zip")]
        paths = [first.rename(dest_dir / "export-manifest.json")]
        for part in man["data_files"]:
            part_nonce = part["export_url"].rstrip("/").rsplit("/", 1)[-1]
            name = Path(part.get("filename") or f"{part_nonce}.zip").name
            paths.append(self._download_url(self.poll_export(part_nonce, timeout=300), dest_dir / name))
        return paths

    def export_account(self, dest_dir, start_date=None, end_date=None, skip_files=True,
                       timeout=900) -> list[Path]:
        """Scriptable end-to-end: trigger -> poll signed url -> download every part into
        `dest_dir` (trigger/poll run in the real tab under CDP; only the downloads are
        browserless). conversations.json carries thinking-block signatures (export-only)."""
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
