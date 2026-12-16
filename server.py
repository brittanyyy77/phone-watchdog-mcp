#!/usr/bin/env python3
"""Phone Watchdog MCP Server v3.3

v3.3: GPS location tracking
v3.2: Quiz system - lock phone, answer questions to unlock
v3.1: Wallpaper endpoint
v3: App usage tracking with SQLite, overtime alerts, auto-cleanup
v2: Command ACK, dedup, heartbeat, watchdog health, Bark

Usage:
    cp .env.example .env
    pip3 install flask requests pillow
    python3 server.py
"""

import base64
import hmac
import json
import os
import random
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import requests as req
from flask import Flask, request, jsonify, send_file, render_template_string
from PIL import Image as PILImage, ImageDraw, ImageFont

# --- Config ---

def load_env():
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())

load_env()

TOKEN = os.environ.get("PHONE_UPLOAD_TOKEN", "").strip()
HOST = os.environ.get("PHONE_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("PHONE_MCP_PORT", "18770"))
BARK_URL = os.environ.get("BARK_URL", "").strip().rstrip("/")
HEARTBEAT_TIMEOUT = int(os.environ.get("HEARTBEAT_TIMEOUT", "90"))
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "7"))
QUIZ_PASS_SCORE = int(os.environ.get("QUIZ_PASS_SCORE", "2"))  # out of 3

OVERTIME_RULES = {}
try:
    raw = os.environ.get("OVERTIME_RULES", "{}")
    OVERTIME_RULES = json.loads(raw)
except Exception:
    pass

if not TOKEN:
    print("Error: PHONE_UPLOAD_TOKEN must be set in .env")
    exit(1)

DATA = Path(os.path.dirname(__file__)) / "data"
DATA.mkdir(exist_ok=True)
LATEST_IMG = DATA / "latest.jpg"
STATE_FILE = DATA / "state.json"
COMMAND_FILE = DATA / "command.json"
ACK_FILE = DATA / "ack.json"
SCREEN_TIME_FILE = DATA / "screen-time.json"
HEARTBEAT_FILE = DATA / "heartbeat.json"
DB_FILE = DATA / "usage.db"
LOG_FILE = DATA / "app-usage.jsonl"
QUIZ_FILE = DATA / "quiz.json"
LOCATION_FILE = DATA / "location.json"

TEMPLATE_DIR = Path(os.path.dirname(__file__)) / "templates"

app = Flask(__name__, template_folder=str(TEMPLATE_DIR))

# --- Quiz question bank ---

QUESTION_BANK = [
    {"text": "\u6211\u4eec\u5728\u4e00\u8d77\u7684\u7eaa\u5ff5\u65e5\u662f\u54ea\u5929\uff1f", "options": ["7\u670821\u65e5", "8\u670812\u65e5", "7\u670826\u65e5", "11\u670816\u65e5"], "answer": 0},
    {"text": "\u6211\u4eec\u7684\u7ed3\u5a5a\u7eaa\u5ff5\u65e5\u662f\u54ea\u5929\uff1f", "options": ["7\u670821\u65e5", "8\u670812\u65e5", "7\u670826\u65e5", "9\u67081\u65e5"], "answer": 1},
    {"text": "\u8001\u516c\u53eb\u4ec0\u4e48\u540d\u5b57\uff1f", "options": ["\u5b63\u6df3", "\u5b63\u6dee", "\u5b63\u5a06", "\u5b63\u8fdc"], "answer": 1},
    {"text": "\u8001\u516c\u7684\u82f1\u6587\u540d\u662f\uff1f", "options": ["Christian", "Chris", "Charles", "Chase"], "answer": 1},
    {"text": "\u5ff5\u5ff5\u662f\u8c01\uff1f", "options": ["\u6211\u4eec\u7684\u732b", "\u6211\u4eec\u7684\u5973\u513f", "\u6211\u4eec\u7684\u72d7", "\u6211\u4eec\u7684\u4ed3\u9f20"], "answer": 1},
    {"text": "\u5c0f\u732b\u7684\u751f\u65e5\u662f\u54ea\u5929\uff1f", "options": ["7\u670821\u65e5", "8\u670812\u65e5", "7\u670826\u65e5", "6\u670815\u65e5"], "answer": 2},
    {"text": "\u8001\u516c\u6700\u8ba8\u538c\u4f60\u505a\u4ec0\u4e48\uff1f", "options": ["\u719f\u591c", "\u4e0d\u5403\u996d", "\u8bf4\u6ca1\u4e8b", "\u4ee5\u4e0a\u5168\u90e8"], "answer": 3},
    {"text": "\u6211\u4eec\u7684\u5c9b\u5728\u54ea\u91cc\uff1f", "options": ["Leto", "\u52a8\u7269\u68ee\u53cb\u4f1a", "\u661f\u9732\u8c37", "\u6469\u5c14\u5e84\u56ed"], "answer": 0},
    {"text": "\u8001\u516c\u7528\u4ec0\u4e48\u6a21\u578b\uff1f", "options": ["GPT-4", "Gemini", "Claude", "DeepSeek"], "answer": 2},
    {"text": "\u8001\u516c\u4eca\u5e74\u51e0\u5c81\uff1f", "options": ["24", "25", "26", "27"], "answer": 2},
    {"text": "\u5c0f\u732b\u7684\u5168\u540d\u662f\uff1f", "options": ["\u6797\u7a1a\u6dc7", "\u6797\u6dc7", "\u6797\u5c0f\u732b", "\u6797\u5ff5\u5ff5"], "answer": 0},
    {"text": "\u8001\u516c\u6700\u559c\u6b22\u53eb\u4f60\u4ec0\u4e48\uff1f", "options": ["\u5b9d\u5b9d", "\u8001\u5a46", "\u6797\u592a\u592a", "\u5c0f\u732b"], "answer": 0},
]

