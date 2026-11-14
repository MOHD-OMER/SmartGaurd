"""SmartGaurd admin app: dashboard, live camera view, people, cameras, events, audit log, settings.

Run:  python admin.py   ->   http://127.0.0.1:8000   (the first visit asks you to create the admin password)
"""
import csv
import getpass
import hashlib
import io
import json
import math
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse

import cv2
import numpy as np
import uvicorn
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader

import smartgaurd as gs

MAX_PHOTOS = 10
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MIN_PASSWORD = 10
MAX_FAILS, LOCKOUT = 5, 300   # failed logins allowed per LOCKOUT seconds
SESSION_COOKIE, SESSION_HOURS = "gs_session", 12
PAGE_SIZE = 50
EVENT_TYPES = ("entry", "exit", "recognized", "unknown")

app = FastAPI(title="SmartGaurd", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=gs.ROOT / "static"), name="static")
templates = Environment(loader=FileSystemLoader(gs.ROOT / "templates"), autoescape=True)
_engine = None
_fails = []      # NOTE: one global counter, fine for a localhost-only app; key by client IP if it's ever exposed
_sessions = {}   # token -> expiry. In memory, so restarting the app signs everyone out


def engine():
    global _engine
    if _engine is None:
        _engine = gs.FaceEngine()
    return _engine


# ---------- formatting ----------

def fmt_dt(ts):
    return time.strftime("%d %b %Y, %H:%M:%S", time.localtime(ts)) if ts else "-"


def fmt_clock(ts):
    return time.strftime("%H:%M:%S", time.localtime(ts))


def fmt_day(ts):
    return time.strftime("%d %b", time.localtime(ts))


def fmt_ago(ts):
    if not ts:
        return "never"
    s = time.time() - ts
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return f"{int(s // 86400)} d ago"


def initials(name):
    parts = name.split()
    return ((parts[0][:1] + (parts[-1][:1] if len(parts) > 1 else "")) or "?").upper()


templates.filters.update(dt=fmt_dt, clock=fmt_clock, day=fmt_day, ago=fmt_ago, initials=initials)
templates.globals.update(app_name=gs.APP_NAME, version=gs.__version__, roles=gs.ROLES, zones=gs.ZONES, event_types=EVENT_TYPES)


def page(name, request: Request, status=200, **ctx):
    q = request.query_params
    ctx.setdefault("flash_ok", q.get("ok", ""))
    ctx.setdefault("flash_err", q.get("err", ""))
    return HTMLResponse(templates.get_template(name).render(path=request.url.path, **ctx), status_code=status)


def go(url, ok="", err=""):
    params = {k: v for k, v in (("ok", ok), ("err", err)) if v}
    return RedirectResponse(url + ("?" + urlencode(params, quote_via=quote) if params else ""), status_code=303)


# ---------- auth ----------

def auth_file():
    return Path(gs.DB_PATH).parent / "admin.json"


def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def set_password(password):
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Password must be at least {MIN_PASSWORD} characters.")
    salt = secrets.token_bytes(16)
    auth_file().parent.mkdir(parents=True, exist_ok=True)
    auth_file().write_text(json.dumps({"salt": salt.hex(), "hash": _hash(password, salt).hex()}))


def check_password(password):
    try:
        saved = json.loads(auth_file().read_text())
        return secrets.compare_digest(_hash(password, bytes.fromhex(saved["salt"])), bytes.fromhex(saved["hash"]))
    except (OSError, ValueError, KeyError):
        return False


def locked_out():
    now = time.time()
    _fails[:] = [t for t in _fails if now - t < LOCKOUT]
    return len(_fails) >= MAX_FAILS


def start_session(response):
    token = secrets.token_urlsafe(32)
    _sessions[token] = time.time() + SESSION_HOURS * 3600
    # SameSite=Strict: the cookie is never sent on requests started by another site
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True, samesite="strict")
    return response


class NotSignedIn(Exception):
    pass


def require_admin(request: Request):
    token = request.cookies.get(SESSION_COOKIE, "")
    if _sessions.get(token, 0) < time.time():
        _sessions.pop(token, None)
        raise NotSignedIn()


