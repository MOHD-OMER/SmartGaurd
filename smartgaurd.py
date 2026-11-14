"""SmartGaurd: enroll consenting people, recognize them on cameras, log entry/exit.

Models: OpenCV YuNet (detection) + SFace (recognition), both Apache-2.0.
Only face embeddings are stored; enrollment photos are discarded.
"""
import argparse
import logging
import logging.handlers
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

__version__ = "1.0.0"
APP_NAME = "SmartGaurd"
log = logging.getLogger("smartgaurd")

ROOT = Path(__file__).parent
DB_PATH = Path(os.environ.get("SMARTGAURD_DATA") or ROOT / "data") / "smartgaurd.db"  # env var moves all data
MODELS = ROOT / "models"
YUNET = MODELS / "face_detection_yunet_2023mar.onnx"
SFACE = MODELS / "face_recognition_sface_2021dec.onnx"
MODEL_URLS = {
    YUNET: "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    SFACE: "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}

MATCH_THRESHOLD = 0.363   # OpenCV's SFace cosine threshold; re-tune on our own test set
VOTES_NEEDED = 3          # matching frames within VOTE_WINDOW before we trust an identity
VOTE_WINDOW = 2.0
GREET_COOLDOWN = 30.0     # seconds before greeting the same person again
UNKNOWN_LOG_COOLDOWN = 10.0
GALLERY_RELOAD = 10.0     # seconds between re-reading enrolled faces while running
RECONNECT_DELAY = 2.0
PROCESS_WIDTH = 640       # frames are shrunk to this width before detection; faces stay > MIN_FACE_PX at ~2 m
MIN_FACE_PX = 80
MIN_SHARPNESS = 50.0      # Laplacian variance; below this the crop is too blurry to enroll
RETENTION_DAYS = 90       # events older than this are deleted automatically
PURGE_INTERVAL = 3600.0
RESTART_DELAY = 10.0      # serve waits this long before restarting a crashed camera
LIVE_INTERVAL = 0.2       # seconds between live-view frames written for the admin app
HEARTBEAT = 2.0           # seconds between camera status updates
STATUS_STALE = 8.0        # a camera with no heartbeat for this long is shown as offline
CONSENT_VERSION = "v1"
# Shown at enrollment. Have a lawyer review the wording before a real deployment (DPDP Act 2023).
CONSENT_TEXT = (
    "I agree that this building's security system may store a mathematical template of my face "
    "(not my photo), my name, phone number and flat number, and may log when its cameras recognize me. "
    "This is used only for building security and access. It stays on a computer inside the building and "
    f"is not shared with anyone. Logs are deleted after {RETENTION_DAYS} days. I can withdraw this consent "
    "at any time and all my data will be deleted.")
PHONE_RE = r"\+?\d{10,15}"
ROLES = ("resident", "staff", "guest")
ZONES = ("gate", "lobby", "lift")
DIRECTION_EVENT = {"in": "entry", "out": "exit", "both": "recognized"}  # what a recognition means per camera

SCHEMA = """
CREATE TABLE IF NOT EXISTS persons (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'resident', flat_no TEXT,
    created_at REAL NOT NULL);
-- consents outlive the person (no FK) so a deletion leaves audit proof without biometric data
CREATE TABLE IF NOT EXISTS consents (
    id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL, version TEXT NOT NULL,
    accepted_at REAL NOT NULL, withdrawn_at REAL);
CREATE TABLE IF NOT EXISTS face_embeddings (
    id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    vector BLOB NOT NULL, quality_score REAL, created_at REAL NOT NULL);
-- NOTE: source holds the RTSP password in plain text; encrypt with the rest of the DB in Phase 3
CREATE TABLE IF NOT EXISTS cameras (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL,
    zone TEXT NOT NULL DEFAULT 'gate', direction TEXT NOT NULL DEFAULT 'both', created_at REAL NOT NULL);
-- camera_id is TEXT so ad-hoc `run --camera <url>` can log without a cameras row
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, camera_id TEXT NOT NULL,
    person_id INTEGER REFERENCES persons(id) ON DELETE CASCADE,
    type TEXT NOT NULL, confidence REAL, timestamp REAL NOT NULL);
-- targets are ids only, never names, so a deleted person leaves no personal data here
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, timestamp REAL NOT NULL);
CREATE INDEX IF NOT EXISTS events_timestamp ON events(timestamp);
-- heartbeat written by each camera process so the admin app can show online/offline
CREATE TABLE IF NOT EXISTS camera_status (
    camera_id INTEGER PRIMARY KEY, online INTEGER NOT NULL, fps REAL NOT NULL, last_seen REAL NOT NULL);
"""


