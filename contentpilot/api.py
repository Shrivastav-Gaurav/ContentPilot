"""ContentPilot API + Android share target. Runs next to Streamlit (uvicorn, localhost only);
`tailscale serve` puts both on one private HTTPS host.

    uvicorn contentpilot.api:app --host 127.0.0.1 --port 8601

Routes
    POST /api/ingest     {"urls": [...], "intent": "..."}  header X-Ingest-Token  -> per-URL result
    GET  /api/health     ok + DB row counts
    GET  /share          Android Web Share Target page (?url=&text=&title=)
    POST /share          the page's Add button (same-origin, from a tailnet user): saves, sorts, shows the confirmation
    POST /share/knowledge  Add to Knowledge now: step=suggest (topic chips), step=confirm (add_to_knowledge)
    GET/POST /share/paste  paste the text of a post that could not be fetched (login wall)
    GET  /manifest.json  installable web app with share_target -> /share
    GET  /sw.js          minimal service worker
    GET  /pwa/<icon>.png app icons
"""
import html
import re
import secrets
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from contentpilot import config
from contentpilot.copilot import service

load_dotenv()

WEB_DIR = Path(__file__).parent / "web"
ICONS = {"icon-192.png", "icon-512.png", "icon-maskable-512.png"}
_MOUNTED = ("/api", "/share", "/manifest.json", "/sw.js", "/pwa")
_URL_RE = re.compile(r"https://[^\s<>\"']+")

app = FastAPI(title="ContentPilot", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def _undo_doubled_mount(request: Request, call_next):
    """If a proxy forwards /api/ingest as /api/api/ingest (mount point not stripped), undo it."""
    path = request.scope["path"]
    for prefix in _MOUNTED:
        if path.startswith(prefix + prefix):
            request.scope["path"] = path[len(prefix):]
            break
    return await call_next(request)


# --- /api ----------------------------------------------------------------------------------

class IngestBody(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=service.INGEST_MAX_URLS)
    intent: str | None = Field(default=None, max_length=500)


def require_token(x_ingest_token: str | None = Header(default=None)) -> None:
    expected = config.ingest_token()
    if not expected:
        raise HTTPException(503, "INGEST_TOKEN is not set on the server")
    if not x_ingest_token or not secrets.compare_digest(x_ingest_token.encode(), expected.encode()):
        raise HTTPException(401, "missing or wrong X-Ingest-Token")


@app.post("/api/ingest", dependencies=[Depends(require_token)])
def ingest(body: IngestBody) -> dict:
    with service.transaction() as conn:
        results = service.ingest_urls(conn, body.urls, body.intent)
    return {"counts": dict(Counter(r["status"] for r in results)), "results": results}


@app.get("/api/health")
def health() -> JSONResponse:
    from contentpilot import backup, db, storage
    from contentpilot.copilot import spend
    try:
        with service.transaction() as conn:
            counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("sources", "post_state", "actions", "outputs", "prep_notes", "embeddings")}
            counts["open"] = conn.execute("SELECT COUNT(*) FROM post_state WHERE status = 'open'").fetchone()[0]
            body = {"ok": True, "db": counts, "spent_today_usd": round(spend.spent_today(conn), 4),
                    "daily_cap_usd": spend.get_daily_cap(conn), "chroma": storage.chroma_available(),
                    "ingest_token_set": config.ingest_token() is not None, "share_target": True,
                    "free_disk_gb": backup.free_gb(db._DB_PATH), "low_disk": backup.low_disk(db._DB_PATH)}
        return JSONResponse(body)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=500)


# --- installable web app ------------------------------------------------------------------------