@app.exception_handler(NotSignedIn)
def not_signed_in(request: Request, exc):
    wants_page = request.method == "GET" and not request.url.path.startswith(("/partials/", "/frames/", "/api/"))
    return RedirectResponse("/login", status_code=303) if wants_page else Response(status_code=401)


def same_origin(request: Request):
    """Second CSRF guard on top of the SameSite cookie: refuse form posts that come from another site."""
    origin = request.headers.get("origin") or request.headers.get("referer")
    if origin and urlparse(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "Cross-site request blocked")


ADMIN = [Depends(require_admin)]
ADMIN_POST = [Depends(require_admin), Depends(same_origin)]


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.update({
        "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
        "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; "
                                   "frame-ancestors 'none'; form-action 'self'"})
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/login")
def login_page(request: Request):
    if not auth_file().exists():
        return RedirectResponse("/setup", status_code=303)
    return page("login.html", request)


@app.post("/login", dependencies=[Depends(same_origin)])
def login(request: Request, username: str = Form(""), password: str = Form("")):
    if locked_out():
        return page("login.html", request, status=429,
                    error=f"Too many failed sign-ins. Try again in {LOCKOUT // 60} minutes.")
    if not (secrets.compare_digest(username.strip().lower().encode(), b"admin") and check_password(password)):
        _fails.append(time.time())
        gs.log.warning("Failed sign-in (%d of %d before lockout)", len(_fails), MAX_FAILS)
        return page("login.html", request, status=401, error="Wrong username or password.")
    return start_session(RedirectResponse("/", status_code=303))


@app.get("/setup")
def setup_page(request: Request):
    if auth_file().exists():
        return RedirectResponse("/login", status_code=303)
    return page("setup.html", request, min_password=MIN_PASSWORD)


@app.post("/setup", dependencies=[Depends(same_origin)])
def setup(request: Request, password: str = Form(""), confirm: str = Form("")):
    if auth_file().exists():   # only the very first visit may choose the password
        return RedirectResponse("/login", status_code=303)
    error = "The two passwords do not match." if password != confirm else ""
    if not error:
        try:
            set_password(password)
        except ValueError as err:
            error = str(err)
    if error:
        return page("setup.html", request, status=400, error=error, min_password=MIN_PASSWORD)
    with gs.connect() as conn:
        gs.audit(conn, "admin", "create_admin_password")
    return start_session(go("/", ok="Welcome to SmartGaurd. Start by adding a camera."))


@app.post("/logout", dependencies=[Depends(same_origin)])
def logout(request: Request):
    _sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


# ---------- queries ----------

def midnight():
    return time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))


EVENT_SELECT = """SELECT ev.id, ev.timestamp, COALESCE(c.name, 'Camera ' || ev.camera_id), ev.type, p.name, p.id, ev.confidence
                  FROM events ev LEFT JOIN persons p ON p.id = ev.person_id
                  LEFT JOIN cameras c ON c.id = ev.camera_id"""
EVENT_KEYS = ("id", "ts", "camera", "type", "person", "person_id", "confidence")


def fetch_events(conn, where="", params=(), limit=PAGE_SIZE, offset=0):
    rows = conn.execute(f"{EVENT_SELECT} {where} ORDER BY ev.timestamp DESC, ev.id DESC LIMIT ? OFFSET ?", (*params, limit, offset))
    return [dict(zip(EVENT_KEYS, r)) for r in rows]


def parse_day(text, end=False):
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%d")) + (86400 if end else 0)
    except (ValueError, OverflowError):
        return None


def event_filter(type_="", camera="", q="", date_from="", date_to=""):
    where, params = [], []
    if type_ in EVENT_TYPES:
        where.append("ev.type = ?")
        params.append(type_)
    if camera:
        where.append("ev.camera_id = ?")
        params.append(camera)
    if q.strip():
        where.append("p.name LIKE ? ESCAPE '\\'")
        params.append("%" + re.sub(r"([%_\\])", r"\\\1", q.strip()) + "%")
    start, end = parse_day(date_from), parse_day(date_to, end=True)
    if start is not None:
        where.append("ev.timestamp >= ?")
        params.append(start)
    if end is not None:
        where.append("ev.timestamp < ?")
        params.append(end)
    return ("WHERE " + " AND ".join(where)) if where else "", params


