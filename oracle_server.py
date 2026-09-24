"""
Sychos Hub — Oracle Server v5.0
Zentraler Server: Login & Register (50 Start-Credits), Credit-System (2-4 dynamisch),
KI-Chat, Chat-Verwaltung (inkl. Umbenennen), Admin-API (Online-User, Credits vergeben).
Serviert zudem das Frontend:  /        -> Sychos Hub   /admin/  -> Admin-Panel
Nur Python-Stdlib. Start:  python oracle_server.py
"""
import os, sys, json, time, uuid, threading, mimetypes, zlib, base64
import sqlite3, urllib.request, urllib.parse, hashlib, hmac, re, math
from http.server import HTTPServer, BaseHTTPRequestHandler
try:
    from http.server import ThreadingHTTPServer as HTTPServerCls
except ImportError:
    HTTPServerCls = HTTPServer
from urllib.parse import urlparse, unquote

# pythonw (versteckter Always-On-Modus) hat kein stdout/stderr -> auf devnull
if getattr(sys, "stdout", None) is None:
    sys.stdout = open(os.devnull, "w")
if getattr(sys, "stderr", None) is None:
    sys.stderr = open(os.devnull, "w")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = os.environ.get("ORACLE_HOST", "0.0.0.0")
PORT = int(os.environ.get("ORACLE_PORT", "7777"))
DB_PATH = os.environ.get("ORACLE_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "sychos.db"))
# Provider-Keys: fest im Server hinterlegt (kein manuelles Eintragen noetig).
# Env GEMINI_API_KEY / GROQ_API_KEY / CLINE_API_KEY koennen sie bei Bedarf ueberschreiben.
# NIEMALS im Frontend, in Logs oder Fehlermeldungen ausgeben.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "AQ.Ab8RN6JC_fpFIoudZSPJyi0oLHbEpFZXt-PdJPBDobUt76TtOQ")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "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")
CLINE_API_KEY = os.environ.get("CLINE_API_KEY", "sk_44b7a08f5bbad92391cf22535ff37373db50457d90979e1df3e5d992fb835381")
# Echtes Zahlen: Stripe Secret Key (leer = Test-Modus, keine echte Abbuchung)
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_PUBLISHABLE_KEY = os.environ.get("STRIPE_PUBLISHABLE_KEY", "")

# ── Merchant of Record (Paddle / Lemon Squeezy): der Anbieter ist der offizielle
#    Verkaeufer und fuehrt ALLE Steuern weltweit ab (USt / VAT / Sales-Tax). ──
def _kv(s):
    return dict(p.split("=", 1) for p in (s or "").split(",") if "=" in p)

PADDLE_CLIENT_TOKEN = os.environ.get("PADDLE_CLIENT_TOKEN", "live_c3597782b58fb3e865fe78fd68e")
PADDLE_WEBHOOK_SECRET = os.environ.get("PADDLE_WEBHOOK_SECRET",
    "pdl_ntfset_01m39q5bhx7fhebrevjn9w1py4_tF6BDSRxpcITbS3jbdrdDll2/DLxKOzG")
PADDLE_PRICES = _kv(os.environ.get("PADDLE_PRICES",
    "basic=pri_01m3818vm4r281eddpyg4a09g1,"
    "pro=pri_01m381a3nb4yfs4vqy4q7c77t9,"
    "max=pri_01m3817vz42r9xn2azg3vc5hkw,"
    "business=pri_01m3816q322wk6jve5jx5vrg9j,"
    "test=pri_01m381373a8gpxz6b2sdxnagxx"))                    # plan=pri_xxx
LEMONSQUEEZY_STORE = os.environ.get("LEMONSQUEEZY_STORE", "")               # Shop-Subdomain
LEMONSQUEEZY_WEBHOOK_SECRET = os.environ.get("LEMONSQUEEZY_WEBHOOK_SECRET", "")
LEMONSQUEEZY_VARIANTS = _kv(os.environ.get("LEMONSQUEEZY_VARIANTS", ""))    # plan=variant_id
PADDLE_LINKS = _kv(os.environ.get("PADDLE_LINKS", ""))    # plan=Payment-Link-URL (direkt zu Paddle)

START_CREDITS = 50.0
START_TOKENS = 25000.0   # Start-Bonus-Tokens fuer neue Accounts
# Passive Gutschrift: alle 7 Stunden bekommen alle User +25 Credits
CREDIT_REGEN_SECONDS = 7 * 3600
CREDIT_REGEN_AMOUNT = 25.0
ONLINE_WINDOW = 300
MAX_MSG_LEN = 8000
MAX_TITLE_LEN = 80
SEND_RATE_LIMIT = 20
LOGIN_RATE_LIMIT = 120     # Login-Versuche pro Minute pro IP (grosszuegig – kein "kann nicht mehr anmelden")
REGISTER_RATE_LIMIT = 12   # Registrierungen pro Minute pro IP (eigener Bucket!)
PWFAIL_LIMIT = 8           # echte Fehlversuche pro Konto ...
PWFAIL_WINDOW = 600        # ... innerhalb 10 Minuten -> dann kurz gesperrt
MAX_ACCOUNTS_PER_IP = int(os.environ.get("MAX_ACCOUNTS_PER_IP", "10"))

# Zentrale Credit-Preise je KI-Stufe (serverseitig verbindlich)
STRENGTHS = {
    "low":    {"name": "Low",    "max_tokens": 512,  "temp": 0.3, "cost": 1},
    "medium": {"name": "Medium", "max_tokens": 2048, "temp": 0.7, "cost": 2},
    "high":   {"name": "High",   "max_tokens": 4096, "temp": 1.0, "cost": 4},
    "extra":  {"name": "Extra",  "max_tokens": 8192, "temp": 1.3, "cost": 6},
}

# KI-Modelle: Anbieter + Kostenfaktor (Preis = Stufen-Cost x Faktor)
MODELS = {
    "gemini-3.6-flash": {"name": "Gemini 3.6 Flash", "provider": "gemini", "factor": 1.0, "vision": True},
    "gemini-2.5-flash": {"name": "Gemini 2.5 Flash", "provider": "gemini", "factor": 1.0, "vision": True},
    "gemini-2.5-lite":  {"name": "Gemini 2.5 Lite (schnell)", "provider": "gemini", "factor": 0.6, "vision": True},
    "gemini-3.6-pro":   {"name": "Gemini 3.6 Pro", "provider": "gemini", "factor": 1.5, "paid": True, "vision": True},
    "gpt-oss-120b":     {"name": "GPT-OSS 120B", "provider": "groq", "factor": 1.0,
                         "api_model": "openai/gpt-oss-120b"},
    "gpt-oss-20b":      {"name": "GPT-OSS 20B", "provider": "groq", "factor": 0.7,
                         "api_model": "openai/gpt-oss-20b"},
    "qwen3-27b":        {"name": "Qwen3 27B", "provider": "groq", "factor": 0.9,
                         "api_model": "qwen/qwen3.8-27b"},
    "llama-3.3-70b":    {"name": "Llama 3.3 70B", "provider": "groq", "factor": 0.8, "vision": True,
                         "api_model": "llama-3.3-70b-versatile"},
    "llama-3.1-8b":     {"name": "Llama 3.1 8B (schnell)", "provider": "groq", "factor": 0.4,
                         "api_model": "llama-3.1-8b-instant"},
    "qwen3-32b":        {"name": "Qwen3 32B", "provider": "groq", "factor": 0.8, "vision": True,
                         "api_model": "qwen/qwen3-32b"},
    "deepseek-r1-70b":  {"name": "DeepSeek R1 70B", "provider": "groq", "factor": 0.9,
                         "api_model": "deepseek-r1-distill-llama-70b"},
    "kimi-k2":          {"name": "Kimi K2", "provider": "groq", "factor": 1.0, "paid": True, "vision": True,
                         "api_model": "moonshotai/kimi-k2-instruct"},
    "nemotron-ultra":   {"name": "Nemotron Ultra 550B", "provider": "cline", "factor": 0.6,
                         "api_model": "nvidia/nemotron-3-ultra-550b-a55b:free"},
    "nemotron-super":   {"name": "Nemotron Super 120B", "provider": "cline", "factor": 0.5,
                         "api_model": "nvidia/nemotron-3-super-120b-a12b:free"},
    "qwen3-27b-free":   {"name": "Qwen3.8 27B", "provider": "cline", "factor": 0.4,
                         "api_model": "qwen/qwen3.8-27b:free"},
    "gemma-4-31b":      {"name": "Gemma 4 31B", "provider": "cline", "factor": 0.3, "vision": True,
                         "api_model": "google/gemma-4-31b-it:free"},
    "north-mini-code":  {"name": "North Mini Code", "provider": "cline", "factor": 0.3,
                         "api_model": "cohere/north-mini-code:free"},
    "llama-3.3-70b-free": {"name": "Llama 3.3 70B (free)", "provider": "cline", "factor": 0.5, "vision": True,
                         "api_model": "meta-llama/llama-3.3-70b-instruct:free"},
    "deepseek-v3-free": {"name": "DeepSeek V3 (free)", "provider": "cline", "factor": 0.5,
                         "api_model": "deepseek/deepseek-chat-v3-0324:free"},
    "deepseek-r1-free": {"name": "DeepSeek R1 (free)", "provider": "cline", "factor": 0.6,
                         "api_model": "deepseek/deepseek-r1-0528:free"},
    "qwen3-235b-free":  {"name": "Qwen3 235B (free)", "provider": "cline", "factor": 0.7, "paid": True, "vision": True,
                         "api_model": "qwen/qwen3-235b-a22b:free"},
    "mistral-small-free": {"name": "Mistral Small 3.1 (free)", "provider": "cline", "factor": 0.4, "vision": True,
                         "api_model": "mistralai/mistral-small-3.1-24b-instruct:free"},
    "phi-4-free":       {"name": "Phi-4 (free)", "provider": "cline", "factor": 0.3,
                         "api_model": "microsoft/phi-4:free"},
    "gemma-3-27b-free": {"name": "Gemma 3 27B (free)", "provider": "cline", "factor": 0.3, "vision": True,
                         "api_model": "google/gemma-3-27b-it:free"},
    "mimo-v26-pro":     {"name": "MiMo v2.6 Pro", "provider": "cline", "factor": 0.7, "paid": True, "vision": True,
                         "api_model": "cline-pass/mimo-v2.6-pro"},
    "mimo-v26-flash":   {"name": "MiMo v2.6 Flash", "provider": "cline", "factor": 0.5, "paid": True, "vision": True,
                         "api_model": "cline-pass/mimo-v2.6-flash"},
    "kimi-k3":          {"name": "Kimi K3", "provider": "cline", "factor": 1.0, "paid": True, "vision": True,
                         "api_model": "cline-pass/kimi-k3"},
    "deepseek-v4-pro":  {"name": "DeepSeek V4 Pro", "provider": "cline", "factor": 0.8, "paid": True,
                         "api_model": "cline-pass/deepseek-v4-pro"},
    "glm-53":           {"name": "GLM 5.3", "provider": "cline", "factor": 0.8, "paid": True, "vision": True,
                         "api_model": "cline-pass/glm-5.3"},
    "mimo-v26-turbo":   {"name": "MiMo v2.6 Turbo", "provider": "cline", "factor": 0.6, "paid": True, "vision": True,
                         "api_model": "cline-pass/mimo-v2.6-turbo"},
    "minimax-m2":       {"name": "MiniMax M2", "provider": "cline", "factor": 0.9, "paid": True, "vision": True,
                         "api_model": "cline-pass/minimax-m2"},
    "qwen3-max":        {"name": "Qwen3 Max", "provider": "cline", "factor": 0.9, "paid": True, "vision": True,
                         "api_model": "cline-pass/qwen3-max"},
    "glm-53-air":       {"name": "GLM 5.3 Air", "provider": "cline", "factor": 0.5, "paid": True,
                         "api_model": "cline-pass/glm-5.3-air"},
    "deepseek-v4-flash": {"name": "DeepSeek V4 Flash", "provider": "cline", "factor": 0.5, "paid": True,
                         "api_model": "cline-pass/deepseek-v4-flash"},
}

# ── Pro Modell unabhaengig: Faehigkeiten + Planbedingungen ──
#   plan      – noetiger Plan; ein hoeherer Plan darf ALLES darunter (Max kann auch Pro-Modelle)
#   temp      – nur an Modelle senden, die "temperature" unterstuetzen (Free-Modelle lehnen ab)
#   reasoning – Denkprozess ("Thinking") wird live gesendet und angezeigt
PLAN_RANK = {"free": 0, "test": 1, "basic": 2, "pro": 3, "max": 4, "ultra": 5, "business": 6}
MODEL_PLAN = {
    "gemini-2.5-lite": "free", "llama-3.1-8b": "free", "gpt-oss-20b": "free",
    "qwen3-27b-free": "free", "gemma-3-27b-free": "free", "phi-4-free": "free",
    "mistral-small-free": "free", "north-mini-code": "free", "llama-3.3-70b-free": "free",
    "gemma-4-31b": "free", "deepseek-v3-free": "free",
    "gemini-2.5-flash": "basic", "llama-3.3-70b": "basic", "qwen3-32b": "basic",
    "deepseek-r1-free": "basic", "nemotron-super": "basic", "glm-53-air": "basic",
    "gemini-3.6-flash": "pro", "gpt-oss-120b": "pro", "deepseek-r1-70b": "pro",
    "qwen3-27b": "pro", "deepseek-v4-flash": "pro",
    "gemini-3.6-pro": "max", "kimi-k2": "max", "mimo-v26-flash": "max",
    "glm-53": "max", "deepseek-v4-pro": "max", "qwen3-235b-free": "max",
    "minimax-m2": "max", "qwen3-max": "max",
    "nemotron-ultra": "ultra", "mimo-v26-pro": "ultra", "kimi-k3": "ultra",
    "mimo-v26-turbo": "ultra",
}
REASONING_MODELS = {"deepseek-r1-70b", "deepseek-r1-free", "nemotron-ultra", "glm-53", "kimi-k3",
                    "qwen3-max", "mimo-v26-turbo"}
API_RATE_PER_MIN = {"free": 5, "test": 10, "basic": 20, "pro": 40, "max": 100, "ultra": 200, "business": 500}

def plan_ok(user_plan, need):
    """Hoeherer Plan enthaellt alles darunter (Max darf auch Pro-Modelle nutzen)."""
    return PLAN_RANK.get(user_plan or "free", 0) >= PLAN_RANK.get(need or "free", 0)

for _id, _m in MODELS.items():
    _m["plan"] = MODEL_PLAN.get(_id, "free")
    _m["temp"] = ":free" not in (_m.get("api_model") or _id)   # Free-Modelle lehnen temperature ab
    _m["reasoning"] = _id in REASONING_MODELS

# ── Token- & Plan-System (wie Cline): Nutzung in Tokens, Limits in 3 Fenstern ──
TOKEN_WINDOWS = {
    "5h":    {"seconds": 5 * 3600,       "label": "5 Stunden"},
    "week":  {"seconds": 7 * 24 * 3600,  "label": "Woche"},
    "month": {"seconds": 30 * 24 * 3600, "label": "Monat"},
}
PLANS = {
    "free":     {"name": "Free",     "price": 0.0,    "desc": "Zum Ausprobieren",
                 "t5": 40000,    "tweek": 250000,    "tmonth": 750000},
    "test":     {"name": "Test",     "price": 0.10,   "desc": "Zahlung testen – echte Abbuchung",
                 "t5": 5000,     "tweek": 25000,     "tmonth": 75000},
    "basic":    {"name": "Basic",    "price": 6.99,   "desc": "Fuer den Einstieg",
                 "t5": 150000,   "tweek": 1200000,   "tmonth": 4000000},
    "pro":      {"name": "Pro",      "price": 12.99,  "desc": "Fuer jeden Tag",
                 "t5": 400000,   "tweek": 3500000,   "tmonth": 12000000},
    "max":      {"name": "Max",      "price": 39.99,  "desc": "Viel los",
                 "t5": 1200000,  "tweek": 10000000,  "tmonth": 40000000},
    "ultra":    {"name": "Ultra",    "price": 99.99,  "desc": "Fast ohne Grenzen",
                 "t5": 3000000,  "tweek": 25000000,  "tmonth": 100000000},
    "business": {"name": "Business", "price": 199.99, "desc": "Fuer Teams & Firmen",
                 "t5": 8000000,  "tweek": 60000000,  "tmonth": 250000000},
}
PLAN_ORDER = ["free", "test", "basic", "pro", "max", "ultra", "business"]
SUPER_ADMIN_EMAIL = "admin@sychos.net"   # nur dieser Account darf Admin-Rechte vergeben/entziehen
PLAN_DAYS = 30   # ein gekaufter Plan gilt 30 Tage (monatlich kuendbar)
PROMO_CODES = {"release": 0.20}   # Rabattcode "Release" = -20 %

def effective_plan(user):
    """Aktiver Plan: gekaufter Plan (bis plan_until) > Admin-Paid (= Pro) > free."""
    if not user:
        return "free"
    p = user.get("plan") or "free"
    if p != "free":
        until = user.get("plan_until", 0) or 0
        if until and time.time() > until:
            p = "free"
        else:
            return p
    paid_until = user.get("paid_until", 0) or 0
    if user.get("is_paid") and (not paid_until or time.time() <= paid_until):
        return "pro"
    return "free"

def plan_limits(plan):
    p = PLANS.get(plan, PLANS["free"])
    return {"5h": p["t5"], "week": p["tweek"], "month": p["tmonth"]}

def usage_state(uid, plan):
    """Drei Fenster (5h / Woche / Monat): Verbrauch, Limit und Reset-Zeit."""
    now = time.time()
    lim = plan_limits(plan)
    out = {}
    db = get_db()
    brow = db.execute("SELECT bonus_tokens FROM users WHERE uid=?", (uid,)).fetchone()
    bonus = (brow["bonus_tokens"] if brow else 0) or 0
    for win, info in TOKEN_WINDOWS.items():
        row = db.execute("SELECT start, tokens FROM usage WHERE uid=? AND win=?", (uid, win)).fetchone()
        start = (row["start"] if row else 0) or 0
        used = (row["tokens"] if row else 0) or 0
        if not start or now - start >= info["seconds"]:
            start, used = now, 0.0
            db.execute("INSERT OR REPLACE INTO usage (uid,win,start,tokens) VALUES (?,?,?,?)",
                       (uid, win, start, used))
        out[win] = {"used": used, "limit": lim[win] + bonus,
                    "remaining": max(0.0, lim[win] + bonus - used),
                    "resets_at": start + info["seconds"]}
    db.commit(); db.close()
    return out

def add_usage(uid, tokens):
    """Verbrauchte Tokens in alle drei Fenster eintragen (Fenster laufen automatisch ab)."""
    now = time.time()
    db = get_db()
    for win, info in TOKEN_WINDOWS.items():
        row = db.execute("SELECT start, tokens FROM usage WHERE uid=? AND win=?", (uid, win)).fetchone()
        start = (row["start"] if row else 0) or 0
        used = (row["tokens"] if row else 0) or 0
        if not start or now - start >= info["seconds"]:
            start, used = now, 0.0
        db.execute("INSERT OR REPLACE INTO usage (uid,win,start,tokens) VALUES (?,?,?,?)",
                   (uid, win, start, used + max(0.0, float(tokens))))
    db.commit(); db.close()

def est_tokens(history):
    """Grobe Vorab-Schaetzung (Input + Bilder + Reserve fuer die Antwort)."""
    def _clen(c):
        if isinstance(c, str):
            return len(c)
        n = 0
        for p in c or []:
            n += len(p.get("text") or "") + (1800 if p.get("type") == "image" else 0)
        return n
    chars = sum(_clen(m.get("content")) for m in history)
    return int(chars / 4) + 900

def limit_block(uid, plan, est):
    """None = ok, sonst (win, state) des ersten ueberzogenen Fensters."""
    st = usage_state(uid, plan)
    for win in ("5h", "week", "month"):
        if st[win]["used"] + est > st[win]["limit"]:
            return win, st[win], st
    return None

def fmt_wait(seconds):
    seconds = max(0, int(seconds))
    h, m = seconds // 3600, (seconds % 3600) // 60
    if h:
        return "%d Std %d Min" % (h, m)
    return "%d Min" % max(1, m)

def strength_cost(strength, model_id):
    s = STRENGTHS.get(strength, STRENGTHS["medium"])
    f = MODELS.get(model_id, {}).get("factor", 1.0)
    return max(1, int(round(s["cost"] * f)))

request_times = []
LOAD_LOCK = threading.Lock()

def note_request():
    with LOAD_LOCK:
        now = time.time()
        recent = [t for t in request_times if now - t < 60]
        recent.append(now)
        request_times[:] = recent

def load_factor():
    """Auslastungs-Aufschlag: viele Anfragen pro Minute -> hoehere Kosten."""
    with LOAD_LOCK:
        n = len(request_times)
    if n >= 240:
        return 2.5
    if n >= 120:
        return 2.0
    if n >= 60:
        return 1.5
    if n >= 30:
        return 1.25
    return 1.0

def message_cost(strength, model_id):
    """Endgueltiger Credit-Preis inkl. Auslastungs-Aufschlag."""
    return max(1, int(round(strength_cost(strength, model_id) * load_factor())))

RATE = {}
RATE_LOCK = threading.Lock()

def rate_ok(key, limit, window=60):
    now = time.time()
    with RATE_LOCK:
        lst = [t for t in RATE.get(key, []) if now - t < window]
        if len(lst) >= limit:
            RATE[key] = lst
            return False
        lst.append(now)
        RATE[key] = lst
        return True

START_TIME = time.time()
# ═══════════════════════════════════════════════════════════
#  DATABASE
# ═══════════════════════════════════════════════════════════
def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn

def hash_pw(pw):
    salt = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100000)
    return "pbkdf2$%s$%s" % (salt, dk.hex())