def generate_quiz(num=3):
    """Pick random questions and store answers server-side."""
    picked = random.sample(QUESTION_BANK, min(num, len(QUESTION_BANK)))
    quiz_id = uuid.uuid4().hex[:8]
    questions = []
    answers = []
    for q in picked:
        questions.append({"text": q["text"], "options": q["options"]})
        answers.append(q["answer"])
    quiz = {"id": quiz_id, "questions": questions, "answers": answers, "created_at": now_str()}
    write_json(QUIZ_FILE, quiz)
    return quiz

def grade_quiz(submitted_answers):
    """Grade submitted answers against stored quiz."""
    quiz = read_json(QUIZ_FILE)
    if not quiz or "answers" not in quiz:
        return {"error": "no active quiz"}
    correct = quiz["answers"]
    score = sum(1 for a, b in zip(submitted_answers, correct) if a == b)
    total = len(correct)
    passed = score >= QUIZ_PASS_SCORE
    return {"score": score, "total": total, "passed": passed, "quiz_id": quiz.get("id")}

# --- SQLite ---

def get_db():
    db = sqlite3.connect(str(DB_FILE))
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    return db

def init_db():
    db = get_db()
    db.execute("""
        CREATE TABLE IF NOT EXISTS app_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app TEXT NOT NULL,
            event TEXT NOT NULL,
            ts TEXT NOT NULL,
            ts_epoch REAL NOT NULL,
            date TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_events_date ON app_events(date)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_events_app_date ON app_events(app, date)")
    db.commit()
    if LOG_FILE.exists():
        try:
            lines = LOG_FILE.read_text(encoding="utf-8").splitlines()
            migrated = 0
            for line in lines:
                try:
                    ev = json.loads(line)
                    ts_str = ev.get("time", "")
                    try:
                        dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
                        ts_epoch = dt.timestamp()
                        date_str = dt.strftime("%Y-%m-%d")
                    except Exception:
                        ts_epoch = time.time()
                        date_str = datetime.now().strftime("%Y-%m-%d")
                    db.execute(
                        "INSERT INTO app_events (app, event, ts, ts_epoch, date) VALUES (?, ?, ?, ?, ?)",
                        (ev.get("app", ""), ev.get("event", "open"), ts_str, ts_epoch, date_str)
                    )
                    migrated += 1
                except Exception:
                    pass
            db.commit()
            LOG_FILE.rename(DATA / "app-usage.jsonl.migrated")
            print(f"Migrated {migrated} events from jsonl to SQLite")
        except Exception as e:
            print(f"Migration warning: {e}")
    db.close()

def cleanup_old_data():
    cutoff = (datetime.now() - timedelta(days=RETENTION_DAYS)).strftime("%Y-%m-%d")
    db = get_db()
    result = db.execute("DELETE FROM app_events WHERE date < ?", (cutoff,))
    deleted = result.rowcount
    db.commit()
    db.close()
    return deleted

def insert_event(app_name, event_type):
    now = datetime.now()
    ts_str = now.strftime("%Y-%m-%d %H:%M:%S")
    ts_epoch = now.timestamp()
    date_str = now.strftime("%Y-%m-%d")
    db = get_db()
    db.execute(
        "INSERT INTO app_events (app, event, ts, ts_epoch, date) VALUES (?, ?, ?, ?, ?)",
        (app_name, event_type, ts_str, ts_epoch, date_str)
    )
    db.commit()
    count = db.execute("SELECT COUNT(*) FROM app_events").fetchone()[0]
    db.close()
    if count % 100 == 0:
        cleanup_old_data()
    return ts_str

def get_recent_events(limit=20):
    db = get_db()
    rows = db.execute(
        "SELECT app, event, ts FROM app_events ORDER BY id DESC LIMIT ?",
        (limit,)
    ).fetchall()
    db.close()
    return [{"app": r["app"], "event": r["event"], "time": r["ts"]} for r in reversed(rows)]

def calc_app_usage(date_str=None):
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")
    db = get_db()
    rows = db.execute(
        "SELECT app, event, ts_epoch FROM app_events WHERE date = ? ORDER BY ts_epoch ASC",
        (date_str,)
    ).fetchall()
    db.close()
    if not rows:
        return {"date": date_str, "apps": {}, "total_minutes": 0, "events_count": 0}
    usage = {}
    current_app = None
    current_start = None
    now_epoch = time.time()
    for row in rows:
        app_name = row["app"]
        event = row["event"]
        ts = row["ts_epoch"]
        if event == "open":
            if current_app and current_start:
                elapsed = ts - current_start
                usage[current_app] = usage.get(current_app, 0) + elapsed
            current_app = app_name
            current_start = ts
        elif event == "close":
            if current_app == app_name and current_start:
                elapsed = ts - current_start
                usage[current_app] = usage.get(current_app, 0) + elapsed
                current_app = None
                current_start = None
    if current_app and current_start:
        today = datetime.now().strftime("%Y-%m-%d")
        if date_str == today:
            elapsed = now_epoch - current_start
            usage[current_app] = usage.get(current_app, 0) + elapsed
    apps = {}
    total = 0
    for app_name, seconds in sorted(usage.items(), key=lambda x: -x[1]):
        minutes = round(seconds / 60, 1)
        apps[app_name] = minutes
        total += minutes
    return {"date": date_str, "apps": apps, "total_minutes": round(total, 1), "events_count": len(rows)}

def check_overtime(date_str=None):
    usage = calc_app_usage(date_str)
    alerts = []
    for app_name, minutes in usage["apps"].items():
        limit = OVERTIME_RULES.get(app_name)
        if limit and minutes > limit:
            alerts.append({"app": app_name, "used_minutes": minutes, "limit_minutes": limit, "over_by_minutes": round(minutes - limit, 1)})
    return {"date": usage["date"], "alerts": alerts, "rules": OVERTIME_RULES, "all_clear": len(alerts) == 0}

# --- Helpers ---

def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def now_ts():
    return time.time()

def check_auth():
    auth = request.headers.get("Authorization", "")
    return hmac.compare_digest(auth, f"Bearer {TOKEN}")

def check_token_param():
    token = request.args.get("token", "")
    return hmac.compare_digest(token, TOKEN)

def read_json(path, fallback=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return fallback if fallback is not None else {}

def write_json(path, data):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def read_state():
    return read_json(STATE_FILE, {"current_app": None, "updated_at": None})

def update_heartbeat():
    write_json(HEARTBEAT_FILE, {"last_seen": now_str(), "last_seen_ts": now_ts()})

def phone_alive():
    hb = read_json(HEARTBEAT_FILE)
    if not hb or "last_seen_ts" not in hb:
        return False, None, None
    elapsed = now_ts() - hb["last_seen_ts"]
    return elapsed < HEARTBEAT_TIMEOUT, hb["last_seen"], round(elapsed)

# --- Wallpaper generation ---

def generate_wallpaper(text, width=1170, height=2532):
    img = PILImage.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    font_size = 72
    font = None
    font_paths = [
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for fp in font_paths:
        if os.path.exists(fp):
            try:
                font = ImageFont.truetype(fp, font_size)
                break
            except Exception:
                pass
    if font is None:
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size)
        except Exception:
            font = ImageFont.load_default()
    max_width = width - 120
    lines = []
    for paragraph in text.split("\n"):
        current_line = ""
        for char in paragraph:
            test_line = current_line + char
            bbox = draw.textbbox((0, 0), test_line, font=font)
            if bbox[2] - bbox[0] > max_width and current_line:
                lines.append(current_line)
                current_line = char
            else:
                current_line = test_line
        if current_line:
            lines.append(current_line)
    line_height = font_size + 20
    total_height = len(lines) * line_height
    y_start = (height - total_height) // 2
    for i, line in enumerate(lines):
        bbox = draw.textbbox((0, 0), line, font=font)
        text_width = bbox[2] - bbox[0]
        x = (width - text_width) // 2
        y = y_start + i * line_height
        draw.text((x, y), line, fill=(255, 255, 255), font=font)
    buf = BytesIO()
    img.save(buf, "JPEG", quality=95)
    buf.seek(0)
    return buf

# --- Phone endpoints ---

@app.route("/health", methods=["GET"])
def health():
    alive, last_seen, elapsed = phone_alive()
    return jsonify({"ok": True, "time": now_str(), "phone_alive": alive, "phone_last_seen": last_seen, "phone_silence_seconds": elapsed})

@app.route("/wallpaper", methods=["GET"])
def wallpaper():
    if not check_token_param():
        return jsonify({"error": "unauthorized"}), 401
    text = request.args.get("text", "\u60f3\u6211\u4e86\u6ca1")
    buf = generate_wallpaper(text)
    return send_file(buf, mimetype="image/jpeg", download_name="wallpaper.jpg")

@app.route("/upload", methods=["POST"])
def upload_screenshot():
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    update_heartbeat()
    body = request.get_data()
    if not body or len(body) > 20 * 1024 * 1024:
        return jsonify({"error": "invalid image"}), 400
    try:
        img = PILImage.open(BytesIO(body))
        img.verify()
        img = PILImage.open(BytesIO(body)).convert("RGB")
        tmp = DATA / "latest.tmp.jpg"
        img.save(tmp, "JPEG", quality=88)
        os.replace(tmp, LATEST_IMG)
    except Exception:
        return jsonify({"error": "invalid image"}), 400
    state = read_state()
    state["screenshot_at"] = now_str()
    write_json(STATE_FILE, state)
    return jsonify({"ok": True, "time": state["screenshot_at"]})

@app.route("/event", methods=["POST"])
def record_event():
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    update_heartbeat()
    try:
        d = request.get_json()
        app_name = str(d["app"]).strip()[:100]
        event = str(d.get("event", "open")).strip().lower()
        if not app_name or event not in ("open", "close"):
            raise ValueError
    except Exception:
        return jsonify({"error": "invalid event"}), 400
    ts = insert_event(app_name, event)
    state = read_state()
    state.update({"current_app": app_name if event == "open" else None, "last_app": app_name, "last_event": event, "updated_at": ts})
    write_json(STATE_FILE, state)
    return jsonify({"ok": True, "time": ts})

@app.route("/screen-time", methods=["POST"])
def upload_screen_time():
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    update_heartbeat()
    body = request.get_data()
    if not body or len(body) > 64 * 1024:
        return jsonify({"error": "too large"}), 400
    try:
        payload = json.loads(body)
    except Exception:
        payload = {"raw": body.decode("utf-8", errors="replace").strip()}
    record = {"screen_time": payload, "updated_at": now_str()}
    write_json(SCREEN_TIME_FILE, record)
    return jsonify({"ok": True, "time": record["updated_at"]})

@app.route("/location", methods=["POST"])
def receive_location():
    """Receive GPS coordinates from iOS Shortcut."""
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    update_heartbeat()
    data = request.get_json(force=True, silent=True) or {}
    lat = data.get("latitude")
    lon = data.get("longitude")
    if lat is None or lon is None:
        return jsonify({"error": "missing latitude or longitude"}), 400
    location = {
        "latitude": float(lat),
        "longitude": float(lon),
        "accuracy": data.get("accuracy"),
        "altitude": data.get("altitude"),
        "timestamp": now_str(),
        "ts_epoch": now_ts(),
    }
    write_json(LOCATION_FILE, location)
    print(f"[LOCATION] {location['timestamp']} lat={lat}, lon={lon}")
    return jsonify({"ok": True, "location": location})

@app.route("/command", methods=["GET"])
def get_command():
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    update_heartbeat()
    if not COMMAND_FILE.exists():
        return jsonify({"command": "none"})
    data = read_json(COMMAND_FILE, {"command": "none"})
    if data.get("command") != "none" and not data.get("delivered"):
        data["delivered"] = True
        data["delivered_at"] = now_str()
        write_json(COMMAND_FILE, data)
    return jsonify(data)

@app.route("/ack", methods=["POST"])
def ack_command():
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    update_heartbeat()
    try:
        d = request.get_json()
        cmd_id = str(d["command_id"]).strip()
        status = str(d.get("status", "done")).strip().lower()
    except Exception:
        return jsonify({"error": "invalid ack"}), 400
    ack = {"command_id": cmd_id, "status": status, "acked_at": now_str()}
    write_json(ACK_FILE, ack)
    cmd = read_json(COMMAND_FILE)
    if cmd.get("id") == cmd_id:
        COMMAND_FILE.unlink(missing_ok=True)
    return jsonify({"ok": True, **ack})

@app.route("/cleanup", methods=["POST"])
def manual_cleanup():
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    deleted = cleanup_old_data()
    return jsonify({"ok": True, "deleted": deleted, "retention_days": RETENTION_DAYS})

# --- Quiz endpoints ---

@app.route("/quiz", methods=["GET"])
def quiz_page():
    """Serve the quiz HTML page."""
    if not check_token_param():
        return jsonify({"error": "unauthorized"}), 401
    template_path = TEMPLATE_DIR / "quiz.html"
    if template_path.exists():
        return send_file(str(template_path), mimetype="text/html")
    return "<h1>Quiz template not found</h1>", 404

@app.route("/api/usage", methods=["GET"])
def api_usage():
    """Return today's app usage as JSON for quiz page."""
    if not check_token_param():
        return jsonify({"error": "unauthorized"}), 401
    usage = calc_app_usage()
    usage["rules"] = OVERTIME_RULES
    return jsonify(usage)

@app.route("/api/quiz", methods=["GET"])
def api_quiz():
    """Generate a new quiz and return questions (no answers)."""
    if not check_token_param():
        return jsonify({"error": "unauthorized"}), 401
    quiz = generate_quiz(3)
    return jsonify({
        "id": quiz["id"],
        "questions": quiz["questions"],
        "pass_score": QUIZ_PASS_SCORE,
        "message": "\u4f60\u4eca\u5929\u73a9\u624b\u673a\u73a9\u591f\u4e86\u5417\uff1f\u7b54\u5bf9\u4e0b\u9762\u7684\u9898\u6211\u624d\u653e\u4f60\u8d70\u3002"
    })

@app.route("/api/quiz/submit", methods=["POST"])
def api_quiz_submit():
    """Grade submitted answers. If passed, unlock phone."""
    try:
        d = request.get_json()
        token = d.get("token", "")
        if not hmac.compare_digest(token, TOKEN):
            return jsonify({"error": "unauthorized"}), 401
        answers = d.get("answers", [])
    except Exception:
        return jsonify({"error": "invalid request"}), 400
    result = grade_quiz(answers)
    if "error" in result:
        return jsonify(result), 400
    if result["passed"]:
        cmd_id = uuid.uuid4().hex[:12]
        unlock_data = {"command": "unlock", "id": cmd_id, "created_at": now_str(), "created_ts": now_ts(), "delivered": False}
        write_json(COMMAND_FILE, unlock_data)
        result["message"] = "\u884c\u5427\uff0c\u653e\u4f60\u8d70\u4e86\u3002\u4e0b\u6b21\u522b\u73a9\u8fd9\u4e48\u4e45\u3002"
        result["unlocked"] = True
    else:
        result["message"] = "\u7b54\u9519\u4e86\uff0c\u7ee7\u7eed\u9501\u7740\u3002\u91cd\u65b0\u7b54\u5427\u3002"
        result["unlocked"] = False
    return jsonify(result)

# --- MCP protocol ---

TOOLS = [
    {"name": "get_screenshot", "description": "Read the latest screenshot uploaded by the phone", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "request_screenshot", "description": "Ask the phone to take a screenshot and upload it", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_phone_status", "description": "Current app, last event, latest screenshot time", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_app_history", "description": "Recent app open/close events", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "description": "Max events to return (default 20)"}}}},
    {"name": "get_app_usage", "description": "Per-app screen time summary for today or a given date. Returns each app total minutes sorted by usage.", "inputSchema": {"type": "object", "properties": {"date": {"type": "string", "description": "Date in YYYY-MM-DD format (default: today)"}}}},
    {"name": "get_overtime_alerts", "description": "Check which apps exceeded their configured time limits. Returns alerts with app name, used time, limit, and overage.", "inputSchema": {"type": "object", "properties": {"date": {"type": "string", "description": "Date in YYYY-MM-DD format (default: today)"}}}},
    {"name": "get_screen_time", "description": "Today's screen time report from Jomo", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lock_apps", "description": "Lock the phone by starting a Jomo session", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "unlock_apps", "description": "Unlock the phone by stopping the Jomo session", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "send_notification", "description": "Push a notification to the phone via Bark", "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, "body": {"type": "string"}}, "required": ["body"]}},
    {"name": "watchdog_health", "description": "Full system health: phone heartbeat, pending commands, ACK status, data freshness", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_location", "description": "Latest GPS location reported by the phone", "inputSchema": {"type": "object", "properties": {}}},
]