def setup_logging(name):
    """Console + data/logs/<name>.log. One file per process: Windows can't rotate a file another process has open."""
    log_dir = Path(DB_PATH).parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handlers = [logging.StreamHandler(),
                logging.handlers.RotatingFileHandler(log_dir / f"{name}.log", maxBytes=1_000_000, backupCount=5,
                                                     encoding="utf-8")]
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)


# ---------- database ----------

def connect(path=None):
    path = path or DB_PATH
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")  # several camera processes + admin page write at once
    conn.executescript(SCHEMA)
    return conn


def live_path(camera_id):
    """Latest annotated frame of a camera, overwritten several times a second for the admin app's live view.
    It is the only image SmartGaurd ever writes, it is never archived, and it is deleted when the camera stops."""
    return Path(DB_PATH).parent / "live" / f"{int(camera_id)}.jpg"


def write_live(path, frame):
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_bytes(buf.tobytes())
        os.replace(tmp, path)   # atomic, so the admin app never reads half a picture
    except OSError:
        pass                    # the admin app had it open; the next frame will land


def set_camera_status(conn, camera_id, online, fps):
    with conn:
        conn.execute("INSERT OR REPLACE INTO camera_status (camera_id, online, fps, last_seen) VALUES (?,?,?,?)",
                     (camera_id, int(online), fps if online else 0.0, time.time()))


def camera_states(conn):
    """Every saved camera with its live status. A heartbeat older than STATUS_STALE counts as offline."""
    rows = conn.execute("""SELECT c.id, c.name, c.zone, c.direction, c.source, s.online, s.fps, s.last_seen
                           FROM cameras c LEFT JOIN camera_status s ON s.camera_id = c.id ORDER BY c.id""").fetchall()
    now = time.time()
    return [{"id": cid, "name": name, "zone": zone, "direction": direction, "source": mask_source(source),
             "running": bool(seen and now - seen < STATUS_STALE),
             "online": bool(online and seen and now - seen < STATUS_STALE),
             "fps": fps or 0.0}
            for cid, name, zone, direction, source, online, fps, seen in rows]


def audit(conn, actor, action, target=None):
    """Call inside the same `with conn:` block as the change it records."""
    conn.execute("INSERT INTO audit_logs (actor, action, target, timestamp) VALUES (?,?,?,?)",
                 (actor, action, target, time.time()))


def purge_old(conn, days=RETENTION_DAYS):
    """Retention: delete events older than `days`. Returns how many were removed."""
    with conn:
        n = conn.execute("DELETE FROM events WHERE timestamp < ?", (time.time() - days * 86400,)).rowcount
        if n:
            audit(conn, "system", "purge_events", f"{n} events older than {days} days")
    return n


def backup(conn, dest_dir=None):
    dest_dir = Path(dest_dir or Path(DB_PATH).parent / "backups")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"smartgaurd-{time.strftime('%Y%m%d-%H%M%S')}.db"
    out = sqlite3.connect(dest)
    with out:
        conn.backup(out)
    out.close()
    return dest


def add_person(conn, name, phone, embeddings, qualities, role="resident", flat_no=None, actor="cli"):
    now = time.time()
    with conn:
        pid = conn.execute(
            "INSERT INTO persons (name, phone, role, flat_no, created_at) VALUES (?,?,?,?,?)",
            (name, phone, role, flat_no, now)).lastrowid
        conn.execute("INSERT INTO consents (person_id, version, accepted_at) VALUES (?,?,?)",
                     (pid, CONSENT_VERSION, now))
        conn.executemany(
            "INSERT INTO face_embeddings (person_id, vector, quality_score, created_at) VALUES (?,?,?,?)",
            [(pid, e.astype(np.float32).tobytes(), q, now) for e, q in zip(embeddings, qualities)])
        audit(conn, actor, "enroll_person", f"person #{pid}, consent {CONSENT_VERSION}")
    return pid