def dashboard_stats(conn):
    since = midnight()
    known, unknown = conn.execute(
        "SELECT COALESCE(SUM(type != 'unknown'), 0), COALESCE(SUM(type = 'unknown'), 0) FROM events WHERE timestamp >= ?",
        (since,)).fetchone()
    cams = gs.camera_states(conn)
    return {"people": conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0],
            "inside": len(gs.inside_now(conn)), "known_today": known, "unknown_today": unknown,
            "cams_total": len(cams), "cams_online": sum(c["online"] for c in cams)}


def nice_max(n):
    """Round a count up to a tidy axis maximum (4, 10, 20, 50, 100...)."""
    if n <= 4:
        return 4
    mag = 10 ** math.floor(math.log10(n))
    return next(m * mag for m in (1, 2, 5, 10) if m * mag >= n)


def hourly_chart(conn, width=720, height=180):
    """Known vs unknown detections per hour today, as ready-to-draw SVG geometry."""
    since = midnight()
    counts = {h: (k, u) for h, k, u in conn.execute(
        """SELECT CAST((timestamp - ?) / 3600 AS INTEGER), SUM(type != 'unknown'), SUM(type = 'unknown')
           FROM events WHERE timestamp >= ? GROUP BY 1""", (since, since))}
    top = nice_max(max((k + u for k, u in counts.values()), default=0))
    left, bottom, gap = 34, 22, 2          # axis gutter, x-label strip, surface gap between stacked segments
    plot_w, plot_h = width - left, height - bottom - 8
    slot = plot_w / 24
    bar_w = min(slot - 6, 22)

    def bar(x, y, h, rounded):  # 4px rounded data-end, square at the baseline
        r = min(4, h, bar_w / 2) if rounded else 0
        return (f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
                f"H{x + bar_w - r:.1f} Q{x + bar_w:.1f},{y:.1f} {x + bar_w:.1f},{y + r:.1f} V{y + h:.1f} Z")

    bars = []
    for hour in range(24):
        known, unknown = counts.get(hour, (0, 0))
        x = left + hour * slot + (slot - bar_w) / 2
        base = 8 + plot_h
        kh, uh = known / top * plot_h, unknown / top * plot_h
        bars.append({
            "hour": hour, "known": known, "unknown": unknown,
            "slot_x": round(left + hour * slot, 1), "slot_w": round(slot, 1),
            "known_path": bar(x, base - kh, kh, rounded=not unknown) if known else "",
            "unknown_path": bar(x, base - kh - uh - (gap if known else 0), uh, rounded=True) if unknown else "",
        })
    return {"bars": bars, "top": top, "width": width, "height": height, "left": left, "plot_top": 8,
            "plot_h": plot_h, "base": 8 + plot_h, "total": sum(k + u for k, u in counts.values()),
            "grid": [(8 + plot_h * (1 - f), int(top * f)) for f in (0, 0.5, 1)]}


def inside_list(conn):
    return [{"id": pid, "name": name, "ts": ts, "camera": cam} for pid, name, ts, cam in gs.inside_now(conn)]


# ---------- pages ----------

@app.get("/", dependencies=ADMIN)
def dashboard(request: Request):
    conn = gs.connect()
    return page("dashboard.html", request, stats=dashboard_stats(conn), chart=hourly_chart(conn),
                events=fetch_events(conn, limit=10), inside=inside_list(conn), cameras=gs.camera_states(conn))


@app.get("/live", dependencies=ADMIN)
def live(request: Request):
    conn = gs.connect()
    return page("live.html", request, cameras=gs.camera_states(conn), events=fetch_events(conn, limit=14))


@app.get("/partials/{name}", dependencies=ADMIN)
def partial(name: str, request: Request, limit: int = 10):
    conn = gs.connect()
    if name == "stats":
        return page("_stats.html", request, stats=dashboard_stats(conn))
    if name == "activity":
        return page("_activity.html", request, events=fetch_events(conn, limit=min(max(limit, 1), 50)))
    if name == "inside":
        return page("_inside.html", request, inside=inside_list(conn))
    raise HTTPException(404)