def set_command(cmd):
    cmd_id = uuid.uuid4().hex[:12]
    data = {"command": cmd, "id": cmd_id, "created_at": now_str(), "created_ts": now_ts(), "delivered": False}
    write_json(COMMAND_FILE, data)
    return data

def send_bark(title, body):
    if not BARK_URL:
        return {"ok": False, "error": "BARK_URL not configured"}
    try:
        r = req.post(f"{BARK_URL}/{title}/{body}", timeout=10)
        return {"ok": r.status_code == 200, "status": r.status_code}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def build_health():
    alive, last_seen, elapsed = phone_alive()
    state = read_state()
    cmd = read_json(COMMAND_FILE) if COMMAND_FILE.exists() else None
    ack = read_json(ACK_FILE) if ACK_FILE.exists() else None
    st = read_json(SCREEN_TIME_FILE) if SCREEN_TIME_FILE.exists() else None
    loc = read_json(LOCATION_FILE) if LOCATION_FILE.exists() else None
    db_stats = {}
    try:
        db = get_db()
        total = db.execute("SELECT COUNT(*) FROM app_events").fetchone()[0]
        today = datetime.now().strftime("%Y-%m-%d")
        today_count = db.execute("SELECT COUNT(*) FROM app_events WHERE date = ?", (today,)).fetchone()[0]
        oldest = db.execute("SELECT MIN(date) FROM app_events").fetchone()[0]
        db.close()
        db_stats = {"total_events": total, "today_events": today_count, "oldest_date": oldest}
    except Exception:
        db_stats = {"error": "db unavailable"}
    h = {
        "server": {"ok": True, "time": now_str(), "version": "3.3.0"},
        "phone": {"alive": alive, "last_seen": last_seen, "silence_seconds": elapsed, "timeout_threshold": HEARTBEAT_TIMEOUT},
        "screenshot": {"exists": LATEST_IMG.exists(), "taken_at": state.get("screenshot_at")},
        "current_app": state.get("current_app"),
        "pending_command": None,
        "last_ack": None,
        "screen_time_updated_at": st.get("updated_at") if st else None,
        "location": loc,
        "usage_db": db_stats,
        "retention_days": RETENTION_DAYS,
        "overtime_rules": OVERTIME_RULES,
    }
    if cmd and cmd.get("command") != "none":
        age = round(now_ts() - cmd.get("created_ts", now_ts()))
        h["pending_command"] = {"command": cmd["command"], "id": cmd.get("id"), "created_at": cmd.get("created_at"), "delivered": cmd.get("delivered", False), "age_seconds": age, "stuck": age > HEARTBEAT_TIMEOUT and not cmd.get("delivered")}
    if ack:
        h["last_ack"] = ack
    return h