def add_embeddings(conn, pid, embeddings, qualities, actor="cli"):
    """Extra face samples for someone already enrolled (their consent already covers it)."""
    now = time.time()
    with conn:
        conn.executemany(
            "INSERT INTO face_embeddings (person_id, vector, quality_score, created_at) VALUES (?,?,?,?)",
            [(pid, e.astype(np.float32).tobytes(), q, now) for e, q in zip(embeddings, qualities)])
        audit(conn, actor, "add_face_samples", f"person #{pid}, {len(embeddings)} sample(s)")


def delete_person(conn, pid, actor="cli"):
    """Right to delete: removes the person, embeddings and their events; marks consent withdrawn."""
    with conn:
        conn.execute("UPDATE consents SET withdrawn_at=? WHERE person_id=? AND withdrawn_at IS NULL",
                     (time.time(), pid))
        deleted = conn.execute("DELETE FROM persons WHERE id=?", (pid,)).rowcount > 0
        if deleted:
            audit(conn, actor, "delete_person", f"person #{pid}")
        return deleted


def load_gallery(conn):
    rows = conn.execute("SELECT person_id, vector FROM face_embeddings").fetchall()
    names = dict(conn.execute("SELECT id, name FROM persons"))
    if not rows:
        return np.empty((0, 128), np.float32), np.empty(0, int), names
    ids = np.array([r[0] for r in rows])
    vecs = np.stack([np.frombuffer(r[1], np.float32) for r in rows])
    return vecs, ids, names


def log_event(conn, camera_id, etype, person_id=None, confidence=None, ts=None):
    with conn:
        conn.execute("INSERT INTO events (camera_id, person_id, type, confidence, timestamp) VALUES (?,?,?,?,?)",
                     (camera_id, person_id, etype, confidence, ts or time.time()))


def add_camera(conn, name, source, zone="gate", direction="both", actor="cli"):
    with conn:
        cid = conn.execute("INSERT INTO cameras (name, source, zone, direction, created_at) VALUES (?,?,?,?,?)",
                           (name, source, zone, direction, time.time())).lastrowid
        audit(conn, actor, "add_camera", f"camera #{cid}")
        return cid


def get_camera(conn, cid):
    row = conn.execute("SELECT id, name, source, zone, direction FROM cameras WHERE id=?", (cid,)).fetchone()
    return dict(zip(("id", "name", "source", "zone", "direction"), row)) if row else None


def delete_camera(conn, cid, actor="cli"):
    with conn:
        deleted = conn.execute("DELETE FROM cameras WHERE id=?", (cid,)).rowcount > 0
        conn.execute("DELETE FROM camera_status WHERE camera_id=?", (cid,))
        if deleted:
            audit(conn, actor, "delete_camera", f"camera #{cid}")
        return deleted


def mask_source(source):
    """Hide the password in rtsp://user:pass@host URLs before showing them."""
    return re.sub(r"//([^:/@]+):[^@/]*@", r"//\1:****@", source)


def inside_now(conn):
    """People whose latest entry/exit event is an entry: [(person_id, name, entered_at, camera_name)]."""
    return conn.execute("""
        SELECT p.id, p.name, ev.timestamp, COALESCE(c.name, ev.camera_id)
        FROM events ev JOIN persons p ON p.id = ev.person_id LEFT JOIN cameras c ON c.id = ev.camera_id
        WHERE ev.id IN (SELECT MAX(id) FROM events WHERE type IN ('entry','exit') GROUP BY person_id)
          AND ev.type = 'entry'
        ORDER BY ev.timestamp DESC""").fetchall()


# ---------- vision ----------

def ensure_models():
    MODELS.mkdir(exist_ok=True)
    for path, url in MODEL_URLS.items():
        if not path.exists():
            print(f"Downloading {path.name} ...")
            urllib.request.urlretrieve(url, path)