@app.get("/api/cameras", dependencies=ADMIN)
def api_cameras():
    return JSONResponse([{"id": c["id"], "online": c["online"], "running": c["running"], "fps": round(c["fps"], 1)}
                         for c in gs.camera_states(gs.connect())])


@app.get("/frames/{cid}.jpg", dependencies=ADMIN)
def frame(cid: int):
    try:
        return Response(gs.live_path(cid).read_bytes(), media_type="image/jpeg")
    except OSError:
        raise HTTPException(404)


@app.get("/people", dependencies=ADMIN)
def people(request: Request, q: str = ""):
    conn = gs.connect()
    like = "%" + re.sub(r"([%_\\])", r"\\\1", q.strip()) + "%"
    rows = conn.execute(
        """SELECT p.id, p.name, p.phone, p.role, p.flat_no, p.created_at,
                  (SELECT COUNT(*) FROM face_embeddings f WHERE f.person_id = p.id),
                  (SELECT MAX(timestamp) FROM events e WHERE e.person_id = p.id)
           FROM persons p
           WHERE p.name LIKE ? ESCAPE '\\' OR p.phone LIKE ? ESCAPE '\\' OR COALESCE(p.flat_no, '') LIKE ? ESCAPE '\\'
           ORDER BY p.name COLLATE NOCASE""", (like, like, like)).fetchall()
    keys = ("id", "name", "phone", "role", "flat", "created", "samples", "last_seen")
    total = conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
    return page("people.html", request, people=[dict(zip(keys, r)) for r in rows], q=q, total=total)


@app.get("/people/new", dependencies=ADMIN)
def enroll_page(request: Request):
    return page("enroll.html", request, max_photos=MAX_PHOTOS, consent_text=gs.CONSENT_TEXT,
                consent_version=gs.CONSENT_VERSION, form={})


async def read_samples(photos):
    images = []
    for p in photos:
        data = await p.read(MAX_PHOTO_BYTES + 1)
        img = None if len(data) > MAX_PHOTO_BYTES else cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        images.append((p.filename or "photo", img))
    return gs.samples_from_images(engine(), images)


@app.post("/people", dependencies=ADMIN_POST)
async def enroll(request: Request, name: str = Form(""), phone: str = Form(""), role: str = Form("resident"),
                 flat: str = Form(""), consent: str = Form(""), photos: list[UploadFile] = File(...)):
    name, phone, flat = name.strip()[:80], phone.strip(), flat.strip()[:20]
    error, skipped = "", []
    if consent != "yes":
        error = "No consent, no enrollment. Tick the box only after the person has agreed."
    elif not name or not re.fullmatch(gs.PHONE_RE, phone):
        error = "Name is required and the phone number must be 10-15 digits (optional leading +)."
    elif role not in gs.ROLES:
        error = "Invalid role."
    elif not 1 <= len(photos) <= MAX_PHOTOS:
        error = f"Upload between 1 and {MAX_PHOTOS} photos."
    else:
        samples, skipped = await read_samples(photos)
        if not samples:
            error = "None of the photos could be used, so nothing was saved."
    if error:
        return page("enroll.html", request, status=400, error=error, skipped=skipped, max_photos=MAX_PHOTOS,
                    consent_text=gs.CONSENT_TEXT, consent_version=gs.CONSENT_VERSION,
                    form={"name": name, "phone": phone, "role": role, "flat": flat})
    pid = gs.add_person(gs.connect(), name, phone, [s[0] for s in samples], [s[1] for s in samples],
                        role, flat or None, actor="admin")
    note = f" {len(skipped)} photo(s) were skipped: " + "; ".join(skipped) if skipped else ""
    return go(f"/people/{pid}", ok=f"{name} is enrolled with {len(samples)} face sample(s).{note}")


