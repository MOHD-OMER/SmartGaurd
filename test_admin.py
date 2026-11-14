"""Run: python test_admin.py  (uses a temporary database and password file, never data/)"""
import tempfile
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

import smartgaurd as gs

gs.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
import admin  # noqa: E402

PASSWORD = "test-pass-123"
vec = np.ones(128) / np.sqrt(128)
ORIGIN = {"origin": "http://testserver"}
EVIL = {"origin": "https://evil.example"}
c = TestClient(admin.app, follow_redirects=False)


def follow(response):
    """Follow one redirect and return the page it lands on."""
    assert response.status_code == 303, (response.status_code, response.text[:200])
    return c.get(response.headers["location"])


# --- first run: every page sends you to setup, which refuses weak or mismatched passwords
assert c.get("/").headers["location"] == "/login"
assert c.get("/login").headers["location"] == "/setup"
assert c.get("/api/cameras").status_code == 401 and c.get("/frames/1.jpg").status_code == 401
assert "at least 10" in c.post("/setup", data={"password": "short", "confirm": "short"}, headers=ORIGIN).text
assert "do not match" in c.post("/setup", data={"password": PASSWORD, "confirm": PASSWORD + "x"}, headers=ORIGIN).text
r = c.post("/setup", data={"password": PASSWORD, "confirm": PASSWORD}, headers=ORIGIN)
assert r.status_code == 303 and "HttpOnly" in r.headers["set-cookie"] and "SameSite=strict" in r.headers["set-cookie"]
assert PASSWORD not in admin.auth_file().read_text()
assert c.get("/").status_code == 200
assert c.get("/setup").headers["location"] == "/login"            # setup is closed once a password exists
assert c.post("/setup", data={"password": "attacker-pass-1", "confirm": "attacker-pass-1"}).headers["location"] == "/login"
assert admin.check_password(PASSWORD)

# --- sign out, wrong password, lockout, sign in
assert c.post("/logout", headers=ORIGIN).status_code == 303
c.cookies.clear()
assert c.get("/people").headers["location"] == "/login"
assert c.post("/login", data={"username": "admin", "password": "wrong"}).status_code == 401
assert c.post("/login", data={"username": "root", "password": PASSWORD}).status_code == 401
admin._fails.clear()
for _ in range(admin.MAX_FAILS):
    c.post("/login", data={"username": "admin", "password": "wrong"})
assert c.post("/login", data={"username": "admin", "password": PASSWORD}).status_code == 429
admin._fails.clear()
assert c.post("/login", data={"username": "admin", "password": PASSWORD}, headers=EVIL).status_code == 403
assert c.post("/login", data={"username": "admin", "password": PASSWORD}, headers=ORIGIN).status_code == 303

# --- every page renders, with security headers and no API docs
for url in ("/", "/live", "/people", "/people/new", "/cameras", "/events", "/audit", "/settings",
            "/partials/stats", "/partials/activity", "/partials/inside"):
    r = c.get(url)
    assert r.status_code == 200, (url, r.status_code)
assert r.headers["x-frame-options"] == "DENY" and "default-src 'self'" in r.headers["content-security-policy"]
assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404
assert c.get("/static/app.css").status_code == 200 and c.get("/static/fonts/ibm-plex-sans-400.woff2").status_code == 200
for name in Path("templates").glob("*.html"):   # the content-security policy blocks inline styles and scripts
    text = name.read_text(encoding="utf-8")
    assert " style=" not in text and "<script>" not in text and "onclick=" not in text, name

# --- enrollment validation
form = {"name": "Rahul", "phone": "9876543210", "role": "resident", "flat": "A-101", "consent": "yes"}
blank = cv2.imencode(".png", np.full((200, 200, 3), 128, np.uint8))[1].tobytes()
photos = [("photos", ("blank.png", blank, "image/png"))]
assert "No consent" in c.post("/people", data={**form, "consent": ""}, files=photos, headers=ORIGIN).text
assert "phone number must be" in c.post("/people", data={**form, "phone": "12"}, files=photos, headers=ORIGIN).text
r = c.post("/people", data=form, files=photos, headers=ORIGIN)
assert "nothing was saved" in r.text and "found 0 faces" in r.text and 'value="Rahul"' in r.text
assert "mathematical template of my face" in r.text
assert c.post("/people", data=form, files=photos, headers=EVIL).status_code == 403