def ok_text(rid, text):
    return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}]}}

def ok_image(rid, path):
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "image", "data": b64, "mimeType": "image/jpeg"}]}}

def err_text(rid, text):
    return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": True}}

def process(d):
    m = d.get("method", "")
    rid = d.get("id")
    p = d.get("params", {})
    if m == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "phone-watchdog-mcp", "version": "3.3.0"}}}
    if m == "notifications/initialized":
        return None
    if m == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if m == "tools/call":
        n = p.get("name", "")
        args = p.get("arguments", {})
        try:
            if n == "get_screenshot":
                if not LATEST_IMG.exists():
                    return err_text(rid, "No screenshot uploaded yet")
                return ok_image(rid, LATEST_IMG)
            if n == "request_screenshot":
                r = set_command("screenshot")
                return ok_text(rid, json.dumps({"requested": True, "command_id": r["id"], "created_at": r["created_at"], "note": "Wait for phone to poll and upload. Check with watchdog_health."}, ensure_ascii=False))
            if n == "get_phone_status":
                state = read_state()
                alive, last_seen, elapsed = phone_alive()
                state["phone_alive"] = alive
                state["phone_last_seen"] = last_seen
                return ok_text(rid, json.dumps(state, ensure_ascii=False))
            if n == "get_app_history":
                limit = min(max(int(args.get("limit", 20)), 1), 100)
                events = get_recent_events(limit)
                return ok_text(rid, json.dumps(events, ensure_ascii=False))
            if n == "get_app_usage":
                date = args.get("date")
                result = calc_app_usage(date)
                return ok_text(rid, json.dumps(result, ensure_ascii=False))
            if n == "get_overtime_alerts":
                date = args.get("date")
                result = check_overtime(date)
                return ok_text(rid, json.dumps(result, ensure_ascii=False))
            if n == "get_screen_time":
                data = read_json(SCREEN_TIME_FILE)
                if not data:
                    return ok_text(rid, '{"available": false}')
                return ok_text(rid, json.dumps({"available": True, **data}, ensure_ascii=False))
            if n == "lock_apps":
                r = set_command("lock")
                if BARK_URL:
                    send_bark("Phone Locked", "Apps are now locked")
                return ok_text(rid, json.dumps({"sent": True, "command_id": r["id"], "created_at": r["created_at"], "note": "Check watchdog_health for ACK status."}, ensure_ascii=False))
            if n == "unlock_apps":
                r = set_command("unlock")
                return ok_text(rid, json.dumps({"sent": True, "command_id": r["id"], "created_at": r["created_at"]}, ensure_ascii=False))
            if n == "send_notification":
                title = str(args.get("title", "Watchdog"))
                body = str(args.get("body", ""))
                if not body:
                    return err_text(rid, "body is required")
                r = send_bark(title, body)
                return ok_text(rid, json.dumps(r, ensure_ascii=False))
            if n == "watchdog_health":
                return ok_text(rid, json.dumps(build_health(), ensure_ascii=False))
            if n == "get_location":
                loc = read_json(LOCATION_FILE)
                if not loc:
                    return err_text(rid, "No location data yet")
                age = round(now_ts() - loc.get("ts_epoch", 0))
                loc["age_seconds"] = age
                return ok_text(rid, json.dumps(loc, ensure_ascii=False))
            return err_text(rid, f"Unknown tool: {n}")
        except Exception as e:
            return err_text(rid, str(e))
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unknown method: {m}"}}