class FaceEngine:
    def __init__(self):
        ensure_models()
        self.detector = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), 0.9)
        self.recognizer = cv2.FaceRecognizerSF.create(str(SFACE), "")

    def detect(self, img):
        h, w = img.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(img)
        return [] if faces is None else list(faces)

    def embed(self, img, face):
        """Returns (unit-length 128-d embedding, sharpness of the aligned crop)."""
        crop = self.recognizer.alignCrop(img, face)
        sharpness = cv2.Laplacian(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
        feat = self.recognizer.feature(crop).flatten()
        return feat / np.linalg.norm(feat), sharpness


def match(vecs, ids, emb, threshold=MATCH_THRESHOLD):
    """Best (person_id, score); person_id is None when nobody clears the threshold. Unknown is a valid answer."""
    if len(vecs) == 0:
        return None, 0.0
    sims = vecs @ emb
    best = int(np.argmax(sims))
    score = float(sims[best])
    return (int(ids[best]) if score >= threshold else None), score


def quality_check(face, sharpness):
    if min(face[2], face[3]) < MIN_FACE_PX:
        return "face too small - move closer"
    if sharpness < MIN_SHARPNESS:
        return "too blurry - hold still / add light"
    return None


def speak(text):
    if sys.platform == "win32":
        text = text.replace("'", "''")
        subprocess.Popen(["powershell", "-NoProfile", "-Command",
                          "Add-Type -AssemblyName System.Speech; "
                          f"(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{text}')"],
                         creationflags=subprocess.CREATE_NO_WINDOW)


class Camera:
    """Reads on a background thread and keeps only the newest frame, so slow processing never builds lag.
    Reconnects when the stream drops (phones and CCTV do this often)."""

    def __init__(self, source):
        self.source = int(source) if str(source).isdigit() else source  # webcam index, RTSP or HTTP URL
        self.cap = self._open()
        if self.cap is None:
            sys.exit(f"Could not open camera {mask_source(str(source))!r}")
        self.frame, self.lock, self.fresh = None, threading.Lock(), threading.Event()
        self.running = self.online = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _open(self):
        cap = cv2.VideoCapture(self.source)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap if cap.isOpened() else None

    def _loop(self):
        while self.running:
            ok, frame = self.cap.read() if self.cap else (False, None)
            if ok:
                if not self.online:
                    log.info("Camera %s back online", mask_source(str(self.source)))
                    self.online = True
                with self.lock:
                    self.frame = frame
                self.fresh.set()
                continue
            if self.online:  # log once per outage, not every retry
                log.warning("Camera %s lost, reconnecting...", mask_source(str(self.source)))
                self.online = False
            if self.cap:
                self.cap.release()
            time.sleep(RECONNECT_DELAY)
            self.cap = self._open()

    def read(self, timeout=1.0):
        """Newest frame not yet returned, or None if nothing new arrived within timeout."""
        if not self.fresh.wait(timeout):
            return None
        with self.lock:
            self.fresh.clear()
            return self.frame

    def release(self):
        self.running = False
        self.thread.join(timeout=RECONNECT_DELAY + 1)
        if self.cap:
            self.cap.release()


def shrink(frame):
    h, w = frame.shape[:2]
    if w <= PROCESS_WIDTH:
        return frame
    return cv2.resize(frame, (PROCESS_WIDTH, round(h * PROCESS_WIDTH / w)), interpolation=cv2.INTER_AREA)


# ---------- commands ----------

def capture_from_camera(engine, source, shots):
    cam = Camera(source)
    samples, msg = [], "SPACE = capture, Q = finish"
    while len(samples) < shots:
        frame = cam.read()
        if frame is None:
            continue
        frame = shrink(frame)
        faces = engine.detect(frame)
        view = frame.copy()
        for f in faces:
            x, y, w, h = map(int, f[:4])
            cv2.rectangle(view, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cv2.putText(view, f"{len(samples)}/{shots}  {msg}", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
        cv2.imshow("SmartGaurd enroll", view)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            break
        if key == ord(" "):
            if len(faces) != 1:
                msg = "need exactly one face"
                continue
            emb, sharp = engine.embed(frame, faces[0])
            msg = quality_check(faces[0], sharp) or "captured - turn head slightly"
            if msg.startswith("captured"):
                samples.append((emb, sharp))
    cam.release()
    cv2.destroyAllWindows()
    return samples


def samples_from_images(engine, images):
    """images: [(label, BGR array or None)] -> (samples, ["label: why skipped"])."""
    samples, skipped = [], []
    for label, img in images:
        if img is None:
            skipped.append(f"{label}: cannot read image")
            continue
        faces = engine.detect(img)
        if len(faces) != 1:
            skipped.append(f"{label}: found {len(faces)} faces, need exactly 1")
            continue
        emb, sharp = engine.embed(img, faces[0])
        problem = quality_check(faces[0], sharp)
        if problem:
            skipped.append(f"{label}: {problem}")
            continue
        samples.append((emb, sharp))
    return samples, skipped


def capture_from_photos(engine, paths):
    samples, skipped = samples_from_images(engine, [(p, cv2.imread(p)) for p in paths])
    for s in skipped:
        print(f"  skip {s}")
    return samples


def cmd_enroll(args):
    if not re.fullmatch(PHONE_RE, args.phone):
        sys.exit("Phone must be 10-15 digits, optional leading +")
    if not args.consent:
        sys.exit("No consent = not enrolled. Re-run with --consent once the person has agreed.")
    engine = FaceEngine()
    samples = capture_from_photos(engine, args.photo) if args.photo else capture_from_camera(engine, args.camera, args.shots)
    if not samples:
        sys.exit("No usable face samples - nothing saved.")
    conn = connect()
    pid = add_person(conn, args.name.strip(), args.phone, [s[0] for s in samples], [s[1] for s in samples],
                     args.role, args.flat)
    print(f"Enrolled #{pid} {args.name} with {len(samples)} sample(s). Photos were not stored.")


def cmd_run(args):
    engine = FaceEngine()
    conn = connect()
    vecs, ids, names = load_gallery(conn)
    if args.camera_id:
        cfg = get_camera(conn, args.camera_id)
        if not cfg:
            sys.exit(f"No camera #{args.camera_id}. Add it in the admin app first.")
    else:
        cfg = {"id": args.camera, "name": f"camera {args.camera}", "source": args.camera, "direction": "both"}
    camera_id, recognized_type = str(cfg["id"]), DIRECTION_EVENT[cfg["direction"]]
    window = f"SmartGaurd - {cfg['name']}"
    setup_logging(f"camera-{args.camera_id}" if args.camera_id else "camera-adhoc")
    log.info("[%s] v%s started, %d people loaded.", cfg["name"], __version__, len(set(ids.tolist())))
    cam = Camera(cfg["source"])
    live = live_path(cfg["id"]) if args.camera_id else None   # only saved cameras feed the admin app
    if live:
        live.parent.mkdir(parents=True, exist_ok=True)
    hits, last_greet, last_unknown, loaded_at, purged_at = {}, {}, 0.0, time.time(), 0.0
    fps, last_frame_at, live_at, beat_at = 0.0, time.time(), 0.0, 0.0
    try:
        while True:
            frame = cam.read()
            now = time.time()
            if live and now - beat_at > HEARTBEAT:
                set_camera_status(conn, cfg["id"], cam.online, fps)
                beat_at = now
            if frame is None:
                continue
            frame = shrink(frame)
            fps = 0.9 * fps + 0.1 / max(now - last_frame_at, 1e-3)
            last_frame_at = now
            if now - loaded_at > GALLERY_RELOAD:  # pick up enrollments/deletions from the admin app
                vecs, ids, names = load_gallery(conn)
                loaded_at = now
            if now - purged_at > PURGE_INTERVAL:
                purge_old(conn)
                purged_at = now
            for face in engine.detect(frame):
                emb, _ = engine.embed(frame, face)
                pid, score = match(vecs, ids, emb)
                x, y, w, h = map(int, face[:4])
                if pid is None:
                    label, color = "Unknown", (12, 65, 194)      # BGR of the app's orange
                    if now - last_unknown > UNKNOWN_LOG_COOLDOWN:
                        log_event(conn, camera_id, "unknown", confidence=score)
                        last_unknown = now
                else:
                    label, color = names[pid], (201, 99, 37)      # BGR of the app's blue
                    # NOTE: votes keyed by person, not by tracked face; add a tracker when multi-face scenes matter
                    hits[pid] = [t for t in hits.get(pid, []) if now - t < VOTE_WINDOW] + [now]
                    if len(hits[pid]) >= VOTES_NEEDED and now - last_greet.get(pid, 0) > GREET_COOLDOWN:
                        last_greet[pid] = now
                        log_event(conn, camera_id, recognized_type, pid, score)
                        log.info("[%s] %s: person #%d (%.2f)", cfg["name"], recognized_type, pid, score)
                        if not args.mute:
                            speak(f"Hello, {label}")
                cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
                cv2.putText(frame, label, (x, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
            if live and now - live_at > LIVE_INTERVAL:
                write_live(live, frame)
                live_at = now
            if not args.headless:
                cv2.putText(frame, f"{fps:.1f} FPS", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 0), 2)
                cv2.imshow(window, frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
    finally:
        cam.release()
        cv2.destroyAllWindows()
        if live:
            live.unlink(missing_ok=True)
            set_camera_status(conn, cfg["id"], False, 0.0)


def cmd_serve(args):
    """One process per camera, so one bad stream can't take the others down. Crashed ones are restarted,
    and cameras added or removed on the admin page are picked up without restarting."""
    setup_logging("serve")
    conn = connect()
    extra = (["--mute"] if args.mute else []) + ([] if args.windows else ["--headless"])
    cmd = lambda cid: [sys.executable, __file__, "run", "--camera-id", str(cid)] + extra
    procs, started_at, closed = {}, {}, set()   # closed = user pressed Q; stays closed until serve restarts

    def stop(cid):  # a terminated process can't clean up after itself on Windows
        procs.pop(cid).terminate()
        live_path(cid).unlink(missing_ok=True)
        with conn:
            conn.execute("DELETE FROM camera_status WHERE camera_id=?", (cid,))

    log.info("SmartGaurd v%s camera service running. Manage cameras in the admin app. Ctrl+C to stop.", __version__)
    try:
        while True:
            wanted = {r[0] for r in conn.execute("SELECT id FROM cameras")}
            for cid in set(procs) - wanted:
                log.info("Camera #%d removed, stopping it", cid)
                stop(cid)
            for cid, p in list(procs.items()):
                code = p.poll()
                if code == 0:
                    log.info("Camera #%d closed by user", cid)
                    closed.add(cid)
                    del procs[cid]
                elif code is not None:
                    log.warning("Camera #%d stopped (exit %s), restarting in %.0fs", cid, code, RESTART_DELAY)
                    del procs[cid]
            for cid in wanted - set(procs) - closed:
                if time.time() - started_at.get(cid, 0) > RESTART_DELAY:
                    log.info("Starting camera #%d", cid)
                    procs[cid], started_at[cid] = subprocess.Popen(cmd(cid)), time.time()
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        for cid in list(procs):
            stop(cid)


def cmd_cameras(args):
    conn = connect()
    rows = conn.execute("SELECT id, name, zone, direction, source FROM cameras ORDER BY id").fetchall()
    if not rows:
        print("No cameras yet. Add them in the admin app.")
    for cid, name, zone, direction, source in rows:
        print(f"#{cid:<3} {name:<16} {zone:<6} {direction:<5} {mask_source(source)}")


def cmd_list(args):
    conn = connect()
    rows = conn.execute("""SELECT p.id, p.name, p.phone, p.role, p.flat_no, COUNT(e.id)
                           FROM persons p LEFT JOIN face_embeddings e ON e.person_id = p.id
                           GROUP BY p.id ORDER BY p.id""").fetchall()
    if not rows:
        print("Nobody enrolled yet.")
    for pid, name, phone, role, flat, n in rows:
        print(f"#{pid:<4} {name:<20} {phone:<15} {role:<9} flat={flat or '-':<6} samples={n}")


def cmd_delete(args):
    conn = connect()
    print(f"Deleted #{args.id}." if delete_person(conn, args.id) else f"No person #{args.id}.")


def cmd_events(args):
    conn = connect()
    for ts, cam, etype, name, conf in conn.execute(
            """SELECT ev.timestamp, COALESCE(c.name, ev.camera_id), ev.type, p.name, ev.confidence FROM events ev
               LEFT JOIN persons p ON p.id = ev.person_id LEFT JOIN cameras c ON c.id = ev.camera_id
               ORDER BY ev.id DESC LIMIT ?""", (args.limit,)):
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))}  {cam:<16} {etype:<10} "
              f"{name or '-':<20} {'' if conf is None else f'{conf:.2f}'}")


def selftest():
    rng = np.random.default_rng(0)
    unit = lambda v: v / np.linalg.norm(v)
    conn = connect(":memory:")
    a, b = unit(rng.normal(size=128)), unit(rng.normal(size=128))
    pa = add_person(conn, "Rahul", "9876543210", [a], [100.0])
    pb = add_person(conn, "Priya", "9876543211", [b], [100.0])
    vecs, ids, _ = load_gallery(conn)
    assert match(vecs, ids, unit(a + 0.05 * rng.normal(size=128)))[0] == pa
    assert match(vecs, ids, unit(b + 0.05 * rng.normal(size=128)))[0] == pb
    assert match(vecs, ids, unit(rng.normal(size=128)))[0] is None, "stranger must be Unknown"
    log_event(conn, "0", "recognized", pa, 0.9)
    assert delete_person(conn, pa)
    assert conn.execute("SELECT COUNT(*) FROM face_embeddings WHERE person_id=?", (pa,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events WHERE person_id=?", (pa,)).fetchone()[0] == 0
    assert conn.execute("SELECT withdrawn_at FROM consents WHERE person_id=?", (pa,)).fetchone()[0] is not None
    assert quality_check([0, 0, 40, 40], 500) and quality_check([0, 0, 120, 120], 10)
    assert quality_check([0, 0, 120, 120], 500) is None

    gate_in, gate_out = add_camera(conn, "Gate in", "0", "gate", "in"), add_camera(conn, "Gate out", "1", "gate", "out")
    pc = add_person(conn, "Asha", "9876543212", [a], [100.0])
    log_event(conn, str(gate_in), "entry", pb, 0.8, ts=1)
    log_event(conn, str(gate_in), "entry", pc, 0.8, ts=2)
    log_event(conn, str(gate_out), "exit", pc, 0.8, ts=3)
    log_event(conn, str(gate_in), "unknown", None, 0.1, ts=4)
    assert [(r[1], r[3]) for r in inside_now(conn)] == [("Priya", "Gate in")], inside_now(conn)
    assert mask_source("rtsp://admin:Admin%40123@10.0.0.5:554/x") == "rtsp://admin:****@10.0.0.5:554/x"
    assert mask_source("http://192.168.1.5:8080/video") == "http://192.168.1.5:8080/video"
    assert delete_camera(conn, gate_out) and get_camera(conn, gate_out) is None

    log_event(conn, str(gate_in), "entry", pb, 0.8)  # recent: must survive the purge
    assert purge_old(conn, days=1) == 4 and conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_logs ORDER BY id")]
    assert actions == ["enroll_person", "enroll_person", "delete_person", "add_camera", "add_camera",
                       "enroll_person", "delete_camera", "purge_events"], actions
    assert not conn.execute("SELECT 1 FROM audit_logs WHERE target LIKE '%Rahul%'").fetchone()
    print("selftest OK")


def cmd_backup(args):
    print(f"Backup written to {backup(connect())}\nIt contains face data - store it somewhere safe.")


def main():
    ap = argparse.ArgumentParser(description=f"SmartGaurd {__version__}")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("enroll", help="register a consenting person")
    e.add_argument("--name", required=True)
    e.add_argument("--phone", required=True)
    e.add_argument("--role", default="resident", choices=ROLES)
    e.add_argument("--flat")
    e.add_argument("--photo", nargs="+", help="photo files; omit to capture from the camera")
    e.add_argument("--camera", default="0", help="webcam index or RTSP URL")
    e.add_argument("--shots", type=int, default=5)
    e.add_argument("--consent", action="store_true", help="person has given consent (required)")
    e.set_defaults(func=cmd_enroll)

    r = sub.add_parser("run", help="live recognition")
    r.add_argument("--camera", default="0", help="webcam index or RTSP URL (ad-hoc, not saved)")
    r.add_argument("--camera-id", type=int, help="saved camera from the admin page")
    r.add_argument("--mute", action="store_true")
    r.add_argument("--headless", action="store_true", help="no window; view it in the admin app instead")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("serve", help="run every saved camera, restarting any that crash")
    s.add_argument("--mute", action="store_true")
    s.add_argument("--windows", action="store_true", help="also open a desktop window per camera")
    s.set_defaults(func=cmd_serve)
    sub.add_parser("cameras", help="list saved cameras").set_defaults(func=cmd_cameras)

    sub.add_parser("list", help="list enrolled people").set_defaults(func=cmd_list)
    d = sub.add_parser("delete", help="delete a person and all their data")
    d.add_argument("id", type=int)
    d.set_defaults(func=cmd_delete)
    ev = sub.add_parser("events", help="show recent events")
    ev.add_argument("--limit", type=int, default=20)
    ev.set_defaults(func=cmd_events)
    sub.add_parser("backup", help="copy the database to data/backups").set_defaults(func=cmd_backup)
    sub.add_parser("selftest").set_defaults(func=lambda a: selftest())

    args = ap.parse_args()
    try:
        args.func(args)
    except Exception:
        log.exception("Fatal error in '%s'", args.cmd)  # reaches the log file, not just the console
        sys.exit(1)


if __name__ == "__main__":
    main()