# --- names can't inject markup or script, anywhere they are shown
conn = gs.connect()
evil = "<script>x</script>\"');alert(1);//"
pid = gs.add_person(conn, evil, "9876543210", [vec], [100.0], flat_no="B-2")
gs.log_event(conn, "9", "recognized", pid, 0.71)
for url in ("/", "/people", f"/people/{pid}", "/events", "/partials/activity"):
    text = c.get(url).text
    assert "<script>x" not in text and "&lt;script&gt;x" in text, url
assert c.get("/people?q=B-2").text.count("&lt;script&gt;x") >= 1 and "No one matches" in c.get("/people?q=zzz").text
assert "does not exist" in follow(c.get("/people/999")).text

# --- add face samples, delete a person
r = follow(c.post(f"/people/{pid}/photos", files=photos, headers=ORIGIN))
assert "None of the photos could be used" in r.text
assert c.post(f"/people/{pid}/delete", headers=EVIL).status_code == 403
assert "were deleted" in follow(c.post(f"/people/{pid}/delete", headers=ORIGIN)).text
assert conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0] == 0

# --- cameras: add, status, live frame, remove
cam = {"name": "Gate in", "source": "rtsp://admin:secret@10.0.0.5:554/s", "zone": "gate", "direction": "in"}
assert c.post("/cameras", data=cam, headers=EVIL).status_code == 403
assert "Invalid zone" in follow(c.post("/cameras", data={**cam, "zone": "kitchen"}, headers=ORIGIN)).text
r = follow(c.post("/cameras", data=cam, headers=ORIGIN))
assert "Gate in was added" in r.text and "secret" not in r.text and "admin:****@" in r.text
assert c.get("/api/cameras").json() == [{"id": 1, "online": False, "running": False, "fps": 0.0}]
gs.set_camera_status(conn, 1, True, 14.24)
assert c.get("/api/cameras").json() == [{"id": 1, "online": True, "running": True, "fps": 14.2}]
assert c.get("/frames/1.jpg").status_code == 404
gs.live_path(1).parent.mkdir(parents=True, exist_ok=True)
gs.write_live(gs.live_path(1), np.zeros((90, 160, 3), np.uint8))
r = c.get("/frames/1.jpg")
assert r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"

# --- dashboard numbers, inside now, events filters, CSV (formula-safe)
pid = gs.add_person(conn, "=HYPERLINK(1)", "9876543211", [vec], [100.0])
gs.log_event(conn, "1", "entry", pid, 0.8)
gs.log_event(conn, "1", "unknown", None, 0.12)
stats = admin.dashboard_stats(conn)
assert (stats["inside"], stats["known_today"], stats["unknown_today"], stats["cams_online"]) == (1, 1, 1, 1), stats
chart = admin.hourly_chart(conn)
assert chart["total"] == 2 and sum(b["known"] + b["unknown"] for b in chart["bars"]) == 2 and chart["top"] == 4
page = c.get("/").text
assert "Gate in" in page and "<path class=\"known\"" in page and "<path class=\"unknown\"" in page
assert "1 event" in c.get("/events?type=unknown").text and "Unknown person" in c.get("/events?type=unknown").text
assert "No events match" in c.get("/events?date_to=2000-01-01").text
assert "1 event" in c.get("/events?q=HYPERLINK&camera=1").text
r = c.get("/events.csv?type=entry")
assert r.headers["content-type"].startswith("text/csv") and "Gate in,entry,'=HYPERLINK(1),0.80" in r.text
assert "unknown" not in r.text

# --- settings: backup, change password
assert "Backup saved" in follow(c.post("/settings/backup", headers=ORIGIN)).text
assert list((gs.DB_PATH.parent / "backups").glob("smartgaurd-*.db"))
bad = {"current": "nope", "password": "another-pass-456", "confirm": "another-pass-456"}
assert "current password is wrong" in follow(c.post("/settings/password", data=bad, headers=ORIGIN)).text
admin._fails.clear()
good = {**bad, "current": PASSWORD}
assert "Password changed" in follow(c.post("/settings/password", data=good, headers=ORIGIN)).text
assert admin.check_password("another-pass-456") and c.get("/").status_code == 200

# --- remove camera, audit trail has ids only
assert "was removed" in follow(c.post("/cameras/1/delete", headers=ORIGIN)).text
page = c.get("/audit").text
for action in ("Enroll person", "Delete person", "Add camera", "Delete camera", "Export events", "Backup",
               "Change admin password", "Create admin password"):
    assert action in page, action
assert not conn.execute("SELECT 1 FROM audit_logs WHERE target LIKE '%script%'").fetchone()

# --- an expired session is refused
for token in admin._sessions:
    admin._sessions[token] = 0
assert c.get("/").headers["location"] == "/login"
print("admin tests OK")