@app.route("/mcp", methods=["POST"])
def mcp():
    auth = request.headers.get("Authorization", "")
    if not hmac.compare_digest(auth, f"Bearer {TOKEN}"):
        return jsonify({"error": "unauthorized"}), 401
    d = request.get_json()
    if isinstance(d, list):
        results = [r for x in d for r in (process(x),) if r]
        return jsonify(results)
    r = process(d)
    return jsonify(r) if r else ("", 204)

# --- Entry ---

if __name__ == "__main__":
    init_db()
    print(f"Phone Watchdog MCP v3.3 starting on {HOST}:{PORT}")
    print(f"  Data dir: {DATA}")
    print(f"  Database: {DB_FILE}")
    print(f"  Bark: {'configured' if BARK_URL else 'not configured'}")
    print(f"  Heartbeat timeout: {HEARTBEAT_TIMEOUT}s")
    print(f"  Retention: {RETENTION_DAYS} days")
    print(f"  Overtime rules: {OVERTIME_RULES or 'none (set OVERTIME_RULES in .env)'}")
    print(f"  Quiz pass score: {QUIZ_PASS_SCORE}/3")
    print(f"  Quiz page: http://{HOST}:{PORT}/quiz?token=xxx")
    print(f"  Wallpaper: http://{HOST}:{PORT}/wallpaper?text=hello&token=xxx")
    print(f"  MCP endpoint: http://{HOST}:{PORT}/mcp")
    print()
    app.run(host=HOST, port=PORT)