@app.get("/manifest.json")
def manifest() -> JSONResponse:
    icons = [{"src": "/pwa/icon-192.png", "sizes": "192x192", "type": "image/png"},
             {"src": "/pwa/icon-512.png", "sizes": "512x512", "type": "image/png"},
             {"src": "/pwa/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]
    body = {
        "name": "ContentPilot",
        "short_name": "ContentPilot",
        "description": "Save posts to your ContentPilot Inbox.",
        "id": "/",
        "start_url": config.pwa_start_url(),
        "scope": "/",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#0f766e",
        "icons": icons,
        "share_target": {"action": "/share", "method": "GET",
                         "params": {"title": "title", "text": "text", "url": "url"}},
    }
    return JSONResponse(body, media_type="application/manifest+json")


_SW = """// ContentPilot service worker: makes the app installable. Network first, no caching of data.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (event) => {
  if (event.request.mode !== 'navigate') return;   // let everything else go straight to the network
  event.respondWith(fetch(event.request).catch(() => new Response(
    '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<body style="font:18px system-ui;padding:24px">ContentPilot is offline. ' +
    'Check that Tailscale is connected, then try again.</body>',
    {headers: {'Content-Type': 'text/html; charset=utf-8'}})));
});
"""


@app.get("/sw.js")
def service_worker() -> Response:
    return Response(_SW, media_type="text/javascript",
                    headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@app.get("/pwa/{name}")
def pwa_icon(name: str) -> FileResponse:
    if name not in ICONS:
        raise HTTPException(404)
    return FileResponse(WEB_DIR / name, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


# --- share target page -----------------------------------------------------------------------------
# Plain HTML forms, no JavaScript framework. Every button is at least 56px high; topic chips are 48px.

def first_link(url: str | None, text: str | None) -> str:
    """The link to save: `url` if given, else the first https:// link in `text` (LinkedIn puts it there)."""
    url = (url or "").strip()
    if url.startswith(("https://", "http://")):
        return url
    match = _URL_RE.search(text or "")
    return match.group(0).rstrip(".,;:!?)]}»”'\"") if match else ""


_CSS = """
:root { --bg:#ffffff; --fg:#111827; --muted:#6b7280; --card:#f3f4f6; --accent:#0f766e; --accent-fg:#ffffff;
        --ok:#065f46; --ok-bg:#d1fae5; --warn:#92400e; --warn-bg:#fef3c7; --err:#991b1b; --err-bg:#fee2e2; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0b1120; --fg:#e5e7eb; --muted:#9ca3af; --card:#1f2937; --accent:#14b8a6; --accent-fg:#042f2e;
          --ok:#a7f3d0; --ok-bg:#064e3b; --warn:#fde68a; --warn-bg:#78350f; --err:#fecaca; --err-bg:#7f1d1d; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:18px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
main { max-width:560px; margin:0 auto; padding:20px 16px 40px; }
h1 { font-size:24px; margin:4px 0 16px; }
.card { background:var(--card); border-radius:14px; padding:14px 16px; margin:0 0 16px; overflow-wrap:anywhere; }
.muted { color:var(--muted); font-size:15px; }
label { display:block; font-weight:600; margin:0 0 8px; }
textarea, input[type=url] { width:100%; font:inherit; padding:14px; border-radius:12px; border:1px solid var(--muted);
        background:var(--bg); color:var(--fg); }
textarea { min-height:96px; resize:vertical; }
textarea.tall { min-height:240px; }
.btn { display:block; width:100%; min-height:56px; margin:16px 0 0; border:0; border-radius:14px; font:inherit;
       font-weight:700; text-align:center; line-height:56px; text-decoration:none; cursor:pointer;
       background:var(--accent); color:var(--accent-fg); }
.btn.secondary { background:var(--card); color:var(--fg); }
.btn[disabled] { opacity:.6; }
form { margin:0; }
.status { border-radius:14px; padding:14px 16px; margin:0 0 16px; font-weight:600; }
.ok { background:var(--ok-bg); color:var(--ok); } .warn { background:var(--warn-bg); color:var(--warn); }
.err { background:var(--err-bg); color:var(--err); }
.chips { display:flex; flex-wrap:wrap; gap:10px; margin:8px 0 4px; }
.chips input { position:absolute; opacity:0; width:1px; height:1px; }
.chip { display:inline-flex; align-items:center; min-height:48px; padding:0 18px; border-radius:24px; margin:0; font-weight:600;
        border:2px solid var(--muted); background:var(--bg); cursor:pointer; }
.chips input:checked + .chip { background:var(--accent); color:var(--accent-fg); border-color:var(--accent); }
.chips input:focus-visible + .chip { outline:3px solid var(--fg); outline-offset:2px; }
"""


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0f766e">
<link rel="manifest" href="/manifest.json"><link rel="icon" href="/pwa/icon-192.png">
<title>{html.escape(title)}</title><style>{_CSS}</style></head>
<body><main>{body}</main>
<script>if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js', {{scope: '/'}}).catch(() => {{}});</script>
</body></html>""")


def _intent_field() -> str:
    return ("<label for='intent' style='margin-top:16px'>What do you want from it? <span class='muted'>(optional)</span>"
            "</label><textarea id='intent' name='intent' maxlength='500' "
            "placeholder='e.g. apply if it is a senior TPM role'></textarea>")


_BUSY_JS = ("<script>function busy(f){var b=f.querySelector('button');b.disabled=true;"
            "b.textContent='Working… (a few seconds)';}</script>")


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if not origin:
        return False
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").lower()
    return urlparse(origin).netloc.lower() == host


def _authorize_share(request: Request, x_ingest_token: str | None) -> None:
    """Every write from the share pages: the ingest token, or a same-origin request from a tailnet user."""
    token_ok = bool(config.ingest_token() and x_ingest_token
                    and secrets.compare_digest(x_ingest_token.encode(), config.ingest_token().encode()))
    if not token_ok:
        if not _same_origin(request):
            raise HTTPException(403, "cross-site request refused")
        if config.share_requires_tailscale_identity() and not request.headers.get("tailscale-user-login"):
            raise HTTPException(403, "open this page through your tailnet (tailscale serve)")


def _e(value) -> str:
    return html.escape(str(value or ""))


def _open_url(source_id: int | None, in_knowledge: bool = False) -> str:
    if in_knowledge:
        return "/Knowledge"
    base = config.inbox_url()
    return f"{base}{'&' if '?' in base else '?'}post={source_id}" if source_id else base


def _buttons(source_id: int | None, *, can_add: bool, in_knowledge: bool = False) -> str:
    """The three big buttons of the confirmation screen."""
    add = (f"<form method='post' action='/share/knowledge' onsubmit='busy(this)'>"
           f"<input type='hidden' name='id' value='{int(source_id)}'><input type='hidden' name='step' value='suggest'>"
           f"<button class='btn' type='submit'>Add to Knowledge now</button></form>") if can_add and source_id else ""
    return (f"{add}<a class='btn secondary' href='{_e(_open_url(source_id, in_knowledge))}'>Open in ContentPilot</a>"
            f"<a class='btn secondary' href='/share'>Share another</a>{_BUSY_JS}")


@app.get("/share", response_class=HTMLResponse)
def share_form(url: str | None = None, text: str | None = None, title: str | None = None) -> HTMLResponse:
    link = first_link(url, text)
    if not link:
        body = (f"<h1>ContentPilot</h1>"
                f"<div class='card'>Share a post to <b>ContentPilot</b> from LinkedIn or Chrome, "
                f"or paste a link here.</div>"
                f"<form method='post' action='/share' onsubmit='busy(this)'>"
                f"<label for='url'>Link</label><input id='url' name='url' type='url' required placeholder='https://'>"
                f"{_intent_field()}<button class='btn' type='submit'>Add</button></form>"
                f"<a class='btn secondary' href='{_e(config.inbox_url())}'>Open Inbox</a>"
                f"<p class='muted'>To get ContentPilot in your Share menu: Chrome menu ⋮ → <b>Install app</b> "
                f"(or <b>Add to Home screen</b>).</p>{_BUSY_JS}")
        return _page("ContentPilot", body)
    shown_title = (title or "").strip()
    body = (f"<h1>Add to ContentPilot</h1>"
            f"<div class='card'>{('<b>' + html.escape(shown_title) + '</b><br>') if shown_title else ''}"
            f"<span class='muted'>{html.escape(link)}</span></div>"
            f"<form method='post' action='/share' onsubmit='busy(this)'>"
            f"<input type='hidden' name='url' value='{html.escape(link, quote=True)}'>"
            f"<input type='hidden' name='title' value='{html.escape(shown_title[:300], quote=True)}'>"
            f"{_intent_field()}<button class='btn' type='submit'>Add</button></form>"
            f"<a class='btn secondary' href='{_e(config.inbox_url())}'>Open Inbox</a>{_BUSY_JS}")
    return _page("Add to ContentPilot", body)


def _added_page(conn, source_id: int, res: dict | None = None) -> HTMLResponse:
    """Confirmation after a post is saved: its title, where it went, and the three buttons."""
    st = service.get_source_state(conn, source_id) or {}
    post = service.get_post(conn, source_id) or {}
    title = _e(post.get("display_title") or st.get("title") or st.get("canonical_url"))
    kind = (post.get("post_type") or "").replace("_", " ")
    if post.get("status") == "open":
        status = "<div class='status ok'>Added to Inbox</div>"
        where = f"{_e(kind.capitalize())} · in your Inbox."
    elif post.get("post_type"):
        status = "<div class='status ok'>Saved and filed automatically</div>"
        where = f"Sorted as {_e(kind)} and filed (see Done log)."
    else:
        status = "<div class='status warn'>Saved, not sorted yet</div>"
        note = (res or {}).get("detail") or "Sorting will be retried."
        where = _e(note)
    card = f"<div class='card'><b>{title}</b><br><span class='muted'>{where}</span></div>"
    return _page("ContentPilot", f"<h1>ContentPilot</h1>{status}{card}{_buttons(source_id, can_add=True)}")


def _paste_offer(source_id: int, st: dict | None) -> HTMLResponse:
    title = _e((st or {}).get("title") or (st or {}).get("canonical_url"))
    body = ("<h1>ContentPilot</h1><div class='status warn'>ContentPilot could not read that post.</div>"
            f"<div class='card'><b>{title}</b><br><span class='muted'>It is probably behind a login. The link is saved "
            "(status: blocked) but it has no text yet, so it is not in your Inbox.</span></div>"
            f"<a class='btn' href='/share/paste?id={int(source_id)}'>Paste the text</a>"
            "<a class='btn secondary' href='/share'>Share another</a>")
    return _page("ContentPilot", body)


@app.post("/share", response_class=HTMLResponse)
def share_add(request: Request, url: str = Form(...), intent: str | None = Form(default=None),
              title: str | None = Form(default=None),
              x_ingest_token: str | None = Header(default=None)) -> HTMLResponse:
    _authorize_share(request, x_ingest_token)
    link = first_link(url, None)
    if not link:
        return _page("ContentPilot", "<div class='status err'>That isn't a web link.</div>"
                                     f"<a class='btn secondary' href='/share'>Try again</a>")
    try:
        with service.transaction() as conn:
            res = service.ingest_urls(conn, [link], intent)[0]
            status = res["status"]
            if status == "blocked":
                sid = service.save_blocked_stub(conn, link, title)
                return _paste_offer(sid, service.get_source_state(conn, sid))
            if status in ("added", "duplicate") and res.get("source_id"):
                if status == "added":
                    return _added_page(conn, res["source_id"], res)
                return _already_page(conn, res["source_id"])
    except Exception as exc:
        res = {"status": "failed", "detail": f"{type(exc).__name__}: {exc}"}
    if res["status"] == "duplicate":
        return _page("ContentPilot", "<h1>ContentPilot</h1><div class='status ok'>Already saved</div>"
                                     f"<div class='card'>{_e(link)}</div><a class='btn secondary' href='/share'>Share another</a>")
    return _page("ContentPilot", f"<h1>ContentPilot</h1><div class='status err'>Couldn't add that link.</div>"
                                 f"<p class='muted'>{_e(res.get('detail'))}</p><a class='btn secondary' href='/share'>Share another</a>")


def _already_page(conn, source_id: int) -> HTMLResponse:
    from contentpilot.copilot import knowledge_service as ks
    st = service.get_source_state(conn, source_id) or {}
    post = service.get_post(conn, source_id) or {}
    item = ks.get_item(conn, source_id)
    title = _e(post.get("display_title") or st.get("title") or st.get("canonical_url"))
    where = (f"Already in Knowledge: {_e(', '.join(t['name'] for t in item['topics']))}." if item
             else ("In your Inbox." if post.get("status") == "open" else f"Filed ({_e(post.get('status') or 'saved')}); find it in Search."))
    card = f"<div class='card'><b>{title}</b><br><span class='muted'>{where}</span></div>"
    return _page("ContentPilot", f"<h1>ContentPilot</h1><div class='status ok'>Already saved</div>{card}"
                                 f"{_buttons(source_id, can_add=item is None, in_knowledge=item is not None)}")


# --- add to Knowledge from the confirmation screen ---------------------------------------------------------

@app.post("/share/knowledge", response_class=HTMLResponse)
def share_knowledge(request: Request, id: int = Form(...), step: str = Form(default="suggest"),
                    topic: list[str] = Form(default=[]),
                    x_ingest_token: str | None = Header(default=None)) -> HTMLResponse:
    """step=suggest: the cheap tagger proposes topics, shown as tick chips. step=confirm: the ticked topics go through
    the same add_to_knowledge call as the Inbox button."""
    from contentpilot.copilot import knowledge_service as ks
    from contentpilot.copilot import spend
    _authorize_share(request, x_ingest_token)
    with service.transaction() as conn:
        if service.get_source_state(conn, id) is None:
            raise HTTPException(404, "no such post")
        ks.ensure_topics(conn)
        if step == "confirm":
            try:
                picked = [int(t) for t in topic if str(t).isdigit()]
                res = ks.add_to_knowledge(conn, id, picked)
            except ValueError as exc:
                return _page("ContentPilot", f"<div class='status err'>{_e(exc)}</div><a class='btn secondary' href='/share'>Share another</a>")
            names = ", ".join(res["topics"]) or "Unsorted"
            msg = "Already in Knowledge" if res["already"] else "Added to Knowledge"
            note = f"<p class='muted'>{_e(res['note'])}</p>" if res.get("note") else (
                "<p class='muted'>Unsorted: it stays out of every export until it has a topic. Give it one in the Inbox or Knowledge page.</p>"
                if res.get("unsorted") else "")
            card = f"<div class='card'><b>{_e(names)}</b></div>"
            return _page("ContentPilot", f"<h1>ContentPilot</h1><div class='status ok'>{msg}</div>{card}{note}"
                                         f"<a class='btn secondary' href='/Knowledge'>Open in ContentPilot</a>"
                                         f"<a class='btn secondary' href='/share'>Share another</a>")
        item = ks.get_item(conn, id)
        if item is not None:
            return _already_page(conn, id)
        note = ""
        try:
            suggested, _info = ks.propose_topics(conn, id)
        except spend.DailyCapReached:
            suggested, note = [], "Today's budget is used up, so no topics were suggested. Tick the ones that fit."
        except Exception as exc:
            suggested, note = [], f"Topic suggestion failed ({type(exc).__name__}). Tick the ones that fit."
        if not suggested and not note:
            note = "Not sure where it belongs. Tick a topic, or leave all unticked to file it as Unsorted."
        topics = ks.list_topics(conn, include_unsorted=False)
        post = service.get_post(conn, id) or {}
        chips = "".join(f"<input type='checkbox' id='t{t['id']}' name='topic' value='{int(t['id'])}'{' checked' if t['id'] in suggested else ''}>"
                        f"<label class='chip' for='t{t['id']}'>{_e(t['name'])}</label>" for t in topics)
        body = (f"<h1>Add to Knowledge</h1><div class='card'><b>{_e(post.get('display_title'))}</b></div>"
                f"<form method='post' action='/share/knowledge'><input type='hidden' name='id' value='{int(id)}'>"
                f"<input type='hidden' name='step' value='confirm'>"
                f"<p class='muted'>Suggested topics are ticked. Tap to change, then confirm.</p>"
                f"<div class='chips'>{chips}</div>{('<p class=muted>' + _e(note) + '</p>') if note else ''}"
                f"<button class='btn' type='submit'>Add to Knowledge</button></form>"
                f"<a class='btn secondary' href='{_e(_open_url(id))}'>Open in ContentPilot</a>")
        return _page("Add to Knowledge", body)


# --- paste the text of a blocked post ----------------------------------------------------------------------------

def _paste_form(source_id: int, st: dict, error: str = "", text: str = "") -> HTMLResponse:
    err = f"<div class='status err'>{_e(error)}</div>" if error else ""
    body = (f"<h1>Paste the text</h1>{err}<div class='card'><b>{_e(st.get('title') or st.get('canonical_url'))}</b><br>"
            f"<a href='{_e(st.get('canonical_url'))}'>Open the post</a> <span class='muted'>(copy its text, come back, paste it here)</span></div>"
            f"<form method='post' action='/share/paste' onsubmit='busy(this)'><input type='hidden' name='id' value='{int(source_id)}'>"
            f"<label for='text'>The post text</label><textarea class='tall' id='text' name='text' required>{_e(text)}</textarea>"
            f"<button class='btn' type='submit'>Save and sort</button></form>"
            f"<a class='btn secondary' href='/share'>Share another</a>{_BUSY_JS}")
    return _page("Paste the text", body)


@app.get("/share/paste", response_class=HTMLResponse)
def share_paste_form(id: int) -> HTMLResponse:
    with service.transaction() as conn:
        st = service.get_source_state(conn, id)
    if st is None:
        raise HTTPException(404, "no such post")
    return _paste_form(id, st)


@app.post("/share/paste", response_class=HTMLResponse)
def share_paste(request: Request, id: int = Form(...), text: str = Form(default=""),
                x_ingest_token: str | None = Header(default=None)) -> HTMLResponse:
    _authorize_share(request, x_ingest_token)
    with service.transaction() as conn:
        st = service.get_source_state(conn, id)
        if st is None:
            raise HTTPException(404, "no such post")
        try:
            service.save_pasted_text(conn, id, text)
        except ValueError as exc:
            return _paste_form(id, st, str(exc), text)
        except Exception as exc:
            return _paste_form(id, st, f"Could not sort it ({type(exc).__name__}). The text was saved; try again later.", text)
        return _added_page(conn, id)