def verify_pw(pw, stored):
    if stored.startswith("pbkdf2$"):
        _, salt, dk = stored.split("$", 2)
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100000).hex()
        return hmac.compare_digest(calc, dk)
    return hmac.compare_digest(hashlib.sha256(pw.encode()).hexdigest(), stored)

def new_token():
    return uuid.uuid4().hex + os.urandom(16).hex()

def init_db():
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            uid TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            display_name TEXT DEFAULT '',
            credits REAL DEFAULT 50.0,
            is_banned INTEGER DEFAULT 0,
            ban_reason TEXT DEFAULT '',
            ban_until REAL DEFAULT 0,
            is_admin INTEGER DEFAULT 0,
            is_paid INTEGER DEFAULT 0,
            reg_ip TEXT DEFAULT '',
            created_at REAL DEFAULT 0,
            last_login REAL DEFAULT 0,
            last_seen REAL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS chats (
            id TEXT PRIMARY KEY,
            uid TEXT NOT NULL,
            title TEXT DEFAULT 'Neuer Chat',
            model TEXT DEFAULT 'gemini-3.6-flash',
            created_at REAL DEFAULT 0,
            FOREIGN KEY (uid) REFERENCES users(uid)
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            model TEXT DEFAULT '',
            tokens INTEGER DEFAULT 0,
            cost REAL DEFAULT 0,
            created_at REAL DEFAULT 0,
            FOREIGN KEY (chat_id) REFERENCES chats(id)
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            uid TEXT NOT NULL,
            created_at REAL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS user_keys (
            uid TEXT NOT NULL,
            provider TEXT NOT NULL,
            api_key TEXT NOT NULL,
            created_at REAL DEFAULT 0,
            PRIMARY KEY (uid, provider)
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
    """)
    row = db.execute("SELECT uid FROM users WHERE is_admin=1").fetchone()
    if not row:
        uid = str(uuid.uuid4())
        # Admin-Passwort: Env ORACLE_ADMIN_PASSWORD, sonst "Lenamax5745"
        pw = os.environ.get("ORACLE_ADMIN_PASSWORD", "Lenamax5745")
        db.execute("INSERT INTO users (uid,email,password_hash,display_name,credits,is_admin,created_at) VALUES (?,?,?,?,?,?,?)",
                   (uid, "admin@sychos.net", hash_pw(pw), "Sychos", 99999, 1, time.time()))
        db.commit()
    try:
        db.execute("ALTER TABLE messages ADD COLUMN images TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    db.execute("""
        CREATE TABLE IF NOT EXISTS usage (
            uid TEXT NOT NULL,
            win TEXT NOT NULL,
            start REAL DEFAULT 0,
            tokens REAL DEFAULT 0,
            PRIMARY KEY (uid, win)
        );""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL,
            key TEXT UNIQUE,
            created_at REAL DEFAULT 0,
            revoked INTEGER DEFAULT 0
        );""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL,
            plan TEXT NOT NULL,
            code TEXT DEFAULT '',
            price REAL DEFAULT 0,
            created_at REAL DEFAULT 0
        );""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS warnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at REAL DEFAULT 0,
            read INTEGER DEFAULT 0
        );""")
    for col in ("last_login REAL DEFAULT 0", "last_seen REAL DEFAULT 0",
                "ban_reason TEXT DEFAULT ''", "ban_until REAL DEFAULT 0",
                "is_paid INTEGER DEFAULT 0", "reg_ip TEXT DEFAULT ''",
                "paid_until REAL DEFAULT 0", "last_credit REAL DEFAULT 0",
                "plan TEXT DEFAULT 'free'", "plan_until REAL DEFAULT 0",
                "bonus_tokens REAL DEFAULT 0",
                "totp_secret TEXT DEFAULT ''", "totp_on INTEGER DEFAULT 0"):
        try:
            db.execute("ALTER TABLE users ADD COLUMN " + col)
            db.commit()
        except Exception:
            pass
    db.close()

def touch_user(uid):
    """Markiert einen User als aktiv (online)."""
    db = get_db()
    db.execute("UPDATE users SET last_seen=? WHERE uid=?", (time.time(), uid))
    db.commit(); db.close()

# ═══════════════════════════════════════════════════════════
#  KI-PROVIDER
# ═══════════════════════════════════════════════════════════
def mask_key(k):
    """Key unsichtbar machen (fuer Statusanzeigen)."""
    if not k:
        return ""
    return "*" * 8 + k[-4:]

def get_setting(db, key):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else ""

def resolve_key(db, uid, provider):
    """Key-Auflösung: Admin-Settings (DB) > Env > fest im Code hinterlegter Default."""
    db_key = get_setting(db, provider + "_api_key")
    if db_key:
        return db_key
    return {"gemini": GEMINI_API_KEY, "groq": GROQ_API_KEY, "cline": CLINE_API_KEY}.get(provider, "")

def web_search(query):
    # Kostenlose Websuche (DuckDuckGo + Wikipedia) fuer KI-Kontext. Kein Key noetig.
    out = []
    try:
        url = "https://api.duckduckgo.com/?q=" + urllib.parse.quote(query) + "&format=json&no_html=1&skip_disambig=1"
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.loads(resp.read())
        if d.get("AbstractText"):
            out.append("- " + d["AbstractText"][:400] + " (Quelle: " + d.get("AbstractURL", "") + ")")
        for t in (d.get("RelatedTopics") or [])[:5]:
            if isinstance(t, dict) and t.get("Text"):
                out.append("- " + t["Text"][:300])
    except Exception:
        pass
    if len(out) < 2:
        try:
            url = ("https://de.wikipedia.org/w/api.php?action=query&list=search&srsearch="
                   + urllib.parse.quote(query) + "&format=json&utf8=1&srlimit=5")
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=10) as resp:
                d = json.loads(resp.read())
            for r in (d.get("query", {}).get("search") or []):
                snip = re.sub("<[^>]+>", "", r.get("snippet", ""))
                out.append("- " + r.get("title", "") + ": " + snip[:300])
        except Exception:
            pass
    return out

def totp_code(secret, counter=None):
    """6-stelliger TOTP-Code (RFC 6238, SHA-1, 30s) – nur Stdlib."""
    try:
        key = base64.b32decode(secret.upper() + "=" * ((8 - len(secret) % 8) % 8))
    except Exception:
        return ""
    if counter is None:
        counter = int(time.time()) // 30
    h = hmac.new(key, int(counter).to_bytes(8, "big"), hashlib.sha1).digest()
    o = h[-1] & 15
    return "%06d" % ((int.from_bytes(h[o:o + 4], "big") & 0x7FFFFFFF) % 1000000)

def totp_ok(secret, code):
    code = (code or "").replace(" ", "")
    if not secret or len(code) != 6 or not code.isdigit():
        return False
    now = int(time.time()) // 30
    return any(hmac.compare_digest(totp_code(secret, now + off), code) for off in (-1, 0, 1))

def make_pdf(title, text):
    """Minimaler PDF-Writer (A4, Helvetica) – ohne externe Bibliotheken."""
    def esc(s):
        s = str(s).encode("latin-1", "replace").decode("latin-1")
        return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    t = re.sub(r"```[\s\S]*?```", " [Code] ", text or "")
    t = t.replace("**", "").replace("__", "").replace("`", "").replace("#", "")
    lines = []
    for para in ([title or "Sychos Export", ""] + t.split("\n")):
        para = (para or " ").rstrip() or " "
        while len(para) > 92:
            cut = para.rfind(" ", 0, 92)
            cut = cut if cut > 40 else 92
            lines.append(para[:cut])
            para = para[cut:].lstrip()
        lines.append(para)
    per_page = 46
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)] or [[""]]
    page_ids, content_ids, num = [], [], 4
    for _ in pages:
        page_ids.append(num); num += 1
        content_ids.append(num); num += 1
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    def add(n, body):
        offsets[n] = len(out)
        out.extend(("%d 0 obj\n" % n).encode())
        out.extend(body)
        out.extend(b"\nendobj\n")
    add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add(2, ("<< /Type /Pages /Kids [%s] /Count %d >>" %
            (" ".join("%d 0 R" % i for i in page_ids), len(pages))).encode())
    add(3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, plines in enumerate(pages):
        body = ["BT /F1 11 Tf 50 792 Td 14 TL"]
        for ln in plines:
            body.append("(%s) Tj T*" % esc(ln))
        body.append("ET")
        stream = "\n".join(body).encode("latin-1", "replace")
        add(page_ids[i], ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                          "/Contents %d 0 R /Resources << /Font << /F1 3 0 R >> >> >>"
                          % content_ids[i]).encode())
        add(content_ids[i], b"<< /Length " + str(len(stream)).encode() +
            b" >>\nstream\n" + stream + b"\nendstream")
    xref = len(out)
    out.extend(("xref\n0 %d\n0000000000 65535 f \n" % num).encode())
    for i in range(1, num):
        out.extend(("%010d 00000 n \n" % offsets[i]).encode())
    out.extend(("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (num, xref)).encode())
    return bytes(out)

def gemini_parts(content):
    """History-Inhalt -> Gemini 'parts' (Text + inline Bilder)."""
    if isinstance(content, str):
        return [{"text": content}]
    out = []
    for p in content or []:
        if p.get("type") == "image":
            out.append({"inline_data": {"mime_type": p.get("mime", "image/png"),
                                        "data": p.get("data", "")}})
        else:
            out.append({"text": p.get("text", "")})
    return out or [{"text": ""}]

def oai_content(content):
    """History-Inhalt -> OpenAI-Style 'content' (Text + image_url)."""
    if isinstance(content, str):
        return content
    out = []
    for p in content or []:
        if p.get("type") == "image":
            out.append({"type": "image_url", "image_url": {
                "url": "data:%s;base64,%s" % (p.get("mime", "image/png"), p.get("data", ""))}})
        else:
            out.append({"type": "text", "text": p.get("text", "")})
    return out or ""

def call_gemini(messages, api_key, strength="medium", model="gemini-3.6-flash"):
    """Echter Gemini-Aufruf. Kein Demo-/Mock-Fallback."""
    if not api_key:
        return {"ok": False, "error_type": "missing_key",
                "error": "Kein Gemini-API-Key hinterlegt. Bitte in den Einstellungen einen Key hinterlegen."}
    s = STRENGTHS.get(strength, STRENGTHS["medium"])
    contents = []
    for m in messages:
        role = "user" if m["role"] == "user" else "model"
        contents.append({"role": role, "parts": gemini_parts(m["content"])})
    payload = json.dumps({
        "contents": contents,
        "generationConfig": {"maxOutputTokens": s["max_tokens"], "temperature": s["temp"]},
    }).encode()
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           + model + ":generateContent?key=" + api_key)
    req = urllib.request.Request(url, data=payload,
        headers={"Content-Type": "application/json",
                 "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
            cand = data.get("candidates") or [{}]
            parts = (cand[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts)
            if not text.strip():
                return {"ok": False, "error_type": "api",
                        "error": "Gemini hat eine leere Antwort geliefert."}
            tokens = data.get("usageMetadata", {}).get("totalTokenCount", 0)
            return {"ok": True, "text": text, "tokens": tokens}
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "error_type": "invalid_key",
                    "error": "Gemini-API-Key ist ungueltig oder gesperrt. Bitte Key pruefen."}
        if e.code == 429:
            return {"ok": False, "error_type": "rate_limit",
                    "error": "Gemini-Rate-Limit erreicht. Bitte kurz warten und erneut versuchen."}
        return {"ok": False, "error_type": "api",
                "error": "Gemini-Fehler (HTTP %d). Bitte spaeter erneut versuchen." % e.code}
    except Exception:
        return {"ok": False, "error_type": "api",
                "error": "Gemini nicht erreichbar. Bitte spaeter erneut versuchen."}

def call_groq(messages, api_key, strength="medium", model="llama-3.3-70b-versatile"):
    """Echter Groq-Aufruf (OpenAI-kompatibel). Kein Demo-/Mock-Fallback."""
    if not api_key:
        return {"ok": False, "error_type": "missing_key",
                "error": "Kein Groq-API-Key hinterlegt. Bitte in den Einstellungen einen Key hinterlegen."}
    s = STRENGTHS.get(strength, STRENGTHS["medium"])
    msgs = [{"role": ("user" if m["role"] == "user" else "assistant"), "content": oai_content(m["content"])}
            for m in messages]
    effort = {"low": "low", "medium": "medium", "high": "high", "extra": "high"}.get(strength, "medium")
    payload = json.dumps({
        "model": model, "messages": msgs,
        "max_tokens": s["max_tokens"] + 512, "temperature": s["temp"],
        "reasoning_effort": effort,
    }).encode()
    req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions",
        data=payload, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + api_key,
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Accept": "application/json",
        })
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
            msg = (data["choices"][0].get("message") or {})
            text = msg.get("content") or ""
            if not text.strip():
                return {"ok": False, "error_type": "api",
                        "error": "Groq hat eine leere Antwort geliefert. Bitte erneut versuchen."}
            tokens = data.get("usage", {}).get("total_tokens", 0)
            return {"ok": True, "text": text, "tokens": tokens}
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "error_type": "invalid_key",
                    "error": "Groq-API-Key ist ungueltig oder gesperrt. Bitte Key pruefen."}
        if e.code == 429:
            return {"ok": False, "error_type": "rate_limit",
                    "error": "Groq-Rate-Limit erreicht. Bitte kurz warten und erneut versuchen."}
        return {"ok": False, "error_type": "api",
                "error": "Groq-Fehler (HTTP %d). Bitte spaeter erneut versuchen." % e.code}
    except Exception:
        return {"ok": False, "error_type": "api",
                "error": "Groq nicht erreichbar. Bitte spaeter erneut versuchen."}

def call_cline(messages, api_key, strength="medium", model="anthropic/claude-sonnet-4.6"):
    """Echter Cline-Aufruf (OpenAI-kompatibel, api.cline.bot)."""
    if not api_key:
        return {"ok": False, "error_type": "missing_key",
                "error": "Kein Cline-API-Key hinterlegt (Admin-Panel -> API-Keys)."}
    s = STRENGTHS.get(strength, STRENGTHS["medium"])
    msgs = [{"role": ("user" if m["role"] == "user" else "assistant"), "content": oai_content(m["content"])}
            for m in messages]
    # Pro Modell nur senden, was es UNTERSTUETZT (Free-Modelle lehnen temperature ab)
    _body = {"model": model, "messages": msgs, "max_tokens": s["max_tokens"] + 512}
    if ":free" not in (model or ""):
        _body["temperature"] = s["temp"]
    payload = json.dumps(_body).encode()
    def _do_call():
        req2 = urllib.request.Request("https://api.cline.bot/api/v1/chat/completions",
            data=payload, method="POST", headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + api_key,
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                "HTTP-Referer": "https://sychos.hub",
                "X-Title": "Sychos",
            })
        with urllib.request.urlopen(req2, timeout=90) as resp:
            data = json.loads(resp.read())
        ch = data.get("choices") or (data.get("data") or {}).get("choices") or []
        msg = (ch[0].get("message") or {}) if ch else {}
        text = msg.get("content") or ""
        return text, data.get("usage", {}).get("total_tokens", 0)

    try:
        text, tokens = _do_call()
        if not text.strip():
            return {"ok": False, "error_type": "api",
                    "error": "Cline hat eine leere Antwort geliefert."}
        return {"ok": True, "text": text, "tokens": tokens}
    except urllib.error.HTTPError as e:
        if e.code == 500:
            # Free-Tier-Flakiness: ein automatischer Wiederholungsversuch
            try:
                time.sleep(1.5)
                text, tokens = _do_call()
                if text.strip():
                    return {"ok": True, "text": text, "tokens": tokens}
            except Exception:
                pass
            return {"ok": False, "error_type": "api",
                    "error": "Free-Modell voruebergehend ueberlastet. Bitte erneut versuchen."}
        if e.code == 402:
            return {"ok": False, "error_type": "insufficient_credits",
                    "error": "Cline-Guthaben aufgebraucht (Cline Credits). Bitte unter app.cline.bot aufladen."}
        if e.code in (401, 403):
            return {"ok": False, "error_type": "invalid_key",
                    "error": "Cline-API-Key ist ungueltig oder gesperrt."}
        if e.code == 429:
            return {"ok": False, "error_type": "rate_limit",
                    "error": "Cline-Rate-Limit erreicht. Bitte kurz warten."}
        return {"ok": False, "error_type": "api",
                "error": "Cline-Fehler (HTTP %d). Bitte spaeter erneut versuchen." % e.code}
    except Exception:
        return {"ok": False, "error_type": "api", "error": "Cline nicht erreichbar."}


# ═══════════════════════════════════════════════════════════
#  STREAMING — Token-fuer-Token (SSE) fuer echtes Live-Tippen
# ═══════════════════════════════════════════════════════════
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

def _http_err(provider, e):
    if provider == "Cline" and e.code == 402:
        return {"error_type": "insufficient_credits",
                "error": "Cline-Guthaben aufgebraucht (Cline Credits). Bitte unter app.cline.bot aufladen."}
    if e.code in (401, 403):
        return {"error_type": "invalid_key",
                "error": provider + "-API-Key ist ungueltig oder gesperrt."}
    if e.code == 429:
        return {"error_type": "rate_limit",
                "error": provider + "-Rate-Limit erreicht. Bitte kurz warten."}
    return {"error_type": "api",
            "error": provider + "-Fehler (HTTP %d). Bitte spaeter erneut versuchen." % e.code}

def stream_gemini(messages, api_key, strength, model):
    if not api_key:
        yield {"type": "error", "error_type": "missing_key",
               "error": "Kein Gemini-API-Key hinterlegt (Admin-Panel -> API-Keys)."}
        return
    s = STRENGTHS.get(strength, STRENGTHS["medium"])
    contents = [{"role": ("user" if m["role"] == "user" else "model"), "parts": gemini_parts(m["content"])}
                for m in messages]
    payload = json.dumps({"contents": contents,
        "generationConfig": {"maxOutputTokens": s["max_tokens"], "temperature": s["temp"]}}).encode()
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           + model + ":streamGenerateContent?alt=sse&key=" + api_key)
    req = urllib.request.Request(url, data=payload,
        headers={"Content-Type": "application/json", "User-Agent": UA}, method="POST")
    got = False
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                blob = line[5:].strip()
                if not blob or blob == "[DONE]":
                    continue
                try:
                    d = json.loads(blob)
                except Exception:
                    continue
                cand = (d.get("candidates") or [{}])[0]
                parts = (cand.get("content") or {}).get("parts") or []
                txt = "".join(p.get("text", "") for p in parts)
                if txt:
                    got = True
                    yield {"type": "delta", "text": txt}
        if got:
            yield {"type": "end"}
            return
    except urllib.error.HTTPError as e:
        yield {"type": "error", **_http_err("Gemini", e)}
        return
    except Exception:
        pass
    r = call_gemini(messages, api_key, strength, model)   # Fallback ohne Stream
    if r["ok"]:
        yield {"type": "delta", "text": r["text"]}
        yield {"type": "end", "tokens": r.get("tokens", 0)}
    else:
        yield {"type": "error", "error_type": r.get("error_type", "api"), "error": r["error"]}

def stream_openai_style(messages, api_key, strength, model, provider, base_url):
    name = "Cline" if provider == "cline" else "Groq"
    if not api_key:
        yield {"type": "error", "error_type": "missing_key",
               "error": "Kein %s-API-Key hinterlegt (Admin-Panel -> API-Keys)." % name}
        return
    s = STRENGTHS.get(strength, STRENGTHS["medium"])
    msgs = [{"role": ("user" if m["role"] == "user" else "assistant"), "content": oai_content(m["content"])}
            for m in messages]
    body = {"model": model, "messages": msgs, "max_tokens": s["max_tokens"] + 512, "stream": True}
    if ":free" not in (model or ""):        # nur was das Modell unterstuetzt
        body["temperature"] = s["temp"]
    if provider != "cline":
        body["temperature"] = s["temp"]
        body["reasoning_effort"] = {"low": "low", "medium": "medium", "high": "high", "extra": "high"}.get(strength, "medium")
    payload = json.dumps(body).encode()
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + api_key,
               "User-Agent": UA, "Accept": "text/event-stream"}
    if provider == "cline":
        headers["HTTP-Referer"] = "https://sychos.hub"
        headers["X-Title"] = "Sychos"

    def once():
        req = urllib.request.Request(base_url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                blob = line[5:].strip()
                if blob == "[DONE]":
                    break
                try:
                    d = json.loads(blob)
                except Exception:
                    continue
                ch = d.get("choices") or []
                dl = (ch[0].get("delta") or {}) if ch else {}
                rc = dl.get("reasoning_content") or ""
                if rc:
                    yield {"think": rc}          # Thinking-Modus: Denkprozess live
                delta = dl.get("content") or ""
                if delta:
                    yield {"text": delta}

    got = False
    try:
        for ev in once():
            if ev.get("think"):
                yield {"type": "think", "text": ev["think"]}
                continue
            got = True
            yield {"type": "delta", "text": ev.get("text", "")}
        if got:
            yield {"type": "end"}
            return
    except urllib.error.HTTPError as e:
        yield {"type": "error", **_http_err(name, e)}
        return
    except Exception:
        pass
    r = call_cline(messages, api_key, strength, model) if provider == "cline" \
        else call_groq(messages, api_key, strength, model)
    if r["ok"]:
        yield {"type": "delta", "text": r["text"]}
        yield {"type": "end", "tokens": r.get("tokens", 0)}
    else:
        yield {"type": "error", "error_type": r.get("error_type", "api"), "error": r["error"]}

def stream_provider(messages, api_key, strength, model):
    info = MODELS.get(model, MODELS["gemini-3.6-flash"])
    prov = info["provider"]
    api_model = info.get("api_model", model)
    if prov == "groq":
        gen = stream_openai_style(messages, api_key, strength, api_model, "groq",
                                  "https://api.groq.com/openai/v1/chat/completions")
    elif prov == "cline":
        gen = stream_openai_style(messages, api_key, strength, api_model, "cline",
                                  "https://api.cline.bot/api/v1/chat/completions")
    else:
        gen = stream_gemini(messages, api_key, strength, model)
    for ev in gen:
        yield ev


def call_provider(messages, api_key, strength, model):
    info = MODELS.get(model, MODELS["gemini-3.6-flash"])
    prov = info["provider"]
    api_model = info.get("api_model", model)
    if prov == "groq":
        return call_groq(messages, api_key, strength, api_model)
    if prov == "cline":
        return call_cline(messages, api_key, strength, api_model)
    return call_gemini(messages, api_key, strength, model)

# ═══════════════════════════════════════════════════════════
#  EINGEBETTETES FRONTEND (Single-File-Modus)
# ═══════════════════════════════════════════════════════════
WEB_ASSETS = {
    "index.html": ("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", "text/html; charset=utf-8"),
    "css/style.css": ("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" "Y7ZWtb6heUVQJfv+H/SR/1A=", "text/css; charset=utf-8"),
    "js/app.js": ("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", "application/javascript; charset=utf-8"),
    "admin/index.html": ("eNq9PF1z20aS71uV/zDG7tnkmgQpWXYcUqJXtmRHifVRlnK53VTKNQSGJCJ8MJiBKNnrqvyDe7i9uqqre7iHrfsL93JPl3+SX3LdPQNgAILUR5SrXYvAfHT3" "dPf0x0wj2w/2jl+d/flkn81UFI4++902/rKQx9MdxxcOtQju428kFGfejKdSqB3nm7PX3edO0R7zSOw4F4FYzJNUOcxLYiViGLcIfDXb8cVF4IkuvXRYEAcq" "4GFXejwUOxtuvw7HS8Ikhe6ZiIQFy+fpeX2owjFdmmCN/H3/ef+Lvk+DVaBCMTq98maJZL/89De260dBvN3T7TAgDOJzlopwxwkAgMNmqZjsOK7bm/ALbHHl" "xdRh6moO6IKIT0UPGh5fRqFTnT1PBYyOhadyGDOl5nLQ602ALulOk2QaCj4PpOsl0W0nS8VV4NFM5qWJlEkaTIO4gHI9xp4n5eaLCY+C8GrnOFOTQA0W05n6" "09N+f/gM/n0O/573+w/NkJMwk4+/4uc8VfzxKY+lHr0Fo6wZD/1AzkN+tSMXfO7oxUh1FQo5E0LVVml1lGwGsnrU4cLTi4udp27f3aSJvVz3xol/xbyQS7nj" "cBRfF1twDHQ+6HbZ2+M3B0es28XBfnDBAn/HCRPgz6mXCgFCNZOpDTSLGmEwYzS80uvx1Nd9Tb3jlMdFd3XAQoTAZtGFgYnDaEk7TsRTmDboM56phG1szS+d" "0el2D6aVMGYbo9M/v/pyW0SjY+iDH1j6Rtk/H5HOsv/9b/aPIl3wUGXxdLs3z4m0oFVXv5+mtaULaBlVJgTxPFP5oEkgQt8hACLiQZjrvXkBQXtiloS+SHcc" "oqm73z2kLlwerH4eCgXjMylS3KDOdVjm0LBIgOEGUflewXWim1Udj5elKez4bjEtxzfOlEriHOFYxQz+decpbOD0ip4nWRhqGuDtLTLHGe3GEVAmwDro+Tm0" "eZWJsyAGzf5LNgU7yeIsZZOf/yfVdiWQKuUqSRGGlk/O7PzXaOze7umXL4933+3VtNbnclZT2lng+03qqncC7pEmdV2jqNTVjcic1nVxaZgWI9pP1M9Ekn7m" "RtTSo7oSGv035mEwCcXlkIfBNO4GSkRy4IHcRDqc8vlgYxN3RUGCnPOYeIE2L5Nn4lIV2wkNW1cGHwRNGpLhH1zwtNXtRpkSfntII7QJMx3UAj2gMoCxC+C9" "IJ4O3P5zEQ0VQO+CzGI5SdJokM3nIvW4FLhLkJCSrGaVkhH9+KAKIrX1KclAR3bHzQpVMMt6WpLsIgWL2iBZZItslix2AeW1lu4FN6ou1Vmi4GXU14iXRoZ8" "LKD7G9i/bCokj5QZuFJLrkd5HIMHENfi3AUOErfuAeVLDr7UvxblGyFB3Ok9IHyVCj9AqVyD8Sw5F7HsvkziTK5kcGkq6oSAQorQEv1s00BkFyKdijFqGrQ1" "rUElSTjmaTl5jVWeBhfim6BuhEkpeHweBh6gZK0zXFIo2iyBbvbNwV5vn9zETTHsRkkGhtRY/jiLxriDgKkZvG5CjNHHbS/mO86GeTYe9VJHkoONrb5tOK4z" "+8XufAPIc1Eww7XK/qyZs9uIY/fkoPu1uJKsdSpSEEq7KpB5kyFznzabMh07QKwDpEXGSu4FghF8GcQ+mwipWBAxjYuhYxJpKKaKZdC7ECnYHjbJoGv37dt9" "RhIci4Bh8yGIDcQXAwfiTH1QLsCFfcr2wTiCZFmcCBVMIWT+F43QQIuBADR2H0QwVW4ZhVTN/rV2GlwKWfcBeyPQb4Ls9FZKL3SD7nZGv/z0XyCdEQY/b9Lk" "R3scvDaMeoXWxhpG77VxdxYvcRAZfgWaGS1vNrP8BKQxCZNF93KAAUtFRxUfU+LBWNlEge62SuHfzDAGMpQZvdKmKt6OwB0XL1qFi9fdcxUkMWozNvQQXE+Z" "GNrGRuE0cgfDtLcQsjgGtw8pVIheb8d5WoQfIporiLXfcl8wYp/yC+AIyV5br7q45gBhRUR0erL/7t3+UffweG/3rRUVGTKQpRBIMBMN6b3M471wuhwZRYnP" "wybXSR0mZNqePdHiJB9AlvPJqGZB9PhLG9s/gRL9x78WBmMp7qnMzNOUYvcXIR0avhIo0oERx7zRdJ+Lq+44TLzzih6RRxm9SWGnb/f0yw0ML+B7J7jERLdi" "3D+47KXLDgMpIezLvJnTKMSb07XHweo00CVFCEluM2F7GcTOoMFOVV+TOTbmjmHjqTPaeAqUgtFCoenedTOe9J3Rk/5tZjyDGRvsFNIsX9xk/MbWFszY3DJT" "boQDfNpzmPQ5O+PTGyFBD0jME77m7oxPVMNEiFtp2A21QbNF1t0wmGCgsaYksP3J14PpF2BjDUdZSyvPF/12Le3tqmQ+eF4J7telDJWtM0kS5ayJvu3t84rH" "HoWQ43EqvFmTP2+ODCphO4E6xpwoNwjXBO01A3aye7B3G+s154H/68zXSQiZkhX5rbdfBt89GzAD9e4WjBbBM7n4+e+zEJdxc5uBuHH6WoMx5jLwnNFL/KED" "wI2n/XPWYxudzUP42TpkuRu9fg/O08TahSdpQgC3+gTwSecpAtzYvA1EiGad0SG/1JRpkjb6RFj/NnCyEJJYSNzwh2A9QRibmqL+rUCNM4gthYRo6aV5IoDP" "EdQzIm1zLcAlA/T/5EFIE2/iQu5m3jfQUt9k+NYT4A+OP0xirlgLfA/a+PZN5j7dfPpMT/6Kz9Lf1C3cTSrNLuAWAQhK6TY+J/ctv50PMRbszk6kkl4aYOhG" "XqcikN6Mh+r2vuTb3Xe3ioQXPP2VofC3ACGLp6BMOoK5xpkYhPfsTAzUuzsTXEX3iHuzNPBmqkEt8byPp4I3aCYiP5RTh6XJAnq2aopYBQ05MGXRlEHApkBy" "c9i/maYa9txLuGNgoaLWRX9DVd2WXhrM0aBgIgmRHzBGOcPPfgd5Pts9OWA7rDXJYo+sVavNPiIQ7JtBD8iPDLU7S6TCM+Yh9gYT1oLenR3m4IAQOx32178y" "07ix+bnbh/9t2I3fDQYb3zttlgqVpXEJWd+QDWENvR4rwLHdoxxTMRLcOt4qhBreJAjFgBA8KEckqcKWagMNhyh+Rc/W1hOnrbloaCsu6D6A8cxcXzi07BWU" "f/a7T+1W2zD07Pjr/SNgnFNweO/w4Oj9/uHuwVvdrBe6IOMMcg6T6VQxyO7pCAevKdBuf8mzuerq+yQZCFBkPA3TDb39WH2ANhFrDHg8IAH2d98P0TAVsvxD" "K/BBnDnZfuJlkYiVOxVqPxT4+PLqwMdBQ/bJmiek11LWxFPQmHjaQm4BfWHIXsAy2ICptpsK2nut3ncPt0fOo+970w4rdckzymTgfGTOQ2cAf3g0Hzod5mzT" "W6joZUQvU3p55DzClx+zRPc9or7fP/li6LBP33nfA72aZotq0JuwNed4cx0JNUv8DkNDViVhIpQ3a6HSP2Z67EcteD1lYH5RUZw3+2dOR/ei+QUeD3AJr/Tt" "dfcMfCKSxefzMNAK0fsBE/YO280ASBp8oEYY8lKAuUmZA0i1enwycJHAAf0Fnn51enzkSuJ1MLlqaeIHeEIoJhDe+TjlU9tVIHdrv6aWoFIXCWgha4w+u0AY" "LLiyvUtxJOcDNuGhFB0GmVSSAqnmhDIm24npFTzgcTT7RDwHVa8wnS7abJtBN5Cgi39omcvItksBkAvrimiT6HHzhR5U3AiacYV5eaAh4e6eL5BqOUsW+2na" "cl4GSgmmLzTp/DS/ddT7CVIs1wEW6FWSlrCK3J0eUe0syd45OT4Fkd9O2jVZ1oT4UTNkoH86LF/uABmghXRzkdbH+e18Bcgw303O2cOHzHcD+Z5upopuVlgl" "31WYDgzz9qpx8t2C6fRQDFPpFZBEtvlUJSlEya4U6kCJqOVIKtnQGN8TdGChwYNkM1JB1hJAzqccIF0q7nE5MyoBbGACFLFYiUV7IXg899Y3mt1dz8NLCTKZ" "f8mmaTCZYIK9wHA3VSj/CtQlWLBSVHja5/o2GR3rRMzCKVi/WQgrjEsgWkxa+Qv256AilBapvtH74kofVi9CF6MNo0XQH1Eb+Xs80XW57wMLAZSzZNAsHukF" "5LDNvXO7DsYEmppsGGzdUdtjUxFBaFobHibcxxhJoqpBrOKda0uAr9h3KpQCnZatOhtCukLNSSQjTBsM71U7xZb6+EmjaVAkTc5KXWpUoYqTXbfWRr6sYmIj" "YxpsVAVxKe0GSEawdatZ4a9mXNVA6Rt15x4sA1BoXc+3a9pINgO8+S//9s/mqoQl+hYYHA+1Hk8m9D5sBmcKgvDayAKnL5Bk5nlCyjbB0k06sG1raEB2k3da" "T3GVKMsl9f7IfvnbT/B/E+rr5z/2rBDpNJjmorPUt9D7igaTCvZomnON4X1Qs1fahGn7QvFlabcg+s33iwkDtTl7B+kB+DRY4ocELA/rjphMJujSUp7JHLDx" "aJZR0r5U0rpqnsd3ifjchiFRNA4IypnRLnwkkXKOZL4TQEzsm/vHLAYV5fSOB8h7XGHMifAshgLYodVIekBPwzymxvmFccnmPoDByzNpjH8pRFzNmMdnPIUY" "9ZvAXxJXBVYZdaixNr3FRVm7jCOIFDcU8VTNCimpsRvEsUi/PDtEx/fo+ns1felav1fM79geDe38Qa8qJ06CHAUuRVMiIX4QLdg60GzpFIdwtSDPbPHW2NXb" "ETbVBuyifpt1YWS9sWTi0sI0bjficwtVVuAh8mizIXlF4JAr3AtgDFX55Pkp96eC0d8uDXRGpsCISnAe5fMGGtaYqjvKpH4duDGeDpd1HlV4GqJetX3Etg6g" "sWMjshf0vAwV4a6BYKzMyJibfP6wmiqi6kBkn0OFdx/fc76COSc1sYY8Ik3LtYtKMR7BOEy7Mh2BtZumFZD1QFOx9R6T8vZ1aLy87gURHULi46YQP/mQL6VS" "vAYjqADiGKtdtNuVbQyN+mD5krforIXJAR1fdPf2nZX4KgU1abLoctI5jbhkfIv0A8/g6uK8UfUWGBCOkPUxHsjJNGV4YIIrzFx4hN9HDqP6Yd2KfMMJb8UE" "lttu04DRCbRANj6NxSyyTlWW1GQtZcXZYpW01XRptNWilkdtm0erMdpYsEBnDZbHm0/PixuAHM3tseAh1Bosv/z7fzI8nLLXUhF3Jc1Al0jW40863HNjrDOG" "zMUoP3vQOKKqKa1la3VHFcpibcquVaElV01HMJSCkFtYBKmfu23w2uZkx5hI1LDb65ZNZ8TPxV0oJR0rqTwHowwuG8JpcGN64AnWzzBuimrBDINO5ZWjhWrW" "SL6LrqZCoqRXqtE77P81aipFuAb8rnV32ailpUrlJ1yNbmy9llVVC93aaor2YyVrd9i3MzvL2rweYf3G3Jaikxc45jFNEaX/kARxy3GKACOJPawthJChjClE" "JaagVFi4iuI4yIsSKaRqOd/ldH7v2HHpAxG2q8EthewU/kGyjJNAMXAVHQaTq63QYIGibjQfZBfbDH+0+WvRdCpXzHEXBw7FLLLZbZbMRXyiL4hw2vrx6H7a" "DEjBGRqLOVNbg4gMqkb0rT7gX4+o3PyEijanxqXSTKyelxu3+iyicPU0vVNRKPCLZmM9dbjvTOqWl6SWqTLMHOY9ppS07U4SL6Ns4NNqylGVie6X/GZU6wnI" "05e8ytJPSyl4JQspjlfyuut61mnnEMNirCmYbh48CUIFfKtG3XnQmAezlLvXwZqi6DuBLcxVI+S8+rkZNHRmkJmUoGWH2dAxlr02YAS8nTVxo5ZDmasbiliP" "GdMET1TF2mP7F0CctBP58ujN3my4BzvMNwUFHbwMjJtyedrb1okUKuaAFSAGBhBOH9BfOhx0StDvI30dPihaaMk3OphFNlbPIKonbs1HjNXtp2GSwVwEsZ8s" "XC+JJ0EatZz8OPRDBtbAO4dZH0T8gr1OhehS3c5jBqoe+zz1u4blva62i7C+QLCjTH3AE1CKYSByEfoUtWKWK9zUFqKJnb8hP6o2DG2ixRQ7xmyOIGvnHU1X" "bcChCfyRee4eSSQPMWn6IS7YC2DpEDoZli/HWi/Yvh1m+fhUi7WiQMFiwADEbP/gzf7R/hGjT5vQJsVFJOaamHfAVsSeL9geVvQXwefp8evjd2dW8EnXI4iI" "ma+g8JrRhKgg7kyEKpi6znCVYsHy1+gAiEN7l+ZdRX0DYt796QSzrwnojK3NwMykqnitHCmhDNHXrj5RqrtgTVV9DjqxXCcyyxhDCl0u6dIylpcUdNFpW+AP" "89MZsMJ26cTS4Sa2DuiesJWBruUJETG0AgHrH5pOo/P6kmuOtaubKvaRAfZ5mlb7ZVz2LR7pCypIsWgjooqOUKCzpB8V9uJ9rZR8KgaE96aqsmK11RP/FYbE" "OgWwrGrmYvt72NVBEZAyx8+LtdgkxeslUyqknEIh8PCMzlQiftnqd/TzJEwSsNsWSNalA1Q3ThbAayr367ctXsoSZ/jz3zNACLE9VvPzcYnLz3Fp+Ogonz/b" "AkAdKtewuqDvH0wfFj0+ozFRwxjqoprB8no2yUgf4wQMWGkeQBDY8XiHYT7hsDOrb1b0zajvVPlWb4SusvXAxzT/waxdjI1o7CHYELvAAjpLTTO7GPm4fhfb" "EbuWan3O/e1iu5r2brvYrq9r2smVKklrQL9kqhlFlbXA0sprOQFrYWtk38Y81DMoTiF8U4Cl48AVzkB3Dsz0G25y2/w3BwTZGFwpnlfY1ivlpriglozUaxB4" "hOKyItp6lkKzrB2KgEGPA3nEj1owu+ob76BVBuCl0RDTVCiazXtSJJw3wCEoB7V8sVjLfTRLahcq97cJrG9i7rYHyo9cmnaA/aXJ8gYo8N/O15XJJMzuwBIR" "fRnjN+k1ppWWUpurrkKzx5gvWMAG5veG6UNzCchtdkPtNrO8qW9YizSdN7zTrBzKYApZ++pv+T55St3vz8XVe8CF8XL5sSNdBOvKIquxCr38VrABNnTeGbL9" "eeEyaA97bw27lEBRWwfhByWuqI0ihszN2Ts+NJjegnQE5qBL1ZblBo5bqFPiAgbFtcISqtND4eBxmQiXUZlZJugBUOV/MgH0l87s4IEKFrQG4ZCiuAGGwPoh" "+o8rFGKKpbG60K0PWvaRDfouOzAVCAU8faF1T8DKT/SrC4CWyiD6UtgaUvqFcphl2e9Ane1pqiSarw0t7Ev1DA2Gqh6mlgCLiu11EG8S+S6BNPXI9w73+LzC" "e5NP1Fl0A+y34lPxHdgqiOVR8hhTe+PpD2Ly89YXdca3dCAgb1vnz2Mw0zCJ5o5YH4wCPQ7MGVgJp+6kCJA5DdPgjNuxHbE+uO00ekETp3SIhHZpxa5lj1UH" "oLe2+ZBsHc+bQsLVTK9+g3HvcG8kTS+TKolq8mwIp+sCBelhpmama5Gal5pQm2LvRqnSKWQly8jlisg6tRAdZ3/8lIcyGB5gbG4J+HqeFRKueA0F/GpVI4bc" "H+mZVEZLRXO1M7AvyaNN8ePk7hkfD6gISLB34sdMSGUqj6rlgLptKRjBP1gTivBggS2kqcOeF9ctazzkRSCDcRAG6gpS63gqmkWvw5LauiCdNMvSPDDLwtol" "WE73dXKeyeJO9lxlPARcItVVTAUjYcYpOHhI80WgBuzr/YMjrOFOuuQ86e5Ux0+MPumJp4ow/CB8PAjMJmk2YcS3opTUxW8ChvgNRvHxxXbPfIW/3aP/itv/" "AevmzqE=", "text/html; charset=utf-8"),
    "terms.html": ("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", "text/html; charset=utf-8"),
    "privacy.html": ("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", "text/html; charset=utf-8"),
    "refund.html": ("eNqNVs1u20YQvhfoO0xZILBRibLV/Bj6C+zGaQrHrRE7CZrbkhyRCy+Xwu5Ssl0U6Dv03lzyDOnFp+pN+iT9dilakpMAvWjJ4c43s998M6vRN89++eHi17Nj" "KlypJl9/NfIrKaHzcZRxFCwsMr+W7ASlhTCW3Th6ffG8exDd2bUoeRzNJS9mlXERpZV2rLFvITNXjDOey5S74aVDUksnheraVCge7wcUJ53iybGxTjhX69wa" "mRZOYSvTv3/8SefXaVHZUa/ZBwd8uiTDahxZd63YFsyIWxiejqNeam0vmGM8PZ2PH8V7cT/ECVY8EMWKc6HoNyrFVZPZgJ483ptdDWExudQD2iNRu2pIM5Fl" "UucDeojP1Pc/B2EjkuBuwTIv3ID24ydD+n0DutgH+hRMdKeilOp6QHNhdrrdYMp2h803K294QP3H24H3KBi24Pr/H25/C67fR8YrxLRSlWldHV+53e0os077" "pGQbb4X5ffzoswjd/j2MOBHpJZwzaWdKIFGpA1OJqtLLNq1uUjlXlcA92ED9NjuYpo/SIQXgjNPKCCcrHEJXmkOYUa8t4qjXijOpsmu/ZnJOqRLWjqOQShRK" "PRKt0Sd2p5Jo8kAJY4b0rjbLW2R8U5f0ok5GPdG4FfubiuzSA1HOhvRWZmxMPd2QKBLZb1xmFJIbR815VhUSUrvdaHLuhM4GdM4zx2XCBlLqPx71ZnBt4vUn" "+w/pQuSMlKZGcsYa6nI2F0ZoF+L0V3Emh0ox5Xwp6ilajc7U8oNm2rlg6zp0JKxMO3Rmqg6diqsOvVbOCNhri0JYu0uXy49aw2+UTCQeTCFUQvNK0yoDPeol" "IZQWaUEZl3SCSMQNH+xowQbpheasCkQ+4hws6gxUxXSMKPTKk8p3BMJ3WqncQQ0IhOwNvVh+LJiWt+DCh/J4tbEzj5MrsIv3d6JQnv0F5/E2VecVJQxajMit" "o6wm9kHXBVuTVauw4knJyXH3VEhFQkOeTLL06lgJQpYzg0pFk5/wAJbq0kuBCtjYQE+O6bye+QnXPcz8BhQEiGvsI3ZAmoKUv9Z5RPRdCJWwpDNMEpRtzmbB" "OmMANul8EU8YuAX2stqgEChXgxGnVUkvXRb7OtHOKeMryKBqSq9812S7tK4rgskcfL9lc+lQ3Lswo17gpqV0LW2GtDfV9oZNYkSNkhgqRILCZMJCfrgMbkKl" "aNt3S0oxnUoXNOTVUAqFZDQdJtgNa1N6mUuH60DTS5Y2HNg6WZbezdDPtbvB4hEgM5wrWO92itpmoYN9JuhiqnVGOnjf1AH+hLV2WtqOT9uG3O/l66vjVWkd" "+igLbOHMQVzQ7fJWqUbCSlpsH3oIDxw07ox0rsVRLJMWztygeAFrLYemoU7F8n0OHsNB3tXW93zlaa01mmF5Wxh3T+6HtdWiKH1jrstyhDAebwEqQhlKUG1t" "UyrauYmPYlr4OWKKSkFtJ8sP9ZQDP+uMWGMcCN00xNrsQ4gkZ8WFbts9Jh/xxPe5zIMrPvjfN76y1fI9JOFfPdK6r9A9pY0mvoq+lRP2t2nwbkdtOxou7/Xw" "PQ4uQLH2BWA/2kB1yU836XguUMBA6TPJGlNB+xFNGoETYQhyCUf3G55z4SdQs2HdKfjnA1B0ovZ7jPdIuPCV8SEW0mQdGKxjeDGs0xDxUGNoecb9iNxS0RfO" "snFPWekYd3gFkqLJJ5wd/ngUZtA/f2/wiSk1F+l1NHkmMPpBB8736S784rDR5N4Y/nTj58feqIckwyXbru0l21v9WfwPzh15NQ==", "text/html; charset=utf-8"),
    "imprint.html": ("eNqNVdtu3DYQfS/Qf5iqQGEDK+0l8QV7UeFkXduIb4jjAnXRB0oarQhTpEBSu14XBfoP/YC8GOgfpC9+yv5Jv6RD7srdTdwiL+JwNHPmPhx+M754/e6ny0Mo" "bCnir78auhMEk5NRkGHgOcgyd5ZoGaQF0wbtKLh+90O4HzzxJStxFEw5ziqlbQCpkhYlyc14ZotRhlOeYugvLeCSW85EaFImcNT1KJZbgfFJWWk0pi7h79//" "gKt5WigzbC//kZDg8hY0ilFg7FygKRDJVqExHwXt1Ji2Z0dEfT8d7USdqOexPZcIgEjghAn4FUp2t/SmD3u7nepuQBw94bIPHWC1VQOoWJZxOenDS/oNPffZ" "94LkBIYF8klh+9CN9gbw2xp00SX0nKIPc1ZyMe/DlOmtMPSsbHuw/Gf4Pfaht7tpuAOesQHX+3K47gZcr0cerxBTJZRuVC3e2e1NK1WroQRv7K0wX0Q7zyKE" "vU8wooSlt6SccVMJRo5y6TOVCJXeNm6FibJWlYS7v4b6bbafpzvpADxwhqnSzHJFQUglsTFjVaYIv9HJ82R/N1klYLYqx16n48WH7abmw3bTv4nK5u7M+BRS" "wYwZBd7zwHfGkDVMF8dTUwXxd4JpPYCbWi8eKcB76s3jOhm22VKt6P7btGSru+RW4O2PgqW3q5oxLu12EB/ICUtQwgTLxcPiPXz8E3ZgPD4ativSXqL24h9R" "M2lnNE2CpwVqaMOBTDha1GSnt7LjDyKS+IzdwZFmhRy2kxiGpmKyichlLoh/Tri1CFMlhLGLB5nxCTlxToMrAckzzej+C2WONONhohvoZ5CuSHjxHqGWGRyz" "2si6LFF/me7l6Q1caNsIt2CMtTVpQTsn8zFtZOENVZfd2vWID8MzxkX/ecfqyu2fcCnz32FdX9nwJDvX0fMwOaMcUaZ0QU6hbIFR0li4QS4QxOIDubuG+T9l" "g3zxqIEg4EQWTGzE8VQw2DqQhKh5bmHGERQ1x/Ym6jGX1OKGuk/DDStELSeGJTOe3jpyHXVMAJ9LAOpciYmFxWNCrUTtcknrza1KVcKpzSLXNC140YELkcEr" "yh3OW3CqZKYkHL5+eQZ7B9ctZ4Lio6zyiUUDbxYfiKI7Bbp1hpoeB2lB5fDWjXC2HTlpVwDfwdS+pnJDRCT1DGk/1DllJkFjsfDzQJXyDjpDSwcHlDwNFJTL" "v0GRGJcjnflE1fTGaDe5q2GlW2mC+Ly29y78BN0CJwqlG1dnyGUZ3eyhTjRLCxut5XltMRhukXasIsQg/szAwdErD/jxrzXjleZTls6DeMzo5SNL5MXnUvSl" "oQnit26ZoDaWWesr+Kkgp6VC3RusbxdGvUZO+q3WnM1Wa68e8H8AzDaQWA==", "text/html; charset=utf-8"),
    "404.html": ("eNqVVtuO2zYQfS/Qf5iqSLDBWrLstTde35qgaVH0oVl00wLpGy2NJNYUKZCULxsE6Ef0c/rWP+mXdEhJvm2KoLuQRHLODOdyOPT8qzdvv333/v47KGwpll9+" "MXdfEEzmiyDFwK8gS923RMsgKZg2aBfBL+++DyfBYV2yEhfBhuO2UtoGkChpURJuy1NbLFLc8ARDP+kBl9xyJkKTMIGLQRRf2kmUUJrEBZZ4Yitlen0JtQ4T" "eoUT5NfxJL6LUw+23ApcjuIR/PPHn/CwTwpl5v1mlcSCyzVoFIuAk3oAhcZsEWRs46aR2eQB2H1FO/GS5dinhetdKYJz1UojoSUmtjNQWFuZab+fkUsmypXK" "BbKKmyhR5f9VNpZZnnhNSLQyRmmec3mw8vkd+4kxw28yVnKxX7ytbcbtdJsX9tU4jme39LykZxLHz1vIvajN9Y9szbRl1w9MmgY9ItSJxvOUm0qw/cJsWRU0" "wRi7F2gKRHsR5Ymgddg51ffLEY083M9oABDJLNxqVsEHNwOolCHSKDl11igdG5zBY8hlirspDGZQICcPaRjHm2LW6LTuTSETuJsBEzyXIbdYmikkxBPUM/i9" "NpZn+7ClzlFQsTTlMp/CcFTtvMGPnV8J0yl8AIs7G3qjR62S7RqWT2F8G1duV0nEaT3nBiG6NZDUK56EK3zkqK+iYS+a9KKb3uDF7GQPlWIXu6to2FRmChum" "r8LQL6Wk4AfbNniq4OxExfBHJNcEK6urwZC86cFwuNm6N01ImaqDYZe56K7VFWgpltBULPEJCKN4hOUM/CGbgtXEh4ppirhVoP1Xa25DnxBjtVrTtsNq1/pK" "ZsjTBtpACpaq7RRi+ndJOsGFuVDbDnySukzwZI0aRoa6R+YaCB5r8mqN+0xTOzAHXJu5+FkP7m7c65ZexI1nVDflArN7T5uPDe5u5DDjM2k0HrfyQ1EsyzvL" "B25x6bO4EipZu/prOplkekJhUXSOAQcm0QwGHZsAVkqnSAkd0LJRgqdP89BiQs1SXhNrb+KD9mdJ0VR/MHAunLHk5YEll5WOblydfY18lTOlyynUVYU6YQYP" "FLis6/nJKAaUxicEHA4d/0aOfjcN+5pchStlrSrdyXWenpui43++Z1lbvIxwFI2d5oW54eTMHEsckQzZu+gKOavIxtCB/7MXXLLMH2SKUavylDHxDE7S5ofU" "qvC9j90dbrDqgn8neKkkOgxtNu93jXDe767flUr37pvyjcuoMYugbZGBb5gXApe+RvBUpNzNThfivE+CT2OI6cHygVobE7BBTRVAeQYvBssHpFMIkieFhRyz" "mnoxYUjQQqrlG46UqJ8VFQ1wxym7qG2rcVVioV8AL9srOfwJ7WM0X+lWnf5+5SgEevS2pnMAhiPU5Qolk9L665xC0bBlmowiFGQ+mverT4fUMiA42J+zTrqy" "EugJK00NR+8PF1Sw/K3Wf/+VrOGxLuGHejXvs0+rH1RYWnJJiq/dN7xnEsVR6ZjBbnT8dvXt+19i/wLI3AeU", "text/html; charset=utf-8"),
    "favicon.svg": ("eNp1Uk1vgzAMvU/af7DSy3ZICCEEOsEOu+y0H8FC+NAYQSEt9N/PoaXSJk0iefbzs7GtFPO5hfV7GOeSdN5PL1G0LAtbEmZdGwnOeYQKAufeLG92LQkHDkri" "R14fHwCK2jTzZqE99KOp3Lur6t6MHvq6JJi6xphF4HKFVZQkRm+DWyKmzt5OYJtmNn6TBZ9qO1hXkkMe57rJSfSPPP4j5+pT1fIuL6LffV37ju6NF85oD0tf" "+64kOBd0pm87f7UdjhwrAk0/DKH0J6/j6la6mCrfAQ75ISUIrmnCUjyC5kxSyXIaJ+gqqiDG+8gkZBjIGPqCHZFMQELKBCgM5YjhiBBmKUYEy/CWGOPIZBSL" "IHekcrsFy4HTFNmEKozif8m+Hri1O9rRhN04+2VKcnLD06F93gl6mzi9E2FNuppK4uxprPchde/0YEDjIiRq9QUxLAZhX8teOWQU4b0g/gAsK5qT", "image/svg+xml"),
}

def get_embedded(rel):
    """Eingebettete Frontend-Datei (gzip+base64), falls keine auf Disk liegt."""
    if not WEB_ASSETS:
        return None
    key = rel.replace("\\", "/").lstrip("/")
    if key in ("", "index.html"):
        key = "index.html"
    item = WEB_ASSETS.get(key)
    if item is None:
        return None
    return zlib.decompress(base64.b64decode(item[0])), item[1]


# ═══════════════════════════════════════════════════════════
#  HTTP HANDLER
# ═══════════════════════════════════════════════════════════
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        try:
            ts = time.strftime("%H:%M:%S")
            sys.stderr.write(f"  [{ts}] {fmt % args}\n")
        except Exception:
            pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With, Accept")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")   # nie alte Frontends im Cache

    def _json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        ln = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(ln) if ln else b""
        self._raw_body = raw                    # fuer Webhook-Signaturpruefung
        try:
            return json.loads(raw) if raw else {}
        except Exception:
            return {}

    def _get_user(self):
        """Auth per Session-Token (Bearer). Gibt User-Dict oder None zurueck."""
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:].strip()
        db = get_db()
        row = db.execute("SELECT u.* FROM sessions s JOIN users u ON u.uid=s.uid WHERE s.token=?",
                         (token,)).fetchone()
        user = dict(row) if row else None
        if user:
            # Zeitlich begrenzte Sperre automatisch aufheben
            if user["is_banned"] and user.get("ban_until", 0) and time.time() > user["ban_until"]:
                db.execute("UPDATE users SET is_banned=0, ban_reason='', ban_until=0 WHERE uid=?",
                           (user["uid"],))
                db.commit()
                user["is_banned"] = 0
                user["ban_reason"] = ""
                user["ban_until"] = 0
            # Zeitlich begrenztes Paid laeuft automatisch ab
            if user.get("is_paid") and user.get("paid_until", 0) and time.time() > user["paid_until"]:
                db.execute("UPDATE users SET is_paid=0, paid_until=0 WHERE uid=?", (user["uid"],))
                db.commit()
                user["is_paid"] = 0
                user["paid_until"] = 0
            # Abgelaufene Plaene laufen automatisch aus (zurueck auf Free)
            if user.get("plan", "free") != "free" and user.get("plan_until", 0) \
                    and time.time() > user["plan_until"]:
                db.execute("UPDATE users SET plan='free', plan_until=0 WHERE uid=?", (user["uid"],))
                db.commit()
                user["plan"] = "free"
                user["plan_until"] = 0
            db.execute("UPDATE users SET last_seen=? WHERE uid=?", (time.time(), user["uid"]))
            db.commit()
        db.close()
        return user

    def _ban_info(self, user):
        """Sperr-Details fuer das Frontend-Modal."""
        until = user.get("ban_until", 0) or 0
        return {"banned": True,
                "ban_reason": user.get("ban_reason", ""),
                "ban_until": until,
                "ban_permanent": not bool(until)}

    def _require_user(self, allow_banned=False):
        """Auth + serverseitige Ban-Pruefung. Gibt (user, error) zurueck."""
        user = self._get_user()
        if not user:
            return None, (401, {"ok": False, "error": "Nicht angemeldet"})
        if user["is_banned"] and not allow_banned:
            d = {"ok": False, "error": "Account gesperrt"}
            d.update(self._ban_info(user))
            return None, (403, d)
        return user, None

    def _check_admin(self):
        """Nur angemeldete Admin-User (Session-Token). Kein statischer Admin-Key mehr."""
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return False
        tok = auth[7:].strip()
        if not tok:
            return False
        db = get_db()
        row = db.execute("SELECT u.is_admin FROM sessions s JOIN users u ON u.uid=s.uid WHERE s.token=?",
                         (tok,)).fetchone()
        db.close()
        return bool(row and row["is_admin"])

    def _serve_static(self, path):
        """Liefert Frontend-Dateien aus dem Projekt-Root aus."""
        if path in ("/", "/index.html"):
            path = "/index.html"
        elif path in ("/admin", "/admin/"):
            path = "/admin/index.html"
        elif path in ("/terms", "/privacy", "/refund", "/imprint"):
            path = path + ".html"   # Rechtsseiten: /terms -> terms.html usw.
        rel = unquote(path).lstrip("/")
        full = os.path.normpath(os.path.join(ROOT, rel))
        if not full.startswith(os.path.normpath(ROOT)):
            self._json(403, {"ok": False, "error": "Zugriff verweigert"}); return
        if os.path.isfile(full):
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            with open(full, "rb") as f:
                data = f.read()
        else:
            emb = get_embedded(rel)
            if emb is None:
                # 404-Seite: echter 404-Status mit moderner "Page Not Found"
                nf = get_embedded("404.html")
                if nf and "." not in os.path.basename(rel):
                    data, ctype = nf
                    self.send_response(404)
                    self.send_header("Content-Type", ctype)
                    self._cors()
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self._json(404, {"ok": False, "error": "Nicht gefunden"}); return
            data, ctype = emb
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    # ── GET ───────────────────────────────────────────────
    def do_GET(self):
        note_request()
        path = urlparse(self.path).path

        if path == "/status":
            self._json(200, {"ok": True, "server": "Sychos Oracle", "version": "5.0.0", "build": "24.09.2026-Final",
                "uptime": int(time.time() - START_TIME), "load": len(request_times)}); return

        if path == "/models":
            u = self._get_user()
            plan = effective_plan(u)
            is_boss = bool(u and u.get("is_admin"))
            paid_ok = bool(is_boss or plan != "free")
            self._json(200, {"ok": True, "is_paid": paid_ok, "plan": plan, "load_factor": load_factor(),
                "models": [{"id": k, "name": v["name"], "provider": v["provider"],
                            "factor": v["factor"], "paid": bool(v.get("paid")),
                            "vision": bool(v.get("vision")), "reasoning": bool(v.get("reasoning")),
                            "plan": v.get("plan", "free"),
                            "locked": (not is_boss) and (not plan_ok(plan, v.get("plan", "free")))}
                           for k, v in MODELS.items()],
                "strengths": [{"id": k, "name": v["name"], "cost": v["cost"],
                               "max_tokens": v["max_tokens"]}
                              for k, v in STRENGTHS.items()]}); return

        # User holt seine offenen Warnungen (Admin-Warnsystem)
        if path == "/warnings":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            db = get_db()
            rows = db.execute("SELECT id,message,created_at FROM warnings WHERE uid=? AND read=0 ORDER BY id",
                              (user["uid"],)).fetchall()
            db.close()
            self._json(200, {"ok": True, "warnings": [dict(r) for r in rows]}); return

        # Plaene & Token-Limits (public – wird im Settings-Planpicker angezeigt)
        if path == "/plans":
            self._json(200, {"ok": True, "days": PLAN_DAYS,
                "payments": bool(STRIPE_SECRET_KEY and STRIPE_PUBLISHABLE_KEY),
                "mor": {
                    "paddle": {"enabled": bool(PADDLE_CLIENT_TOKEN and PADDLE_PRICES),
                               "token": PADDLE_CLIENT_TOKEN, "prices": PADDLE_PRICES,
                               "links": PADDLE_LINKS},
                    "lemonsqueezy": {"enabled": bool(LEMONSQUEEZY_STORE and LEMONSQUEEZY_VARIANTS),
                                     "store": LEMONSQUEEZY_STORE, "variants": LEMONSQUEEZY_VARIANTS}},
                "min_amount": 0.50,
                "plans": [{"id": pid, "name": PLANS[pid]["name"], "price": PLANS[pid]["price"],
                           "desc": PLANS[pid]["desc"],
                           "limits": {"5h": PLANS[pid]["t5"], "week": PLANS[pid]["tweek"],
                                      "month": PLANS[pid]["tmonth"]}}
                          for pid in PLAN_ORDER]}); return

        if path == "/me":
            user = self._get_user()
            if not user:
                self._json(401, {"ok": False, "error": "Nicht angemeldet"}); return
            plan = effective_plan(user)
            d = {"ok": True, "uid": user["uid"], "email": user["email"],
                 "display_name": user["display_name"], "credits": user["credits"],
                 "is_admin": user["is_admin"], "is_paid": bool(user["is_paid"]),
                 "created_at": user.get("created_at", 0),
                 "paid_until": user.get("paid_until", 0) or 0,
                 "plan": plan, "plan_name": PLANS[plan]["name"],
                 "plan_until": user.get("plan_until", 0) or 0,
                 "totp_on": bool(user.get("totp_on")),
                 "usage": usage_state(user["uid"], plan)}
            if user["is_banned"]:
                d.update(self._ban_info(user))
            self._json(200, d); return

        if path == "/chats":
            user = self._get_user()
            if not user:
                self._json(401, {"ok": False, "error": "Nicht angemeldet"}); return
            db = get_db()
            rows = db.execute("SELECT id,title,model,created_at FROM chats WHERE uid=? ORDER BY created_at DESC",
                              (user["uid"],)).fetchall()
            db.close()
            self._json(200, {"ok": True, "chats": [dict(r) for r in rows]}); return

        if path.startswith("/messages/"):
            user = self._get_user()
            if not user:
                self._json(401, {"ok": False, "error": "Nicht angemeldet"}); return
            cid = path.split("/")[2]
            db = get_db()
            own = db.execute("SELECT id FROM chats WHERE id=? AND uid=?", (cid, user["uid"])).fetchone()
            rows = []
            if own:
                rows = db.execute("SELECT role,content,model,cost,created_at,images FROM messages WHERE chat_id=? ORDER BY id",
                                  (cid,)).fetchall()
            db.close()
            if not own:
                self._json(404, {"ok": False, "error": "Chat nicht gefunden"}); return
            out = []
            for r in rows:
                d2 = dict(r)
                try:
                    d2["images"] = json.loads(d2.get("images") or "[]")
                except Exception:
                    d2["images"] = []
                out.append(d2)
            self._json(200, {"ok": True, "messages": out}); return

        # User-eigene Keys: Feature entfernt
        if path == "/settings/keys":
            self._json(410, {"ok": False, "error": "Eigene API-Keys sind entfernt."}); return

        if path == "/admin/users":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            db = get_db()
            db.execute("UPDATE users SET is_paid=0, paid_until=0 WHERE is_paid=1 AND paid_until>0 AND paid_until<?",
                       (time.time(),))
            db.commit()
            rows = db.execute("SELECT uid,email,display_name,credits,bonus_tokens,is_banned,ban_reason,ban_until,is_admin,is_paid,paid_until,created_at,last_seen FROM users").fetchall()
            db.close()
            now = time.time()
            users = []
            for r in rows:
                u = dict(r)
                u["online"] = (now - u.get("last_seen", 0)) < ONLINE_WINDOW
                u["ban_permanent"] = bool(u.get("is_banned")) and not bool(u.get("ban_until", 0))
                users.append(u)
            self._json(200, {"ok": True, "users": users}); return

        if path == "/admin/settings":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            db = get_db()
            res = {"ok": True}
            for prov in ("gemini", "groq", "cline"):
                res[prov + "_key_set"] = bool(resolve_key(db, None, prov))
            db.close()
            self._json(200, res); return

        self._serve_static(path)

    def do_POST(self):
        note_request()
        path = urlparse(self.path).path
        body = self._read_body()
        ip = self.client_address[0] if self.client_address else "?"

        # Register (Start-Tokens) -> Session-Token
        if path == "/register":
            if not rate_ok("reg:" + ip, REGISTER_RATE_LIMIT):
                self._json(429, {"ok": False, "error": "Zu viele Registrierungen. Bitte kurz warten."}); return
            email = body.get("email", "").strip().lower()
            pw = body.get("password", "")
            name = (body.get("display_name", "").strip() or email.split("@")[0])[:40]
            if not email or len(pw) < 3 or "@" not in email:
                self._json(400, {"ok": False, "error": "Gueltige Email und Passwort (min. 3 Zeichen) benoetigt"}); return
            db = get_db()
            n_ip = db.execute("SELECT COUNT(*) AS n FROM users WHERE reg_ip=?", (ip,)).fetchone()["n"]
            if n_ip >= MAX_ACCOUNTS_PER_IP:
                db.close()
                self._json(429, {"ok": False,
                    "error": "Maximale Anzahl von Accounts (" + str(MAX_ACCOUNTS_PER_IP)
                             + ") pro IP erreicht."}); return
            if db.execute("SELECT uid FROM users WHERE email=?", (email,)).fetchone():
                db.close()
                self._json(409, {"ok": False, "error": "Email bereits registriert"}); return
            uid = str(uuid.uuid4())
            token = new_token()
            db.execute("INSERT INTO users (uid,email,password_hash,display_name,credits,bonus_tokens,created_at,reg_ip) VALUES (?,?,?,?,?,?,?,?)",
                       (uid, email, hash_pw(pw), name, START_CREDITS, START_TOKENS, time.time(), ip))
            db.execute("INSERT INTO sessions (token,uid,created_at) VALUES (?,?,?)",
                       (token, uid, time.time()))
            db.commit(); db.close()
            self._json(200, {"ok": True, "token": token, "uid": uid, "display_name": name,
                             "credits": START_CREDITS, "is_admin": 0}); return

        # Login -> Session-Token (auch bei Sperre: Sperr-Modal erscheint im App-Inneren)
        if path == "/login":
            if not rate_ok("login:" + ip, LOGIN_RATE_LIMIT):
                self._json(429, {"ok": False, "error": "Zu viele Versuche. Bitte kurz warten."}); return
            email = body.get("email", "").strip().lower()
            pw = body.get("password", "")
            db = get_db()
            row = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not row or not verify_pw(pw, row["password_hash"]):
                db.close()
                # Brute-Force-Bremse pro Konto: zaehlt NUR echte Fehlversuche
                if not rate_ok("pwfail:" + email, PWFAIL_LIMIT, window=PWFAIL_WINDOW):
                    self._json(429, {"ok": False, "error": "Zu viele Fehlversuche fuer dieses Konto. Bitte 10 Minuten warten."}); return
                self._json(401, {"ok": False, "error": "Falsche Anmeldedaten"}); return
            user = dict(row)
            # 2FA: wenn aktiv, muss der Authenticator-Code stimmen
            if user.get("totp_on"):
                code = (body.get("code", "") or "").strip()
                if not totp_ok(user.get("totp_secret") or "", code):
                    db.close()
                    self._json(401, {"ok": False, "need_2fa": True,
                        "error": "2FA aktiv – bitte den 6-stelligen Authenticator-Code eingeben."}); return
            if not user["password_hash"].startswith("pbkdf2$"):
                db.execute("UPDATE users SET password_hash=? WHERE uid=?", (hash_pw(pw), user["uid"]))
            if user["is_banned"] and user.get("ban_until", 0) and time.time() > user["ban_until"]:
                db.execute("UPDATE users SET is_banned=0, ban_reason='', ban_until=0 WHERE uid=?",
                           (user["uid"],))
                user["is_banned"] = 0
                user["ban_reason"] = ""
                user["ban_until"] = 0
            token = new_token()
            now = time.time()
            db.execute("INSERT INTO sessions (token,uid,created_at) VALUES (?,?,?)",
                       (token, user["uid"], now))
            db.execute("UPDATE users SET last_login=?, last_seen=? WHERE uid=?", (now, now, user["uid"]))
            db.commit(); db.close()
            d = {"ok": True, "token": token, "uid": user["uid"], "email": user["email"],
                 "display_name": user["display_name"], "credits": user["credits"],
                 "is_admin": user["is_admin"]}
            if user["is_banned"]:
                d.update(self._ban_info(user))
            self._json(200, d); return

        # Logout: Session invalidieren
        if path == "/logout":
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                db = get_db()
                db.execute("DELETE FROM sessions WHERE token=?", (auth[7:].strip(),))
                db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # Eigener API-Key: Feature entfernt (Keys verwaltet ausschliesslich der Admin)
        if path == "/settings/keys":
            self._json(410, {"ok": False, "error": "Eigene API-Keys sind entfernt. Keys verwaltet der Admin."}); return

        # ── Profil & Einstellungen ─────────────────────────
        # PDF-Export: KI-Text als PDF herunterladen
        if path == "/export/pdf":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            title = (body.get("title", "") or "Sychos Export")[:120]
            content = body.get("content", "") or ""
            if not content.strip():
                self._json(400, {"ok": False, "error": "Kein Inhalt zum Exportieren."}); return
            data = make_pdf(title, content)
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'attachment; filename="sychos-export.pdf"')
            self._cors()
            self.end_headers()
            self.wfile.write(data)
            return

        # 2FA: Authenticator einrichten (Secret + otpauth-Link fuer die QR-Anzeige)
        if path == "/settings/2fa/setup":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            if user.get("totp_on"):
                self._json(400, {"ok": False, "error": "2FA ist bereits aktiv."}); return
            secret = base64.b32encode(os.urandom(20)).decode().rstrip("=")
            db = get_db()
            db.execute("UPDATE users SET totp_secret=? WHERE uid=?", (secret, user["uid"]))
            db.commit(); db.close()
            uri = ("otpauth://totp/Sychos:" + urllib.parse.quote(user["email"]) +
                   "?secret=" + secret + "&issuer=Sychos&digits=6&period=30")
            self._json(200, {"ok": True, "secret": secret, "otpauth": uri}); return

        # 2FA: mit bestaetigtem Code aktivieren
        if path == "/settings/2fa/enable":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            code = (body.get("code", "") or "").strip()
            db = get_db()
            row = db.execute("SELECT totp_secret FROM users WHERE uid=?", (user["uid"],)).fetchone()
            if not row or not totp_ok(row["totp_secret"], code):
                db.close()
                self._json(400, {"ok": False, "error": "Code falsch – bitte erneut versuchen."}); return
            db.execute("UPDATE users SET totp_on=1 WHERE uid=?", (user["uid"],))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # 2FA: deaktivieren
        if path == "/settings/2fa/disable":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            db = get_db()
            db.execute("UPDATE users SET totp_on=0, totp_secret='' WHERE uid=?", (user["uid"],))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # Anzeigename aendern
        if path == "/settings/profile":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            name = (body.get("display_name", "") or "").strip()[:40]
            if not name:
                self._json(400, {"ok": False, "error": "Name darf nicht leer sein."}); return
            db = get_db()
            db.execute("UPDATE users SET display_name=? WHERE uid=?", (name, user["uid"]))
            db.commit(); db.close()
            self._json(200, {"ok": True, "display_name": name}); return

        # E-Mail aendern (Passwort bestaetigen)
        if path == "/settings/email":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            email = (body.get("email", "") or "").strip().lower()
            pw = body.get("password", "")
            if not email or "@" not in email:
                self._json(400, {"ok": False, "error": "Ungueltige E-Mail."}); return
            db = get_db()
            row = db.execute("SELECT password_hash FROM users WHERE uid=?", (user["uid"],)).fetchone()
            if not row or not verify_pw(pw, row["password_hash"]):
                db.close()
                self._json(401, {"ok": False, "error": "Passwort falsch."}); return
            if db.execute("SELECT 1 FROM users WHERE email=? AND uid<>?", (email, user["uid"])).fetchone():
                db.close()
                self._json(409, {"ok": False, "error": "E-Mail bereits vergeben."}); return
            db.execute("UPDATE users SET email=? WHERE uid=?", (email, user["uid"]))
            db.commit(); db.close()
            self._json(200, {"ok": True, "email": email}); return

        # Passwort aendern (aktuelles Passwort noetig)
        if path == "/settings/password":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            cur_pw = body.get("current_password", "")
            new_pw = body.get("new_password", "")
            if len(new_pw) < 4:
                self._json(400, {"ok": False, "error": "Neues Passwort: mind. 4 Zeichen."}); return
            db = get_db()
            row = db.execute("SELECT password_hash FROM users WHERE uid=?", (user["uid"],)).fetchone()
            if not row or not verify_pw(cur_pw, row["password_hash"]):
                db.close()
                self._json(401, {"ok": False, "error": "Aktuelles Passwort falsch."}); return
            db.execute("UPDATE users SET password_hash=? WHERE uid=?", (hash_pw(new_pw), user["uid"]))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # Account endgueltig loeschen (Passwort noetig; Admin-Account ist geschuetzt)
        if path == "/settings/delete":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            pw = body.get("password", "")
            db = get_db()
            row = db.execute("SELECT password_hash, is_admin FROM users WHERE uid=?", (user["uid"],)).fetchone()
            if not row or not verify_pw(pw, row["password_hash"]):
                db.close()
                self._json(401, {"ok": False, "error": "Passwort falsch."}); return
            if row["is_admin"]:
                db.close()
                self._json(403, {"ok": False, "error": "Der Admin-Account kann nicht geloescht werden."}); return
            for r in db.execute("SELECT id FROM chats WHERE uid=?", (user["uid"],)).fetchall():
                db.execute("DELETE FROM messages WHERE chat_id=?", (r["id"],))
            db.execute("DELETE FROM chats WHERE uid=?", (user["uid"],))
            db.execute("DELETE FROM sessions WHERE uid=?", (user["uid"],))
            db.execute("DELETE FROM user_keys WHERE uid=?", (user["uid"],))
            db.execute("DELETE FROM users WHERE uid=?", (user["uid"],))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # EIGENER Checkout + echte Abbuchung: PaymentIntent fuer die Kartenabfrage IM eigenen UI
        if path == "/pay/intent":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            pid = body.get("plan", "")
            if pid not in PLANS or pid == "free":
                self._json(400, {"ok": False, "error": "Unbekannter Plan."}); return
            if not (STRIPE_SECRET_KEY and STRIPE_PUBLISHABLE_KEY):
                self._json(503, {"ok": False, "error": "Zahlung nicht konfiguriert (Stripe-Keys fehlen)."}); return
            code = (body.get("code", "") or "").strip().lower()
            price = PLANS[pid]["price"]
            if code:
                if code not in PROMO_CODES:
                    self._json(400, {"ok": False, "error": "Ungueltiger Rabattcode."}); return
                price = round(price * (1 - PROMO_CODES[code]), 2)
            amount = max(50, int(round(price * 100)))   # Stripe-Mindestbetrag 0,50 $
            data = urllib.parse.urlencode({
                "amount": str(amount),
                "currency": "usd",
                "automatic_payment_methods[enabled]": "true",
                "description": "Sychos Plan " + PLANS[pid]["name"] + " – 30 Tage",
                "metadata[uid]": user["uid"],
                "metadata[plan]": pid,
                "metadata[code]": code,
                "receipt_email": user["email"],
            }).encode()
            req = urllib.request.Request("https://api.stripe.com/v1/payment_intents",
                data=data, method="POST",
                headers={"Authorization": "Bearer " + STRIPE_SECRET_KEY,
                         "Content-Type": "application/x-www-form-urlencoded"})
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    pi = json.loads(resp.read().decode())
            except Exception:
                self._json(502, {"ok": False, "error": "Zahlungsdienst nicht erreichbar."}); return
            self._json(200, {"ok": True, "client_secret": pi.get("client_secret", ""),
                             "publishable": STRIPE_PUBLISHABLE_KEY, "amount": amount / 100.0}); return

        # Abbuchung bestaetigen -> Plan aktivieren (prueft das ECHTE PaymentIntent bei Stripe)
        if path == "/pay/confirm":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            pi_id = (body.get("intent_id", "") or "").strip()
            if not pi_id or not STRIPE_SECRET_KEY:
                self._json(400, {"ok": False, "error": "Keine Zahlung gefunden."}); return
            req = urllib.request.Request(
                "https://api.stripe.com/v1/payment_intents/" + urllib.parse.quote(pi_id),
                headers={"Authorization": "Bearer " + STRIPE_SECRET_KEY})
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    pi = json.loads(resp.read().decode())
            except Exception:
                self._json(502, {"ok": False, "error": "Zahlungsdienst nicht erreichbar."}); return
            if pi.get("status") != "succeeded":
                self._json(402, {"ok": False, "error": "Zahlung wurde noch nicht abgebucht."}); return
            meta = pi.get("metadata") or {}
            if meta.get("uid") != user["uid"]:
                self._json(403, {"ok": False, "error": "Diese Zahlung gehoert zu einem anderen Konto."}); return
            pid = meta.get("plan", "")
            if pid not in PLANS:
                self._json(400, {"ok": False, "error": "Unbekannter Plan."}); return
            price_paid = (pi.get("amount_received") or 0) / 100.0
            until = time.time() + PLAN_DAYS * 24 * 3600 if pid != "free" else 0
            db = get_db()
            db.execute("UPDATE users SET plan=?, plan_until=?, is_paid=?, paid_until=? WHERE uid=?",
                       (pid, until, 1 if pid != "free" else 0, until, user["uid"]))
            db.execute("INSERT INTO orders (uid,plan,code,price,created_at) VALUES (?,?,?,?,?)",
                       (user["uid"], pid, meta.get("code", ""), price_paid, time.time()))
            db.commit(); db.close()
            self._json(200, {"ok": True, "plan": pid, "plan_name": PLANS[pid]["name"],
                             "price_paid": price_paid, "plan_until": until}); return

        # ECHTES Zahlen: Stripe Checkout Session anlegen -> User zahlt auf Stripes sicherer Seite
        if path == "/plan/checkout":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            pid = body.get("plan", "")
            if pid not in PLANS or pid == "free":
                self._json(400, {"ok": False, "error": "Unbekannter Plan."}); return
            if not STRIPE_SECRET_KEY:
                self._json(503, {"ok": False, "error": "Zahlung nicht konfiguriert (STRIPE_SECRET_KEY fehlt)."}); return
            code = (body.get("code", "") or "").strip().lower()
            price = PLANS[pid]["price"]
            if code:
                if code not in PROMO_CODES:
                    self._json(400, {"ok": False, "error": "Ungueltiger Rabattcode."}); return
                price = round(price * (1 - PROMO_CODES[code]), 2)
            # Stripe verlangt mindestens 0,50 $ – wird transparent an den Kunden ausgewiesen
            amount = max(50, int(round(price * 100)))
            host = self.headers.get("Host", "") or ("localhost:%d" % PORT)
            base = "http://" + host
            data = urllib.parse.urlencode({
                "mode": "payment",
                "client_reference_id": user["uid"],
                "customer_email": user["email"],
                "line_items[0][price_data][currency]": "usd",
                "line_items[0][price_data][unit_amount]": str(amount),
                "line_items[0][price_data][product_data][name]":
                    "Sychos Plan " + PLANS[pid]["name"] + " – 30 Tage",
                "line_items[0][quantity]": "1",
                "success_url": base + "/?paid={CHECKOUT_SESSION_ID}",
                "cancel_url": base + "/?pay=cancel",
                "metadata[uid]": user["uid"],
                "metadata[plan]": pid,
                "metadata[code]": code,
            }).encode()
            req = urllib.request.Request("https://api.stripe.com/v1/checkout/sessions",
                data=data, method="POST",
                headers={"Authorization": "Bearer " + STRIPE_SECRET_KEY,
                         "Content-Type": "application/x-www-form-urlencoded"})
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    sess = json.loads(resp.read().decode())
            except Exception:
                self._json(502, {"ok": False, "error": "Zahlungsdienst nicht erreichbar."}); return
            self._json(200, {"ok": True, "url": sess.get("url", ""),
                             "session_id": sess.get("id", ""), "amount": amount / 100.0}); return

        # ECHTES Zahlen bestaetigen: Stripe pruefen, dann Plan aktivieren
        if path == "/plan/confirm":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            sid = (body.get("session_id", "") or "").strip()
            if not sid or not STRIPE_SECRET_KEY:
                self._json(400, {"ok": False, "error": "Keine Zahlungs-Sitzung."}); return
            req = urllib.request.Request(
                "https://api.stripe.com/v1/checkout/sessions/" + urllib.parse.quote(sid),
                headers={"Authorization": "Bearer " + STRIPE_SECRET_KEY})
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    sess = json.loads(resp.read().decode())
            except Exception:
                self._json(502, {"ok": False, "error": "Zahlungsdienst nicht erreichbar."}); return
            if sess.get("payment_status") != "paid":
                self._json(402, {"ok": False, "error": "Zahlung wurde noch nicht abgebucht."}); return
            meta = sess.get("metadata") or {}
            if meta.get("uid") != user["uid"]:
                self._json(403, {"ok": False, "error": "Diese Zahlung gehoert zu einem anderen Konto."}); return
            pid = meta.get("plan", "")
            if pid not in PLANS:
                self._json(400, {"ok": False, "error": "Unbekannter Plan."}); return
            price_paid = (sess.get("amount_total") or 0) / 100.0
            until = time.time() + PLAN_DAYS * 24 * 3600 if pid != "free" else 0
            db = get_db()
            db.execute("UPDATE users SET plan=?, plan_until=?, is_paid=?, paid_until=? WHERE uid=?",
                       (pid, until, 1 if pid != "free" else 0, until, user["uid"]))
            db.execute("INSERT INTO orders (uid,plan,code,price,created_at) VALUES (?,?,?,?,?)",
                       (user["uid"], pid, meta.get("code", ""), price_paid, time.time()))
            db.commit(); db.close()
            self._json(200, {"ok": True, "plan": pid, "plan_name": PLANS[pid]["name"],
                             "price_paid": price_paid, "plan_until": until}); return

        # ── Merchant-of-Record Webhooks: Paddle / Lemon Squeezy buchen ab UND
        #    fuehren alle Steuern ab – hier wird der Plan nach Zahlung freigeschaltet.
        if path in ("/webhook/paddle", "/webhook/lemonsqueezy"):
            raw = getattr(self, "_raw_body", b"") or b""
            ok_sig = False
            if path == "/webhook/paddle" and PADDLE_WEBHOOK_SECRET:
                sig = self.headers.get("Paddle-Signature", "")
                parts = dict(p.split("=", 1) for p in sig.split(";") if "=" in p)
                ts = parts.get("ts", "")
                h1 = parts.get("h1") or parts.get("hmac", "")
                if ts and h1:
                    msg = (ts + ":" + raw.decode("utf-8", "replace")).encode()
                    # Secret mit/ohne abschliessenden Schrägstrich akzeptieren
                    for secret in {PADDLE_WEBHOOK_SECRET, PADDLE_WEBHOOK_SECRET.strip().rstrip("/"),
                                   PADDLE_WEBHOOK_SECRET.strip() + "/"}:
                        if secret and hmac.compare_digest(
                                hmac.new(secret.encode(), msg, hashlib.sha1).hexdigest(), h1):
                            ok_sig = True
                            break
            elif path == "/webhook/lemonsqueezy" and LEMONSQUEEZY_WEBHOOK_SECRET:
                sig = (self.headers.get("X-Signature", "") or "").replace("sha256=", "")
                calc = hmac.new(LEMONSQUEEZY_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
                ok_sig = hmac.compare_digest(calc, sig)
            if not ok_sig:
                self._json(401, {"ok": False, "error": "Ungueltige Signatur."}); return
            try:
                payload = json.loads(raw.decode("utf-8", "replace") or "{}")
            except Exception:
                payload = {}
            custom, amt = {}, None
            if path == "/webhook/paddle":
                data = payload.get("data") or {}
                custom = data.get("custom_data") or payload.get("custom_data") or {}
                amt = (data.get("details", {}).get("totals", {}) or {}).get("total") \
                    or payload.get("amount_gross")
            else:
                attrs = (payload.get("data") or {}).get("attributes") or {}
                custom = (attrs.get("checkout_data", {}) or {}).get("custom") \
                    or (payload.get("meta", {}) or {}).get("custom_data") or {}
                amt = attrs.get("total")
            uid, pid = str(custom.get("uid", "")), custom.get("plan", "")
            code = str(custom.get("code", "") or "")
            if uid and pid in PLANS:
                try:
                    price_paid = round(float(amt or 0) / 100.0, 2)
                except Exception:
                    price_paid = PLANS[pid]["price"]
                until = time.time() + PLAN_DAYS * 24 * 3600 if pid != "free" else 0
                db = get_db()
                if db.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
                    db.execute("UPDATE users SET plan=?, plan_until=?, is_paid=?, paid_until=? WHERE uid=?",
                               (pid, until, 1 if pid != "free" else 0, until, uid))
                    db.execute("INSERT INTO orders (uid,plan,code,price,created_at) VALUES (?,?,?,?,?)",
                               (uid, pid, code, price_paid, time.time()))
                    db.commit()
                db.close()
            self._json(200, {"ok": True}); return

        # ── Persoenlicher API-Key (wie bei Free-Anbietern) mit Plan-Rate-Limit ──
        if path == "/settings/apikey":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            action = (body.get("action") or "list").lower()
            db = get_db()
            if action == "revoke":
                db.execute("UPDATE api_keys SET revoked=1 WHERE uid=?", (user["uid"],))
                db.commit(); db.close()
                self._json(200, {"ok": True, "key": ""}); return
            row = db.execute("SELECT key FROM api_keys WHERE uid=? AND revoked=0 ORDER BY id DESC",
                             (user["uid"],)).fetchone()
            if action == "create" and not row:
                key = "sk-sychos-" + uuid.uuid4().hex + uuid.uuid4().hex[:12]
                db.execute("INSERT INTO api_keys (uid,key,created_at) VALUES (?,?,?)",
                           (user["uid"], key, time.time()))
                db.commit()
                row = db.execute("SELECT key FROM api_keys WHERE uid=? AND revoked=0 ORDER BY id DESC",
                                 (user["uid"],)).fetchone()
            db.close()
            self._json(200, {"ok": True, "key": (row["key"] if row else "")}); return

        # ── Oeffentliche KI-API: POST /api/chat mit persoenlichem Key ──
        # { "prompt": "...", "model": "gemini-3.6-flash", "strength": "medium" }
        if path == "/api/chat":
            auth = self.headers.get("Authorization", "")
            key = auth[7:].strip() if auth.startswith("Bearer ") else ""
            if not key.startswith("sk-sychos-"):
                self._json(401, {"ok": False, "error": "Persoenlichen API-Key senden: Authorization: Bearer sk-sychos-..."}); return
            db = get_db()
            krow = db.execute("SELECT uid FROM api_keys WHERE key=? AND revoked=0", (key,)).fetchone()
            urow = db.execute("SELECT * FROM users WHERE uid=?", (krow["uid"],)).fetchone() if krow else None
            akey = resolve_key(db, krow["uid"], MODELS.get(body.get("model", ""), {}).get("provider", "gemini")) if krow else ""
            db.close()
            if not urow:
                self._json(401, {"ok": False, "error": "API-Key ungueltig oder widerrufen."}); return
            user = dict(urow)
            plan = effective_plan(user)
            lim = API_RATE_PER_MIN.get(plan, 5)
            if not rate_ok("apikey:" + key, lim):
                self._json(429, {"ok": False, "error": "API-Rate-Limit erreicht: %d Anfragen/Minute (Plan %s)."
                                 % (lim, PLANS.get(plan, {}).get("name", plan))}); return
            model = body.get("model", "gemini-3.6-flash")
            if model not in MODELS:
                self._json(400, {"ok": False, "error": "Unbekanntes Modell."}); return
            need = MODELS[model].get("plan", "free")
            if not user.get("is_admin") and not plan_ok(plan, need):
                self._json(402, {"ok": False, "error": "Modell benoetigt den %s-Plan (oder hoeher)."
                                 % PLANS.get(need, {}).get("name", need)}); return
            prompt = (body.get("prompt") or body.get("message") or "").strip()
            if not prompt:
                self._json(400, {"ok": False, "error": "Prompt fehlt (Feld 'prompt')."}); return
            if len(prompt) > MAX_MSG_LEN:
                self._json(400, {"ok": False, "error": "Prompt zu lang (max. %d Zeichen)." % MAX_MSG_LEN}); return
            msgs = [{"role": "user", "content": prompt}]
            r = call_provider(msgs, akey, body.get("strength", "medium"), model)
            if not r.get("ok"):
                self._json(502, r); return
            used = max(1, (len(prompt) + len(r.get("text", ""))) // 4)
            add_usage(user["uid"], used)
            self._json(200, {"ok": True, "model": model, "plan": plan, "text": r.get("text", ""),
                             "tokens": r.get("tokens", used)}); return

        # Plan kaufen (Test-Checkout ohne echte Abbuchung) -> 30 Tage aktiv
        # Rabattcode: 'Release' = -20 % (in PROMO_CODES)
        if path == "/plan/buy":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            pid = body.get("plan", "")
            if pid not in PLANS:
                self._json(400, {"ok": False, "error": "Unbekannter Plan."}); return
            code = (body.get("code", "") or "").strip().lower()
            price = PLANS[pid]["price"]
            discount = 0.0
            if code:
                if code not in PROMO_CODES:
                    self._json(400, {"ok": False, "error": "Ungueltiger Rabattcode."}); return
                discount = PROMO_CODES[code]
                price = round(price * (1 - discount), 2)
            until = time.time() + PLAN_DAYS * 24 * 3600 if pid != "free" else 0
            db = get_db()
            db.execute("UPDATE users SET plan=?, plan_until=?, is_paid=?, paid_until=? WHERE uid=?",
                       (pid, until, 1 if pid != "free" else 0, until, user["uid"]))
            db.execute("INSERT INTO orders (uid,plan,code,price,created_at) VALUES (?,?,?,?,?)",
                       (user["uid"], pid, code, price, time.time()))
            db.commit(); db.close()
            self._json(200, {"ok": True, "plan": pid, "plan_name": PLANS[pid]["name"],
                             "plan_until": until, "price_paid": price,
                             "discount": discount, "code": code}); return

        # ── Admin-Warnsystem ──────────────────────────────
        # Admin sendet eine Warn-Nachricht an einen User (Popup im Hub)
        if path == "/admin/warn":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            uid = body.get("uid", "")
            msg = (body.get("message", "") or "").strip()[:500]
            if not msg:
                self._json(400, {"ok": False, "error": "Warnung ohne Text."}); return
            db = get_db()
            if not db.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
                db.close()
                self._json(404, {"ok": False, "error": "User nicht gefunden"}); return
            db.execute("INSERT INTO warnings (uid,message,created_at) VALUES (?,?,?)",
                       (uid, msg, time.time()))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # User holt seine offenen Warnungen
        if path == "/warnings":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            db = get_db()
            rows = db.execute("SELECT id,message,created_at FROM warnings WHERE uid=? AND read=0 ORDER BY id",
                              (user["uid"],)).fetchall()
            db.close()
            self._json(200, {"ok": True, "warnings": [dict(r) for r in rows]}); return

        # Warnungen als gelesen markieren (ohne id = alle)
        if path == "/warnings/read":
            user, err = self._require_user(allow_banned=True)
            if err:
                self._json(err[0], err[1]); return
            wid = body.get("id", 0)
            db = get_db()
            if wid:
                db.execute("UPDATE warnings SET read=1 WHERE id=? AND uid=?", (wid, user["uid"]))
            else:
                db.execute("UPDATE warnings SET read=1 WHERE uid=?", (user["uid"],))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # Neuer Chat
        if path == "/chat/new":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            cid = str(uuid.uuid4())
            title = (body.get("title", "Neuer Chat") or "Neuer Chat")[:MAX_TITLE_LEN]
            model = body.get("model", "")
            if model not in MODELS:
                model = "gemini-3.6-flash"
            db = get_db()
            db.execute("INSERT INTO chats (id,uid,title,model,created_at) VALUES (?,?,?,?,?)",
                       (cid, user["uid"], title, model, time.time()))
            db.commit(); db.close()
            self._json(200, {"ok": True, "chat_id": cid, "title": title, "model": model}); return

        # Chat umbenennen
        if path == "/chat/rename":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            cid = body.get("chat_id", "")
            title = (body.get("title", "") or "").strip()[:MAX_TITLE_LEN] or "Neuer Chat"
            db = get_db()
            cur = db.execute("UPDATE chats SET title=? WHERE id=? AND uid=?",
                             (title, cid, user["uid"]))
            db.commit(); db.close()
            if cur.rowcount == 0:
                self._json(404, {"ok": False, "error": "Chat nicht gefunden"}); return
            self._json(200, {"ok": True, "chat_id": cid, "title": title}); return

        # Chat loeschen
        if path == "/chat/delete":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            cid = body.get("chat_id", "")
            db = get_db()
            db.execute("DELETE FROM messages WHERE chat_id=? AND chat_id IN (SELECT id FROM chats WHERE uid=?)",
                       (cid, user["uid"]))
            db.execute("DELETE FROM chats WHERE id=? AND uid=?", (cid, user["uid"]))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

        # AI-Chat senden: Credits atomar reservieren (kein Doppelabzug bei Parallel-Requests)
        if path == "/chat/send":
            user, err = self._require_user()
            if err:
                self._json(err[0], err[1]); return
            if not rate_ok("send:" + user["uid"], SEND_RATE_LIMIT):
                self._json(429, {"ok": False, "error": "Zu viele Nachrichten. Bitte kurz warten."}); return
            cid = body.get("chat_id", "")
            msg = (body.get("message", "") or "").strip()
            model = body.get("model", "")
            strength = body.get("strength", "medium")
            if model not in MODELS:
                self._json(400, {"ok": False, "error": "Unbekanntes Modell"}); return
            plan = effective_plan(user)
            need = MODELS[model].get("plan", "free")
            if not user.get("is_admin") and not plan_ok(plan, need):
                self._json(402, {"ok": False, "error_type": "premium_locked",
                    "error": "Das Modell '%s' benoetigt den %s-Plan (oder hoeher). Bitte unter Einstellungen -> Plan freischalten."
                             % (MODELS[model]["name"], PLANS.get(need, {}).get("name", need))}); return

            # Bilder (Vision): max. 3, nur an Modelle mit vision-Flag
            images = []
            for im in (body.get("images") or [])[:3]:
                try:
                    data = (im.get("data") or "").strip()
                    mime = (im.get("mime") or "image/png").strip().lower()
                except AttributeError:
                    continue
                if not data or len(data) > 4200000 or mime not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                    self._json(400, {"ok": False, "error": "Bild ungueltig (PNG/JPEG/WEBP/GIF, max. 3 MB)."}); return
                images.append({"type": "image", "mime": mime, "data": data})
            if images and not MODELS[model].get("vision"):
                self._json(400, {"ok": False, "error_type": "no_vision",
                    "error": "Dieses Modell unterstuetzt keine Bilder. Bitte ein Modell mit dem Bild-Symbol \U0001F5BC waehlen (z. B. Gemini 3.6 Flash)."}); return
            if strength not in STRENGTHS:
                strength = "medium"
            if not msg:
                self._json(400, {"ok": False, "error": "Leere Nachricht"}); return
            if len(msg) > MAX_MSG_LEN:
                self._json(400, {"ok": False, "error": "Nachricht zu lang (max. %d Zeichen)" % MAX_MSG_LEN}); return

            db = get_db()
            own = db.execute("SELECT id FROM chats WHERE id=? AND uid=?", (cid, user["uid"])).fetchone()
            if not own:
                db.close()
                self._json(404, {"ok": False, "error": "Chat nicht gefunden"}); return
            rows = db.execute("SELECT role,content,images FROM messages WHERE chat_id=? ORDER BY id",
                              (cid,)).fetchall()
            history = []
            for r in rows:
                content = r["content"]
                try:
                    rimgs = json.loads(r["images"] or "[]")
                except Exception:
                    rimgs = []
                if rimgs:
                    content = [{"type": "text", "text": r["content"]}] + rimgs
                history.append({"role": r["role"], "content": content})
            history.append({"role": "user", "content": ([{"type": "text", "text": msg}] + images) if images else msg})
            # Identitaet: bei Modellwechsel (z.B. GLM -> DeepSeek) antwortet die KI
            # ab jetzt IMMER mit dem AKTUELL gewaehlten Modell – nie mehr mit dem alten.
            ident = ("[System-Hinweis: Du bist 'Sychos'. Dein aktuelles Modell ist "
                     + MODELS[model]["name"] + ". Wenn gefragt, antworte genau so. Behaupte NIEMALS, "
                     "ein anderes Modell oder eine andere KI zu sein (z.B. GLM, DeepSeek, Gemini, ChatGPT), "
                     "auch wenn im Chatverlauf anderes steht.]")
            if isinstance(history[-1]["content"], str):
                history[-1]["content"] += "\n\n" + ident
            else:
                history[-1]["content"][0]["text"] += "\n\n" + ident

            # Token-Limits (5h / Woche / Monat) wie Cline: bei Erreichen bis zum Reset warten
            est = est_tokens(history)
            lim = limit_block(user["uid"], plan, est)
            if lim:
                win, wstate, _ = lim
                db.close()
                self._json(429, {"ok": False, "error_type": "limit_reached",
                    "error": "%s-Limit erreicht (Plan %s). Weiter in %s – oder Plan upgraden."
                             % (TOKEN_WINDOWS[win]["label"], PLANS[plan]["name"],
                                fmt_wait(wstate["resets_at"] - time.time())),
                    "limit_win": win, "resets_at": wstate["resets_at"]}); return

            db.execute("INSERT INTO messages (chat_id,role,content,model,images,created_at) VALUES (?,?,?,?,?,?)",
                       (cid, "user", msg, model, json.dumps(images), time.time()))
            web_used = False
            if body.get("web"):
                hits = web_search(msg)
                if hits:
                    ctx = "\n\n[Aktuelle Web-Recherche als Kontext]\n" + "\n".join(hits)
                    if isinstance(history[-1]["content"], str):
                        history[-1]["content"] += ctx
                    else:
                        history[-1]["content"][0]["text"] += ctx
                web_used = True
            api_key = resolve_key(db, user["uid"], MODELS[model]["provider"])
            db.commit(); db.close()

            # SSE-Stream: Tokens live an das Frontend senden
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self._cors()
            self.end_headers()

            def push(evt, data):
                self.wfile.write(("event: %s\ndata: %s\n\n" % (evt, json.dumps(data, ensure_ascii=False))).encode("utf-8"))
                self.wfile.flush()

            full, tokens, err = [], 0, None
            for ev in stream_provider(history, api_key, strength, model):
                if ev["type"] == "delta":
                    full.append(ev["text"])
                    push("delta", {"t": ev["text"]})
                elif ev["type"] == "think":
                    push("think", {"t": ev["text"]})
                elif ev["type"] == "end":
                    tokens = ev.get("tokens", 0)
                elif ev["type"] == "error":
                    err = ev
            text = "".join(full)
            if err or not text.strip():
                e2 = err or {"error": "Leere Antwort – bitte erneut versuchen.", "error_type": "api"}
                push("error", {"error": e2["error"], "error_type": e2.get("error_type", "api")})
                return
            # Token-Abrechnung (Input + Output) auf alle drei Limit-Fenster
            in_tok = int(sum((len(m.get("content")) if isinstance(m.get("content"), str)
                              else sum(len(p.get("text") or "") + (1800 if p.get("type") == "image" else 0)
                                       for p in (m.get("content") or [])))
                             for m in history) / 4)
            out_tok = tokens if tokens else max(1, len(text) // 4)
            used = max(1, in_tok + out_tok)
            add_usage(user["uid"], used)
            db = get_db()
            db.execute("INSERT INTO messages (chat_id,role,content,model,tokens,cost,created_at) VALUES (?,?,?,?,?,?,?)",
                       (cid, "assistant", text, model, used, 0, time.time()))
            db.commit(); db.close()
            push("done", {"text": text, "web": web_used, "tokens_used": used,
                          "usage": usage_state(user["uid"], plan)})
            return

        # ── Admin ─────────────────────────────────────────
        if path == "/admin/tokens":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            uid = body.get("uid", "")
            try:
                amount = float(body.get("tokens", 0))
            except (TypeError, ValueError):
                self._json(400, {"ok": False, "error": "Ungueltige Menge"}); return
            if amount == 0 or abs(amount) > 10 ** 9:
                self._json(400, {"ok": False, "error": "Menge ungueltig"}); return
            db = get_db()
            cur = db.execute("UPDATE users SET bonus_tokens = MAX(0, COALESCE(bonus_tokens,0) + ?) WHERE uid=?",
                             (amount, uid))
            row = db.execute("SELECT bonus_tokens FROM users WHERE uid=?", (uid,)).fetchone()
            db.commit(); db.close()
            if cur.rowcount == 0:
                self._json(404, {"ok": False, "error": "User nicht gefunden"}); return
            self._json(200, {"ok": True, "uid": uid, "bonus_tokens": (row["bonus_tokens"] if row else 0)}); return

        # Admin: Account zuruecksetzen -> Free-Plan + Standard-Credits/-Tokens (Usage wird geleert)
        if path == "/admin/reset":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            uid = body.get("uid", "")
            db = get_db()
            cur = db.execute("UPDATE users SET plan='free', plan_until=0, is_paid=0, paid_until=0, "
                             "credits=?, bonus_tokens=? WHERE uid=?",
                             (START_CREDITS, START_TOKENS, uid))
            db.execute("DELETE FROM usage WHERE uid=?", (uid,))
            db.commit(); db.close()
            if cur.rowcount == 0:
                self._json(404, {"ok": False, "error": "User nicht gefunden"}); return
            self._json(200, {"ok": True, "plan": "free", "credits": START_CREDITS,
                             "bonus_tokens": START_TOKENS}); return

        # Admin-Rechte vergeben/entziehen – AUSSCHLIESSLICH der Haupt-Admin (admin@sychos.net).
        # Delegierte Admins duerfen das NICHT; der Haupt-Admin ist selbst geschuetzt.
        if path == "/admin/setadmin":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            boss = self._get_user()
            if not boss or boss.get("email") != SUPER_ADMIN_EMAIL:
                self._json(403, {"ok": False, "error": "Nur der Haupt-Admin darf Admin-Rechte vergeben oder entziehen."}); return
            uid = body.get("uid", "")
            make = bool(body.get("admin", True))
            db = get_db()
            row = db.execute("SELECT is_admin, email FROM users WHERE uid=?", (uid,)).fetchone()
            if not row:
                db.close()
                self._json(404, {"ok": False, "error": "User nicht gefunden"}); return
            if row["email"] == SUPER_ADMIN_EMAIL:
                db.close()
                self._json(400, {"ok": False, "error": "Der Haupt-Admin ist geschuetzt."}); return
            if not make and row["is_admin"]:
                n = db.execute("SELECT COUNT(*) AS n FROM users WHERE is_admin=1").fetchone()["n"]
                if n <= 1:
                    db.close()
                    self._json(400, {"ok": False, "error": "Der letzte Admin kann nicht entzogen werden."}); return
            db.execute("UPDATE users SET is_admin=? WHERE uid=?", (1 if make else 0, uid))
            if not make:
                db.execute("DELETE FROM sessions WHERE uid=?", (uid,))
            db.commit(); db.close()
            self._json(200, {"ok": True, "is_admin": bool(make)}); return

        # User sperren/entsperren: Grund + Dauer (Minuten, 0 = dauerhaft)
        if path == "/admin/ban":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            uid = body.get("uid", "")
            ban = 1 if body.get("ban", True) else 0
            reason = (body.get("reason", "") or "").strip()[:200]
            try:
                duration = max(0, int(body.get("duration_minutes", 0) or 0))
            except (TypeError, ValueError):
                duration = 0
            until = (time.time() + duration * 60) if duration else 0
            db = get_db()
            cur = db.execute(
                "UPDATE users SET is_banned=?, ban_reason=?, ban_until=? WHERE uid=?",
                (ban, reason if ban else "", until if ban else 0, uid))
            db.commit(); db.close()
            if cur.rowcount == 0:
                self._json(404, {"ok": False, "error": "User nicht gefunden"}); return
            self._json(200, {"ok": True, "banned": bool(ban), "ban_until": until if ban else 0}); return

        # Admin vergibt "Sychos Paid" -> entsperrt Premium-Modelle
        if path == "/admin/paid":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            uid = body.get("uid", "")
            # paid: true/1 -> geben, false/0/"nein" -> WEGNEHMEN
            raw = body.get("paid", True)
            raw = body.get("paid", True)
            # Plan-Auswahl: 'plan' = free/basic/pro/max/ultra/business (ohne 'plan' alt: paid -> pro)
            pid = (body.get("plan") or "").strip().lower()
            if pid not in PLANS:
                pid = "pro" if not (raw is False or raw == 0 or str(raw).strip().lower() in ("0", "false", "nein", "weg", "off")) else "free"
            # Dauer in Minuten: 0 = dauerhaft, sonst zeitlich begrenzt (laeuft automatisch ab)
            try:
                dur = max(0, int(body.get("duration_minutes", 0) or 0))
            except (TypeError, ValueError):
                dur = 0
            until = (time.time() + dur * 60) if (pid != "free" and dur) else 0
            paid = 0 if pid == "free" else 1
            db = get_db()
            cur = db.execute("UPDATE users SET is_paid=?, paid_until=?, plan=?, plan_until=? WHERE uid=?",
                             (paid, until, pid, until, uid))
            db.commit(); db.close()
            if cur.rowcount == 0:
                self._json(404, {"ok": False, "error": "User nicht gefunden"}); return
            self._json(200, {"ok": True, "paid": bool(paid), "paid_until": until, "plan": pid,
                             "plan_name": PLANS[pid]["name"], "plan_until": until}); return

        # Admin: globale Provider-Keys setzen (leerer Key = entfernen)
        if path == "/admin/settings":
            if not self._check_admin():
                self._json(403, {"ok": False, "error": "Kein Admin"}); return
            db = get_db()
            for prov in ("gemini", "groq", "cline"):
                if prov + "_api_key" in body:
                    val = (body[prov + "_api_key"] or "").strip()[:200]
                    db.execute("INSERT OR REPLACE INTO settings (key,value) VALUES (?,?)",
                               (prov + "_api_key", val))
            db.commit(); db.close()
            self._json(200, {"ok": True}); return

def write_api_keys_to_db():
    """Traegt die Provider-API-Keys DIREKT in die Datenbank (settings) ein.

    Nutzung:
      python oracle_server.py --set-keys
          -> eingebaute bzw. per Env uebergebene Keys in die DB schreiben
      python oracle_server.py --set-keys GEMINI=xxx GROQ=yyy CLINE=zzz
          -> eigene Keys eintragen (leerer Wert = entfernen)
    Danach wird der Server automatisch gestartet (--no-start = nur in die DB schreiben).
    """
    custom = {}
    for a in sys.argv[1:]:
        if "=" in a and not a.startswith("-"):
            k, v = a.split("=", 1)
            custom[k.strip().upper()] = v
    keys = {
        "gemini": custom.get("GEMINI", GEMINI_API_KEY),
        "groq": custom.get("GROQ", GROQ_API_KEY),
        "cline": custom.get("CLINE", CLINE_API_KEY),
    }
    init_db()
    db = get_db()
    print("\n  API-Keys direkt in die DB schreiben (" + DB_PATH + "):")
    for prov, val in keys.items():
        val = (val or "").strip()
        db.execute("INSERT OR REPLACE INTO settings (key,value) VALUES (?,?)",
                   (prov + "_api_key", val))
        print("    [OK] %-6s -> %s" % (prov.capitalize(), mask_key(val) if val else "(leer = entfernt)"))
    db.commit(); db.close()
    print("  Fertig. Keys sind sofort aktiv (Admin-Panel zeigt 'hinterlegt').")


# ═══════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════
def main():
    init_db()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print("\n  ========================================")
    print("     S Y C H O S   O R A C L E  v5.0     ")
    print("  ========================================")
    print(f"  Hub   : http://localhost:{PORT}")
    print(f"  Admin : http://localhost:{PORT}/admin/")
    print(f"  DB    : {DB_PATH}")
    print("  ----------------------------------------")
    print("  ========================================\n")
    print("  -> Ctrl+C zum Beenden\n")
    # Always-On: selbstheilend + Port-Konflikte loesen (alter Sychos-Server)
    attempts = 0
    while True:
        try:
            server = HTTPServerCls((HOST, PORT), Handler)
        except OSError as e:
            err = getattr(e, "errno", 0)
            if err in (98, 48, 10048) and attempts < 2:
                attempts += 1
                # 1) zuerst alten Sychos-Server raeumen (wichtigster Schritt!)
                if free_port():
                    print("  Alter Sychos-Server beendet -> Port %d ist wieder frei..." % PORT)
                    continue
                # 2) erst danach pruefen, ob schon eine laufende Instanz existiert
                if _service_active():
                    print("\n  Laeuft bereits als Always-On Service (sychos-hub).")
                    print("  -> http://localhost:%d  (systemctl status sychos-hub)" % PORT)
                    return
                print("\n  Port %d ist belegt! Anderen Port waehlen:" % PORT)
                print("    Windows: set ORACLE_PORT=7778 && python oracle_server.py")
                print("    Linux:   ORACLE_PORT=7778 python3 oracle_server.py")
                sys.exit(1)
            raise
        attempts = 0
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n  Server gestoppt.")
            server.server_close()
            break
        except Exception as e:
            print("  Fehler -> Neustart in 5s:", e)
            time.sleep(5)

def install_autostart():
    """Always-On: Windows = Autostart-Link, Linux = systemd (mit sudo)."""
    script = os.path.abspath(__file__)
    if os.name == "nt":
        import subprocess
        py = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.isfile(py):
            py = sys.executable
        startup = os.path.join(os.environ.get("APPDATA", ""),
            "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
        lnk = os.path.join(startup, "SychosHub.lnk")
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%s');"
              "$s.TargetPath='%s';$s.Arguments='\"%s\"';$s.WindowStyle=7;$s.Save()"
              % (lnk.replace("'", "''"), py, script))
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
        print("  [OK] Autostart installiert (startet bei jedem Windows-Login):")
        print("       " + lnk)
    else:
        if os.geteuid() != 0:
            print("  Linux: Bitte mit sudo starten fuer systemd-Autostart:")
            print("         sudo python3 oracle_server.py --install")
            return
        unit = ("[Unit]\nDescription=Sychos Hub (Always-On)\nAfter=network.target\n\n"
                "[Service]\nType=simple\nExecStart=%s %s\nRestart=always\nRestartSec=5\n"
                "Environment=ORACLE_HOST=0.0.0.0\nEnvironment=ORACLE_PORT=%d\n\n"
                "[Install]\nWantedBy=multi-user.target\n"
                % (sys.executable, script, PORT))
        with open("/etc/systemd/system/sychos-hub.service", "w") as f:
            f.write(unit)
        os.system("systemctl daemon-reload")
        os.system("systemctl enable sychos-hub >/dev/null 2>&1")
        os.system("systemctl restart sychos-hub")
        print("  [OK] systemd-Service installiert (Always-On): sychos-hub")
        print("       -> laeuft bereits im Hintergrund, kein extra Start noetig")
        return True
    return False

def _service_active():
    """True, wenn der eigene systemd-Service sychos-hub bereits laeuft."""
    if os.name == "nt":
        return False
    return os.system("systemctl is-active --quiet sychos-hub >/dev/null 2>&1") == 0

def free_port():
    """Beendet alte Sychos-Prozesse (v2 / Sychos Net) auf dem Port — nie sich selbst."""
    me = os.getpid()
    me_path = os.path.abspath(__file__)
    pat = ("sychos-oracle", "SychosOracle")
    killed = []
    try:
        if os.name == "nt":
            import subprocess
            res = subprocess.run(["powershell", "-NoProfile", "-Command",
                "(Get-NetTCPConnection -LocalPort %d -State Listen).OwningProcess" % PORT],
                capture_output=True, text=True).stdout
            pids = set(x.strip() for x in res.splitlines() if x.strip())
            for pid in pids:
                if pid == str(me):
                    continue
                info = subprocess.run(["powershell", "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_Process -Filter 'ProcessId=%s').CommandLine" % pid],
                    capture_output=True, text=True).stdout
                if any(p in info for p in pat) or (
                        "oracle_server" in info and me_path not in info and "sychos-hub" not in info):
                    subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
                    killed.append(pid)
        else:
            # WICHTIG: alten systemd-Service (v2) stoppen, sonst startet er durch
            # Restart=always sofort wieder und beide streiten um den Port
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.system("systemctl stop sychos-oracle >/dev/null 2>&1")
                os.system("systemctl disable sychos-oracle >/dev/null 2>&1")
            for pid in os.listdir("/proc"):
                if not pid.isdigit() or int(pid) == me:
                    continue
                try:
                    with open("/proc/%s/cmdline" % pid, "rb") as f:
                        cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
                except Exception:
                    continue
                if any(p in cmd for p in pat) or (
                        "oracle_server" in cmd and me_path not in cmd and "sychos-hub" not in cmd):
                    try:
                        os.kill(int(pid), 15)
                        killed.append(pid)
                    except Exception:
                        pass
    except Exception:
        pass
    if killed:
        time.sleep(1.5)
    # Erfolg = auf dem Port lauscht nichts mehr
    import socket as _sock
    try:
        c = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
        c.settimeout(1)
        c.connect(("127.0.0.1", PORT))
        c.close()
        return False
    except Exception:
        return True

def uninstall_autostart():
    if os.name == "nt":
        startup = os.path.join(os.environ.get("APPDATA", ""),
            "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
        lnk = os.path.join(startup, "SychosHub.lnk")
        if os.path.isfile(lnk):
            os.remove(lnk)
        print("  [OK] Autostart entfernt.")
    else:
        os.system("systemctl disable --now sychos-hub >/dev/null 2>&1")
        if os.path.isfile("/etc/systemd/system/sychos-hub.service"):
            os.remove("/etc/systemd/system/sychos-hub.service")
        print("  [OK] systemd-Service entfernt.")

if __name__ == "__main__":
    if "--set-keys" in sys.argv:
        write_api_keys_to_db()
        if "--no-start" in sys.argv:
            sys.exit(0)
        print("  -> Server wird gestartet...\n")
    if "--install" in sys.argv:
        if install_autostart():
            sys.exit(0)      # Linux: Service laeuft bereits -> nicht doppelt starten
    elif "--uninstall" in sys.argv:
        uninstall_autostart()
        sys.exit(0)
    main()