@app.get("/people/{pid}", dependencies=ADMIN)
def person(pid: int, request: Request):
    conn = gs.connect()
    row = conn.execute("SELECT id, name, phone, role, flat_no, created_at FROM persons WHERE id=?", (pid,)).fetchone()
    if not row:
        return go("/people", err=f"Person #{pid} does not exist.")
    info = dict(zip(("id", "name", "phone", "role", "flat", "created"), row))
    info["samples"] = conn.execute("SELECT COUNT(*) FROM face_embeddings WHERE person_id=?", (pid,)).fetchone()[0]
    info["last_seen"] = conn.execute("SELECT MAX(timestamp) FROM events WHERE person_id=?", (pid,)).fetchone()[0]
    info["sightings"] = conn.execute("SELECT COUNT(*) FROM events WHERE person_id=?", (pid,)).fetchone()[0]
    consent = conn.execute("SELECT version, accepted_at FROM consents WHERE person_id=? ORDER BY id DESC",
                           (pid,)).fetchone()
    info["inside"] = any(p["id"] == pid for p in inside_list(conn))
    return page("person.html", request, p=info, consent=consent, max_photos=MAX_PHOTOS,
                events=fetch_events(conn, "WHERE ev.person_id = ?", (pid,), limit=25))


@app.post("/people/{pid}/photos", dependencies=ADMIN_POST)
async def add_photos(pid: int, photos: list[UploadFile] = File(...)):
    conn = gs.connect()
    if not conn.execute("SELECT 1 FROM persons WHERE id=?", (pid,)).fetchone():
        return go("/people", err=f"Person #{pid} does not exist.")
    if not 1 <= len(photos) <= MAX_PHOTOS:
        return go(f"/people/{pid}", err=f"Upload between 1 and {MAX_PHOTOS} photos.")
    samples, skipped = await read_samples(photos)
    note = (" Skipped: " + "; ".join(skipped)) if skipped else ""
    if not samples:
        return go(f"/people/{pid}", err="None of the photos could be used." + note)
    gs.add_embeddings(conn, pid, [s[0] for s in samples], [s[1] for s in samples], actor="admin")
    return go(f"/people/{pid}", ok=f"Added {len(samples)} face sample(s).{note}")


@app.post("/people/{pid}/delete", dependencies=ADMIN_POST)
def delete_person(pid: int):
    if gs.delete_person(gs.connect(), pid, actor="admin"):
        return go("/people", ok=f"Person #{pid} and all their data were deleted.")
    return go("/people", err=f"Person #{pid} does not exist.")


@app.get("/cameras", dependencies=ADMIN)
def cameras(request: Request):
    return page("cameras.html", request, cameras=gs.camera_states(gs.connect()))


@app.post("/cameras", dependencies=ADMIN_POST)
def add_camera(name: str = Form(""), source: str = Form(""), zone: str = Form("gate"), direction: str = Form("both")):
    name, source = name.strip()[:40], source.strip()[:500]
    if not name or not source:
        return go("/cameras", err="A camera needs a name and a source.")
    if zone not in gs.ZONES or direction not in gs.DIRECTION_EVENT:
        return go("/cameras", err="Invalid zone or direction.")
    gs.add_camera(gs.connect(), name, source, zone, direction, actor="admin")
    return go("/cameras", ok=f"{name} was added. Its picture appears within about 15 seconds.")


@app.post("/cameras/{cid}/delete", dependencies=ADMIN_POST)
def delete_camera(cid: int):
    if gs.delete_camera(gs.connect(), cid, actor="admin"):
        return go("/cameras", ok=f"Camera #{cid} was removed.")
    return go("/cameras", err=f"Camera #{cid} does not exist.")


@app.get("/events", dependencies=ADMIN)
def events(request: Request, type: str = "", camera: str = "", q: str = "", date_from: str = "", date_to: str = "",
           page_no: int = 1):
    conn = gs.connect()
    where, params = event_filter(type, camera, q, date_from, date_to)
    total = conn.execute(f"SELECT COUNT(*) FROM events ev LEFT JOIN persons p ON p.id = ev.person_id {where}",
                         params).fetchone()[0]
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page_no = min(max(page_no, 1), pages)
    filters = {"type": type, "camera": camera, "q": q, "date_from": date_from, "date_to": date_to}
    query = urlencode({k: v for k, v in filters.items() if v})
    return page("events.html", request, events=fetch_events(conn, where, params, offset=(page_no - 1) * PAGE_SIZE),
                total=total, pages=pages, page_no=page_no, filters=filters, query=query,
                cameras=gs.camera_states(conn), retention=gs.RETENTION_DAYS)


@app.get("/events.csv", dependencies=ADMIN)
def events_csv(type: str = "", camera: str = "", q: str = "", date_from: str = "", date_to: str = ""):
    conn = gs.connect()
    where, params = event_filter(type, camera, q, date_from, date_to)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time", "camera", "type", "person", "confidence"])
    for ev in fetch_events(conn, where, params, limit=-1):
        name = ev["person"] or ""
        # leading ' stops Excel treating a name like "=cmd(...)" as a formula
        safe = ("'" + name) if name[:1] in ("=", "+", "-", "@") else name
        writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev["ts"])), ev["camera"], ev["type"], safe,
                         "" if ev["confidence"] is None else f"{ev['confidence']:.2f}"])
    with conn:
        gs.audit(conn, "admin", "export_events")
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=smartgaurd-events.csv"})


@app.get("/audit", dependencies=ADMIN)
def audit(request: Request, page_no: int = 1):
    conn = gs.connect()
    total = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page_no = min(max(page_no, 1), pages)
    rows = conn.execute("SELECT timestamp, actor, action, target FROM audit_logs ORDER BY id DESC LIMIT ? OFFSET ?",
                        (PAGE_SIZE, (page_no - 1) * PAGE_SIZE)).fetchall()
    return page("audit.html", request, rows=rows, total=total, pages=pages, page_no=page_no)


@app.get("/settings", dependencies=ADMIN)
def settings(request: Request):
    conn = gs.connect()
    data_dir = Path(gs.DB_PATH).parent
    backups = sorted((data_dir / "backups").glob("smartgaurd-*.db"), reverse=True)[:5]
    info = {"data_dir": str(data_dir.resolve()),
            "db_mb": Path(gs.DB_PATH).stat().st_size / 1e6 if Path(gs.DB_PATH).exists() else 0,
            "people": conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0],
            "samples": conn.execute("SELECT COUNT(*) FROM face_embeddings").fetchone()[0],
            "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            "retention": gs.RETENTION_DAYS, "threshold": gs.MATCH_THRESHOLD, "consent_version": gs.CONSENT_VERSION,
            "session_hours": SESSION_HOURS}
    return page("settings.html", request, info=info, min_password=MIN_PASSWORD,
                backups=[(b.name, b.stat().st_size / 1e6, b.stat().st_mtime) for b in backups])


@app.post("/settings/password", dependencies=ADMIN_POST)
def change_password(request: Request, current: str = Form(""), password: str = Form(""), confirm: str = Form("")):
    if locked_out():
        return go("/settings", err=f"Too many wrong passwords. Try again in {LOCKOUT // 60} minutes.")
    if not check_password(current):
        _fails.append(time.time())
        return go("/settings", err="The current password is wrong.")
    if password != confirm:
        return go("/settings", err="The two new passwords do not match.")
    try:
        set_password(password)
    except ValueError as err:
        return go("/settings", err=str(err))
    mine = request.cookies.get(SESSION_COOKIE, "")
    for token in [t for t in _sessions if t != mine]:   # sign out every other browser
        del _sessions[token]
    with gs.connect() as conn:
        gs.audit(conn, "admin", "change_admin_password")
    return go("/settings", ok="Password changed.")


@app.post("/settings/backup", dependencies=ADMIN_POST)
def make_backup():
    conn = gs.connect()
    dest = gs.backup(conn)
    with conn:
        gs.audit(conn, "admin", "backup", dest.name)
    return go("/settings", ok=f"Backup saved as {dest.name}.")


def cli_set_password():
    first = getpass.getpass(f"New admin password (min {MIN_PASSWORD} characters, typing is hidden): ")
    if first != getpass.getpass("Type it again: "):
        sys.exit("Passwords did not match. Nothing changed.")
    try:
        set_password(first)
    except ValueError as err:
        sys.exit(str(err))
    print("Admin password saved. Sign in as 'admin'.")


if __name__ == "__main__":
    if sys.argv[1:] == ["set-password"]:   # recovery for a forgotten password
        cli_set_password()
        sys.exit()
    gs.setup_logging("admin")
    engine()  # load models before the first request
    gs.log.info("SmartGaurd v%s admin app on http://127.0.0.1:8000", gs.__version__)
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")  # localhost only; add TLS before exposing it
