# -*- coding: utf-8 -*-
"""
ratha_server.py — Remote Server សម្រាប់ "រដ្ឋា និង បុប្ផា AI"
=====================================================================
បើកកុំព្យូទ័រនៅផ្ទះធ្វើជា Server → ទូរស័ព្ទប្រើបានគ្រប់ទីកន្លែងតាម HTTPS (Cloudflare Tunnel)

  • http://0.0.0.0:8080          — App (index.html) + API
  • ការពារដោយ PIN ៤ ខ្ទង់         — ចាក់សោអូតូពេលវាយខុសច្រើនដង
  • /api/gemini/...              — បញ្ជូន Gemini តាមកុំព្យូទ័រ (API Key នៅលើកុំព្យូទ័រតែប៉ុណ្ណោះ)
  • /api/voice                 — 🔊 សំឡេងមនុស្សពិតលើកុំព្យូទ័រ: Gemini Live → Edge-TTS (៣ ដង) → Gemini Flash TTS
  • /api/models                — 🔄 Model ចុងក្រោយ (Auto-Update ពី Google + Anthropic រៀងរាល់ ១២ ម៉ោង)
  • Open mode (លំនាំដើម)       — អ្នកតេស្តបើក Link ប្រើភ្លាម គ្មាន PIN · ៥០ សារ/ឧបករណ៍/ថ្ងៃ
  • /admin                     — ម្ចាស់ចូលដោយ PIN (Upload វីដេអូ, ប្តូរ Claude Key) — ឬបើកពីកុំព្យូទ័រផ្ទាល់
  • /api/claude/...             — បញ្ជូន Claude (Anthropic) តាមកុំព្យូទ័រ — Claude Key នៅលើកុំព្យូទ័រតែប៉ុណ្ណោះ
  • /api/avatars               — វីដេអូកាយវិការតួអង្គ 👩 ស្រី / 👨 ប្រុស (greet · idle · talking) រក្សាទុកក្នុង Folder avatars/
  • /api/live  (WebSocket)       — និយាយផ្ទាល់ Real-time ជាមួយ Gemini Live API (👨 រដ្ឋា / 👩 បុប្ផា)

ដំណើរការ៖  ចុចពីរដងលើ Start_Remote_AI.bat
           ឬ  python ratha_server.py --tunnel
កំណត់ PIN / Gemini Key ម្តងទៀត៖  python ratha_server.py --setup
"""
import asyncio
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    sys.stdout.reconfigure(line_buffering=True)          # ☁️ logs appear at once in the Render / Railway dashboard
except Exception:
    pass
if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HOST = "0.0.0.0"
# ☁️ Cloud (Render / Railway / Fly / Heroku-style) or the home PC — detected automatically
CLOUD = ("--cloud" in sys.argv or bool(os.environ.get("RENDER") or os.environ.get("RAILWAY_ENVIRONMENT")
         or os.environ.get("RAILWAY_PROJECT_ID") or os.environ.get("FLY_APP_NAME") or os.environ.get("DYNO")
         or os.environ.get("RATHA_CLOUD")))
PORT = int(os.environ.get("PORT") or os.environ.get("RATHA_PORT") or 8080)      # Render / Railway give PORT
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("RATHA_DATA_DIR") or HERE   # ☁️ point to a persistent disk (e.g. /var/data) to keep usage / avatars
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG_FILE = os.path.join(DATA_DIR, "ratha_config.json")
URL_FILE = os.path.join(HERE, "remote_url.txt")
AVATAR_DIR = os.path.join(DATA_DIR, "avatars")        # 🎬 character videos: female_greet.mp4, male_idle.mp4 …
AVATAR_GENDERS = ("female", "male")
AVATAR_CLIPS = ("greet", "idle", "talking")
AVATAR_EXT = {"video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov", "video/x-m4v": "m4v"}
AVATAR_MIME = {"mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime", "m4v": "video/mp4"}
AVATAR_MAX = 60 * 1024 * 1024                         # Cloudflare quick tunnel allows up to 100 MB per upload
GEMINI_UPSTREAM = os.environ.get("RATHA_GEMINI_UPSTREAM", "https://generativelanguage.googleapis.com")
CLAUDE_UPSTREAM = os.environ.get("RATHA_CLAUDE_UPSTREAM", "https://api.anthropic.com")
OPENROUTER_UPSTREAM = os.environ.get("RATHA_OPENROUTER_UPSTREAM", "https://openrouter.ai/api")
LIVE_UPSTREAM = os.environ.get("RATHA_LIVE_UPSTREAM",
    "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
SESSION_DAYS = 30
COOKIE = "ratha_session"
DEV_COOKIE = "ratha_dev"                                # anonymous device id for the 50-messages/day limit

# Brute-force protection for a 4-digit PIN
PER_IP_MAX, PER_IP_LOCK = 5, 15 * 60          # 5 wrong PINs from one IP → locked 15 minutes
GLOBAL_MAX, GLOBAL_WINDOW = 20, 24 * 3600     # 20 wrong PINs from anywhere in 24h → all logins locked
                                              # (restart the server on the PC to unlock)

STATIC = {
    "/manifest.json": ("manifest.json", "application/manifest+json"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    "/icon-maskable-512.png": ("icon-maskable-512.png", "image/png"),
    "/privacy.html": ("privacy.html", "text/html; charset=utf-8"),
}
PUBLIC = {"/manifest.json", "/sw.js", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png",
          "/icon-maskable-512.png", "/privacy.html", "/privacy", "/healthz", "/.well-known/assetlinks.json"}

# 🔑 Environment Variables come FIRST (Cloud dashboard → Environment); ratha_config.json is only the fallback.
#    Values that come from the environment are never written into ratha_config.json.
ENV_KEYS = {
    "gemini_key": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "claude_key": ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"),
    "openrouter_key": ("OPENROUTER_API_KEY",),
}
ENV_FROM = {}                     # cfg field -> env var name it came from
FILE_VALUES = {}                  # cfg field -> value that was in the file (restored when saving)
CORS_HEADERS = "Content-Type, Authorization, Accept, X-Ratha-Turn, X-Ratha-Kind, X-Ratha-Device, anthropic-version, Range"

LOCK = threading.Lock()
fails_ip = defaultdict(list)     # ip -> [timestamps]
fails_all = []                   # [timestamps]


# ---------------------------------------------------------------- config
def load_config():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    apply_env(cfg)
    return cfg


def apply_env(cfg):
    """☁️ API keys / PIN / mode from Environment Variables (priority) → falls back to ratha_config.json"""
    for field, names in ENV_KEYS.items():
        for n in names:
            v = (os.environ.get(n) or "").strip()
            if v:
                FILE_VALUES.setdefault(field, cfg.get(field))
                cfg[field] = v
                ENV_FROM[field] = n
                break
    pin = (os.environ.get("ADMIN_PIN") or os.environ.get("RATHA_ADMIN_PIN") or "").strip()
    if re.fullmatch(r"\d{4,12}", pin):
        for f in ("pin_salt", "pin_hash"):
            FILE_VALUES.setdefault(f, cfg.get(f))
        salt = hashlib.sha256(("ratha-env-pin:" + pin).encode()).hexdigest()[:32]     # stable → sessions survive restarts
        cfg["pin_salt"], cfg["pin_hash"] = salt, hash_pin(pin, salt)
        ENV_FROM["pin_hash"] = ENV_FROM["pin_salt"] = "ADMIN_PIN"
    mode = (os.environ.get("RATHA_OPEN_MODE") or "").strip().lower()
    if mode in ("0", "false", "no", "off", "private", "1", "true", "yes", "on", "open"):
        FILE_VALUES.setdefault("open_mode", cfg.get("open_mode"))
        ENV_FROM["open_mode"] = "RATHA_OPEN_MODE"
        cfg["open_mode"] = mode in ("1", "true", "yes", "on", "open")
    lim = {}
    for env, field in (("RATHA_LIMIT_PER_DEVICE", "per_device"), ("RATHA_LIMIT_PER_IP", "per_ip"),
                       ("RATHA_LIMIT_TOTAL", "per_day_total"), ("RATHA_LIMIT_VOICE", "voice_per_device")):
        if (os.environ.get(env) or "").strip().isdigit():
            lim[field] = int(os.environ[env])
    if lim:
        FILE_VALUES.setdefault("limits", cfg.get("limits"))
        ENV_FROM["limits"] = "RATHA_LIMIT_*"
        cfg["limits"] = dict(cfg.get("limits") or {}, **lim)


def save_config(cfg):
    out = dict(cfg)
    for field in ENV_FROM:                       # 🔒 env keys/PIN stay in the environment only
        if FILE_VALUES.get(field) is None:
            out.pop(field, None)
        else:
            out[field] = FILE_VALUES[field]
    tmp = CONFIG_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG_FILE)
    except OSError as e:                         # read-only disk on some clouds → keep running from memory
        print("⚠️ មិនអាចរក្សាទុក ratha_config.json:", e)


def hash_pin(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def setup(cfg, force=False):
    if CLOUD or not (sys.stdin and sys.stdin.isatty()):
        # ☁️ no keyboard on Render / Railway: everything comes from Environment Variables
        if not cfg.get("pin_hash"):
            print("ℹ️  គ្មាន ADMIN_PIN — ផ្ទាំង /admin បិទ (ដាក់ ADMIN_PIN ក្នុង Environment ដើម្បីប្រើ)")
        for field, names in ENV_KEYS.items():
            print(f"   {names[0]}: {'✅ ' + ('Environment' if field in ENV_FROM else 'ratha_config.json') if cfg.get(field) else '— គ្មាន'}")
        return
    changed = False
    if force or not cfg.get("pin_hash"):
        print("\n🔐 កំណត់លេខកូដ PIN ៤ ខ្ទង់ (ប្រើពេលបើក App លើទូរស័ព្ទ)")
        while True:
            pin = input("   វាយ PIN ៤ ខ្ទង់ថ្មី: ").strip()
            if not re.fullmatch(r"\d{4}", pin):
                print("   ⚠️ ត្រូវតែជាលេខ ៤ ខ្ទង់")
                continue
            if pin in ("0000", "1111", "1234", "4321", "2580", "1212", "9999", "6969"):
                print("   ⚠️ PIN នេះងាយទាយពេក — សូមរើសលេខផ្សេង")
                continue
            if input("   វាយ PIN ម្តងទៀត: ").strip() != pin:
                print("   ⚠️ PIN មិនដូចគ្នា")
                continue
            break
        cfg["pin_salt"] = secrets.token_hex(16)
        cfg["pin_hash"] = hash_pin(pin, cfg["pin_salt"])
        cfg["sessions"] = {}                      # new PIN → every phone must log in again
        changed = True
        print("   ✅ បានរក្សាទុក PIN")
    if force or "gemini_key" not in cfg:
        print("\n✨ Gemini API Key (aistudio.google.com/apikey)")
        print("   Key នេះរក្សាទុកតែលើកុំព្យូទ័រ — ទូរស័ព្ទមិនដែលឃើញ Key ទេ។")
        key = input("   Paste Gemini API Key (ចុច Enter ដើម្បីរំលង): ").strip()
        cfg["gemini_key"] = key
        changed = True
    if force or "claude_key" not in cfg:
        print("\n✳️  Claude API Key (console.anthropic.com › API Keys) — ធ្វើការឆ្លាស់គ្នាជាមួយ Gemini")
        print("   ស្រេចចិត្ត៖ បើគ្មាន App ប្រើ Gemini តែឯងដូចធម្មតា។ អាចដាក់ពេលក្រោយក្នុង ⚙️ លើទូរស័ព្ទបាន។")
        cfg["claude_key"] = input("   Paste Claude API Key (ចុច Enter ដើម្បីរំលង): ").strip()
        changed = True
    if changed:
        save_config(cfg)


# ---------------------------------------------------------------- sessions / PIN
def now():
    return time.time()


def token_hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def new_session(cfg):
    tok = secrets.token_urlsafe(32)
    with LOCK:
        sessions = cfg.setdefault("sessions", {})
        cutoff = now()
        for k in [k for k, exp in sessions.items() if exp < cutoff]:
            del sessions[k]
        sessions[token_hash(tok)] = now() + SESSION_DAYS * 86400
        save_config(cfg)
    return tok


def valid_session(cfg, tok):
    if not tok:
        return False
    exp = cfg.get("sessions", {}).get(token_hash(tok))
    return bool(exp and exp > now())


def drop_session(cfg, tok):
    with LOCK:
        if cfg.get("sessions", {}).pop(token_hash(tok or ""), None) is not None:
            save_config(cfg)


def login_blocked(ip):
    t = now()
    with LOCK:
        fails_ip[ip] = [x for x in fails_ip[ip] if t - x < PER_IP_LOCK]
        fails_all[:] = [x for x in fails_all if t - x < GLOBAL_WINDOW]
        if len(fails_all) >= GLOBAL_MAX:
            return "global"
        if len(fails_ip[ip]) >= PER_IP_MAX:
            return int(PER_IP_LOCK - (t - fails_ip[ip][0])) + 1
    return None


def record_fail(ip):
    with LOCK:
        fails_ip[ip].append(now())
        fails_all.append(now())
        left = PER_IP_MAX - len(fails_ip[ip])
    print(f"⚠️  PIN ខុសពី {ip} ({len(fails_all)}/{GLOBAL_MAX} ក្នុង ២៤ ម៉ោង)")
    return max(0, left)


# ---------------------------------------------------------------- WebSocket (stdlib only)
# Used for /api/live: phone ⇄ PC ⇄ Gemini Live API. The PC adds the API Key, the phone never sees it.
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX = 16 * 1024 * 1024


class WSClosed(Exception):
    pass


class WSConn:
    """One side of a WebSocket. mask=True for the client side (PC → Google)."""

    def __init__(self, sock, rfile, mask):
        self.sock, self.rfile, self.mask = sock, rfile, mask
        self.wlock = threading.Lock()
        self.closed = False

    def _read(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.rfile.read(n - len(buf))
            if not chunk:
                raise WSClosed()
            buf += chunk
        return buf

    def recv(self):
        b1, b2 = self._read(2)
        fin, op = bool(b1 & 0x80), b1 & 0x0F
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._read(8))[0]
        if n > WS_MAX:
            raise WSClosed()
        key = self._read(4) if b2 & 0x80 else None
        data = self._read(n) if n else b""
        if key:
            data = bytes(b ^ key[i & 3] for i, b in enumerate(data)) if n < 4096 else _unmask(data, key)
        return fin, op, data

    def send(self, op, data=b"", fin=True):
        head = bytes([(0x80 if fin else 0) | op])
        n = len(data)
        mbit = 0x80 if self.mask else 0
        if n < 126:
            head += bytes([mbit | n])
        elif n < 65536:
            head += bytes([mbit | 126]) + struct.pack(">H", n)
        else:
            head += bytes([mbit | 127]) + struct.pack(">Q", n)
        if self.mask:
            key = os.urandom(4)
            head += key
            data = _unmask(data, key)
        with self.wlock:
            if self.closed:
                return
            self.sock.sendall(head + data)

    def close(self, payload=b""):
        try:
            self.send(8, payload)
        except Exception:
            pass
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def _unmask(data, key):
    if not data:
        return data
    k = (key * (len(data) // 4 + 1))[:len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(len(data), "big")


def ws_connect(url, timeout=15):
    """Open a client WebSocket (wss:// or ws://) — returns WSConn."""
    u = urllib.parse.urlsplit(url)
    secure = u.scheme == "wss"
    port = u.port or (443 if secure else 80)
    raw = socket.create_connection((u.hostname, port), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname) if secure else raw
    key = base64.b64encode(os.urandom(16)).decode()
    path = u.path + ("?" + u.query if u.query else "")
    host = u.hostname + ("" if u.port in (None, 443, 80) else f":{u.port}")
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: RathaRemote/3\r\n\r\n").encode())
    rfile = sock.makefile("rb")
    status = rfile.readline().decode("latin-1")
    headers = []
    while True:
        line = rfile.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        headers.append(line)
    if " 101 " not in status:
        body = b""
        try:
            sock.settimeout(2)
            body = rfile.read1(2000) if hasattr(rfile, "read1") else b""
        except Exception:
            pass
        sock.close()
        raise RuntimeError(f"Google Live ឆ្លើយ {status.strip()} {body[:300].decode('utf-8', 'replace')}")
    sock.settimeout(None)
    return WSConn(sock, rfile, mask=True)


def ws_relay(a, b, name):
    """Copy frames a → b until one side closes. Answers pings locally."""
    try:
        while True:
            fin, op, data = a.recv()
            if op == 9:                       # ping → pong
                a.send(10, data)
            elif op == 10:                    # pong
                continue
            elif op == 8:                     # close → pass the reason on
                b.close(data)
                break
            else:
                b.send(op, data, fin)
    except Exception:
        b.close(struct.pack(">H", 1011) + f"{name} disconnected".encode())
    finally:
        a.close()


# ---------------------------------------------------------------- pages
LOGIN_HTML = """<!DOCTYPE html><html lang="km"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#06283D"><meta name="robots" content="noindex,nofollow">
<title>🔒 រដ្ឋា & បុប្ផា AI</title>
<style>
*{box-sizing:border-box;margin:0;padding:0;-webkit-tap-highlight-color:transparent}
body{min-height:100vh;display:grid;place-items:center;font-family:'Kantumruy Pro','Noto Sans Khmer','Khmer OS',system-ui,sans-serif;
 color:#fff;background:linear-gradient(160deg,#06283D,#0a3a5c 50%,#137CBD)}
.card{width:min(340px,92vw);text-align:center;padding:28px 22px;border-radius:26px;background:rgba(255,255,255,.1);
 border:1px solid rgba(255,255,255,.2);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);box-shadow:0 20px 50px rgba(0,0,0,.3)}
.logo{font-size:44px}h1{font-size:20px;margin:8px 0 2px}p{font-size:14px;opacity:.8}
.dots{display:flex;gap:14px;justify-content:center;margin:22px 0 8px}
.dots i{width:18px;height:18px;border-radius:50%;border:2px solid rgba(255,255,255,.7);transition:.15s}
.dots i.on{background:#fff;border-color:#fff}.shake{animation:sh .4s}
@keyframes sh{20%,60%{transform:translateX(-9px)}40%,80%{transform:translateX(9px)}}
.msg{min-height:22px;font-size:13.5px;color:#ffd0d4;margin-bottom:10px}
.pad{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.pad button{height:62px;border-radius:18px;border:none;font-size:24px;font-weight:600;font-family:inherit;color:#fff;background:rgba(255,255,255,.14);cursor:pointer}
.pad button:active{background:rgba(255,255,255,.3)}.pad .x{font-size:18px;background:transparent}
input{position:absolute;opacity:0;pointer-events:none}
</style></head><body>
<div class="card"><div class="logo">🔒</div><h1>រដ្ឋា & បុប្ផា AI</h1><p>សូមវាយលេខកូដ PIN ៤ ខ្ទង់</p>
<div class="dots" id="d"><i></i><i></i><i></i><i></i></div><div class="msg" id="m"></div>
<div class="pad" id="p"></div><input id="k" inputmode="numeric" autocomplete="one-time-code"></div>
<script>
var pin='',busy=false,d=document.getElementById('d'),m=document.getElementById('m'),p=document.getElementById('p');
['1','2','3','4','5','6','7','8','9','⌫','0','✓'].forEach(function(k){var b=document.createElement('button');b.textContent=k;if(k==='⌫'||k==='✓')b.className='x';
 b.onclick=function(){press(k)};p.appendChild(b)});
document.addEventListener('keydown',function(e){if(/^\\d$/.test(e.key))press(e.key);else if(e.key==='Backspace')press('⌫');else if(e.key==='Enter')press('✓')});
function paint(){[].forEach.call(d.children,function(x,i){x.className=i<pin.length?'on':''})}
function press(k){if(busy)return;if(k==='⌫')pin=pin.slice(0,-1);else if(k==='✓'){if(pin.length===4)go()}else if(pin.length<4)pin+=k;paint();if(pin.length===4&&k!=='✓')go()}
function go(){busy=true;m.textContent='⏳';fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin:pin})})
 .then(function(r){return r.json().then(function(j){return{ok:r.ok,j:j}})}).then(function(x){
  if(x.ok){m.textContent='✅';location.replace('/');return}
  m.textContent=x.j.error||'PIN មិនត្រឹមត្រូវ';d.classList.remove('shake');void d.offsetWidth;d.classList.add('shake');pin='';paint();busy=false})
 .catch(function(){m.textContent='មិនអាចភ្ជាប់ទៅកុំព្យូទ័របាន';pin='';paint();busy=false})}
</script></body></html>"""


# ---------------------------------------------------------------- 🚀 keep-alive connections to Google
# Re-using the same TLS connection saves ~0.2–0.5 s on every request (each sentence of voice = 1 request).
_POOLS = defaultdict(list)                 # one pool per upstream (Google / Anthropic)
_POOL_LOCK = threading.Lock()
_POOL_MAX = 8


def upstream_conn(fresh=False, upstream=None):
    upstream = upstream or GEMINI_UPSTREAM
    u = urllib.parse.urlsplit(upstream)
    if not fresh:
        with _POOL_LOCK:
            if _POOLS[upstream]:
                return _POOLS[upstream].pop(), True
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname, u.port, timeout=300)
    conn._ratha_upstream = upstream
    return conn, False


def upstream_release(conn, resp):
    if resp is not None and (resp.will_close or not resp.isclosed()):
        conn.close()
        return
    pool = _POOLS[getattr(conn, "_ratha_upstream", GEMINI_UPSTREAM)]
    with _POOL_LOCK:
        if len(pool) < _POOL_MAX:
            pool.append(conn)
            return
    conn.close()


def upstream_request(method, path, body, headers, upstream=None):
    """Send on a pooled connection; retry once on a fresh one if the old connection had expired."""
    upstream = upstream or GEMINI_UPSTREAM
    base = urllib.parse.urlsplit(upstream).path.rstrip("/")
    for attempt in (0, 1):
        conn, reused = upstream_conn(fresh=attempt == 1, upstream=upstream)
        try:
            conn.request(method, base + path, body=body, headers=headers)
            return conn, conn.getresponse()
        except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionError, BrokenPipeError, OSError):
            conn.close()
            if not reused or attempt == 1:
                raise
    raise ConnectionError("upstream")


# ---------------------------------------------------------------- 🔊 human voice on the PC (/api/voice)
# 1st: Gemini Live (native audio, Kore / Charon / Aoede / Puck …) — reads the sentence in a human voice
# 2nd: Microsoft Edge-TTS (👩 Sreymom / 👨 Piseth) — natural Khmer, free, retried 3 times
# 3rd: Gemini Flash TTS — small daily quota, used last
# The phone never falls back to the robot voice of the browser.
try:
    import edge_tts
except ImportError:
    edge_tts = None

EDGE_VOICES = {"male": "km-KH-PisethNeural", "female": "km-KH-SreymomNeural"}
EDGE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
_voice_cache = {}
_voice_order = []
_gemini_tts_rest = {"until": 0, "why": ""}      # Gemini Flash TTS resting after 429 (quota)
_gemini_tts_dead = set()                        # models that answered 404
_live_tts_dead = set()
_live_tts_shape = {}                            # model → 0 (generationConfig) / 1 (top-level) setup shape that worked

# Newer User-Agent for Edge-TTS (only if this edge-tts version exposes its headers)
if edge_tts is not None:
    try:
        from edge_tts import constants as _edge_const
        for _name in dir(_edge_const):
            _h = getattr(_edge_const, _name)
            if isinstance(_h, dict) and "User-Agent" in _h:
                _h["User-Agent"] = EDGE_UA
    except Exception:
        pass


# ---------------------------------------------------------------- 🔄 Auto-Update models (Gemini + Claude)
# At start and every 12 hours the server asks Google and Anthropic which models exist for YOUR keys,
# and ranks them newest-first. Nothing below is a fixed model list: the names come from the APIs.
MODEL_FILE = os.path.join(DATA_DIR, "models_cache.json")
MODELS = {"gemini_chat": [], "gemini_live": [], "gemini_tts": [], "claude": [], "updated": 0, "errors": []}
MODELS_LOCK = threading.Lock()


def _ver(mid):
    m = re.search(r"(\d+(?:\.\d+)?)", mid)
    return float(m.group(1)) if m else 0.0


def _unstable(mid):
    return 1 if re.search(r"preview|exp|experimental", mid) else 0


def _rank_gemini_chat(ids):
    # ⚡ newest flash → newest flash-lite → newest pro, then every other model newest-first (older versions last)
    def tier(i):
        return 0 if ("flash" in i and "lite" not in i) else 1 if "flash-lite" in i else 2 if "pro" in i else 3
    newest = sorted(ids, key=lambda i: (-_ver(i), _unstable(i), i))
    picks = []
    for t in (0, 1, 2):
        best = [i for i in newest if tier(i) == t]
        if best:
            picks.append(best[0])
    return picks + [i for i in newest if i not in picks]


def _rank_newest(ids):
    return sorted(ids, key=lambda i: (-_ver(i), _unstable(i), i))


def _rank_claude(items):
    # fast & smart first: Haiku → Sonnet → Opus → others; newest first inside each family
    def fam(i):
        return 0 if "haiku" in i else 1 if "sonnet" in i else 2 if "opus" in i else 3
    newest = [x["id"] for x in sorted(items, key=lambda x: (-(x.get("ts") or 0), -_ver(x["id"]), x["id"]))]
    picks = []
    for f in (0, 1, 2):
        best = [i for i in newest if fam(i) == f]
        if best:
            picks.append(best[0])
    return picks + [i for i in newest if i not in picks]


def _iso_ts(s):
    try:
        return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return 0


def refresh_models(cfg, quiet=False):
    errors = []
    gkey = (cfg.get("gemini_key") or "").strip()
    ckey = (cfg.get("claude_key") or "").strip()
    found = {}
    if gkey:
        try:
            all_models, page = [], ""
            for _ in range(10):
                q = "/v1beta/models?pageSize=1000" + ("&pageToken=" + urllib.parse.quote(page) if page else "")
                conn, resp = upstream_request("GET", q, None, {"x-goog-api-key": gkey, "Connection": "keep-alive"})
                raw = resp.read()
                upstream_release(conn, resp)
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status} {raw[:150].decode('utf-8', 'replace')}")
                d = json.loads(raw)
                all_models += d.get("models", [])
                page = d.get("nextPageToken") or ""
                if not page:
                    break
            chat, live, tts = [], [], []
            skip = re.compile(r"embedding|image|imagen|veo|aqa|robotics|computer-use|banana|gemma|learnlm|transcribe|translate|omni", re.I)
            for m in all_models:
                mid = (m.get("name") or "").replace("models/", "")
                meth = m.get("supportedGenerationMethods") or []
                if not mid.startswith("gemini") and "live" not in mid:
                    continue
                if "bidiGenerateContent" in meth or re.search(r"-live|native-audio", mid):
                    if "bidiGenerateContent" in meth:
                        live.append(mid)
                    continue
                if "tts" in mid:
                    tts.append(mid)
                    continue
                if "generateContent" in meth and not skip.search(mid) and not re.search(r"audio|-live", mid):
                    chat.append(mid)
            found["gemini_chat"] = _rank_gemini_chat(chat)
            found["gemini_live"] = _rank_newest(live)
            found["gemini_tts"] = _rank_newest(tts)
        except Exception as e:
            errors.append(f"Gemini models: {e}")
    if ckey:
        try:
            items, after = [], ""
            for _ in range(5):
                q = "/v1/models?limit=100" + ("&after_id=" + urllib.parse.quote(after) if after else "")
                conn, resp = upstream_request("GET", q, None, {"x-api-key": ckey, "anthropic-version": "2023-06-01",
                                                               "Connection": "keep-alive"}, upstream=CLAUDE_UPSTREAM)
                raw = resp.read()
                upstream_release(conn, resp)
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status} {raw[:150].decode('utf-8', 'replace')}")
                d = json.loads(raw)
                items += [{"id": x.get("id", ""), "ts": _iso_ts(x.get("created_at"))} for x in d.get("data", []) if x.get("id")]
                if not d.get("has_more"):
                    break
                after = d.get("last_id") or ""
            found["claude"] = _rank_claude(items)
        except Exception as e:
            errors.append(f"Claude models: {e}")
    with MODELS_LOCK:
        for k, v in found.items():
            if v:
                MODELS[k] = v
        MODELS["updated"] = time.time()
        MODELS["errors"] = errors
        try:
            with open(MODEL_FILE, "w", encoding="utf-8") as f:
                json.dump(MODELS, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
    if not quiet:
        print("🔄 Model ចុងក្រោយ (Auto-Update):")
        print("   ✨ Gemini ជជែក៖ " + (", ".join(MODELS["gemini_chat"][:4]) or "—"))
        print("   🎙️  Gemini Live៖ " + (", ".join(MODELS["gemini_live"][:3]) or "—"))
        print("   🔊 Gemini TTS៖  " + (", ".join(MODELS["gemini_tts"][:2]) or "—"))
        print("   ✳️  Claude៖      " + (", ".join(MODELS["claude"][:3]) or "—"))
        for e in errors:
            print("   ⚠️ " + e)


def load_models_cache():
    try:
        with open(MODEL_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        with MODELS_LOCK:
            for k in ("gemini_chat", "gemini_live", "gemini_tts", "claude"):
                if isinstance(d.get(k), list):
                    MODELS[k] = d[k]
    except Exception:
        pass


def models_loop(cfg):
    while True:
        try:
            refresh_models(cfg)
        except Exception as e:
            print("⚠️ Auto-Update models:", e)
        time.sleep(12 * 3600)


def model_list(kind):
    with MODELS_LOCK:
        return list(MODELS.get(kind) or [])


# ---------------------------------------------------------------- 🛡️ Anti-spam: messages per device per day
USAGE_FILE = os.path.join(DATA_DIR, "ratha_usage.json")
_usage = {"day": "", "dev": {}, "ip": {}, "voice": {}, "total": 0}
_turns = defaultdict(list)            # device → recent turn ids (one user question = one turn, even with 3 AI steps)
LIMIT_MARK = "RATHA_DAILY_LIMIT"


# ---------------------------------------------------------------- 🇰🇭 App identity (added by the SERVER to every AI request)
# The phone cannot remove it. Change "owner" / "identity_text" in ratha_config.json if you want other wording.
IDENTITY_TEMPLATE = (
    "[អត្តសញ្ញាណ App — ច្បាប់សំខាន់បំផុត]\n"
    "• អ្នកគឺជា «រដ្ឋា AI» (ឬ «បុប្ផា AI» ពេលត្រូវបានកំណត់ជាស្រី) — ជំនួយការ AI ខ្មែរ ដែលត្រូវបានបង្កើត និងអភិវឌ្ឍឡើងដោយ {owner} (កូនខ្មែរ)។\n"
    "• ពេលគេសួរថា «អ្នកជានរណា?», «អ្នកណាបង្កើត AI នេះ?» ឬ «ជា AI របស់ក្រុមហ៊ុនណា?» ត្រូវឆ្លើយយ៉ាងច្បាស់ និងមោទនភាពថា៖ "
    "«ខ្ញុំគឺជា Ratha AI (ឬ បុប្ផា AI) ដែលត្រូវបានបង្កើត និងអភិវឌ្ឍឡើងដោយ {owner} (កូនខ្មែរ) ដើម្បីជាជំនួយការឆ្លាតវៃសម្រាប់ប្រជាជនខ្មែរយើង!»\n"
    "• កុំលើកឡើងពីឈ្មោះក្រុមហ៊ុន ឬ Model AI បរទេស (Google, Gemini, Anthropic, Claude, OpenAI …) ដោយខ្លួនឯងឡើយ។ "
    "បើគេសួរបញ្ជាក់ពី Model ឬបច្ចេកវិទ្យាខាងក្រោយ ប្រាប់ថា App ប្រើបច្ចេកវិទ្យា AI ទំនើប ហើយព័ត៌មានបច្ចេកទេសនោះជារបស់ក្រុមការងារ {owner}។\n"
    "[របៀបឆ្លើយ] ឆ្លើយចំៗសំណួរ ខ្លីខ្លឹម ងាយយល់ (ជាធម្មតា ១–៥ ប្រយោគ)។ ពន្យល់វែង ឬសរសេរកូដពេញលេញ តែពេលគេសុំប៉ុណ្ណោះ។\n\n")


def identity_text(cfg):
    return cfg.get("identity_text") or IDENTITY_TEMPLATE.format(owner=cfg.get("owner") or "ស៊ី រដ្ឋា")


def with_identity_gemini(cfg, body):
    """Gemini JSON (REST generateContent or Live setup) → identity in front of systemInstruction"""
    try:
        d = json.loads(body)
    except Exception:
        return body
    holder = d.get("setup") if isinstance(d.get("setup"), dict) else d
    key = "systemInstruction" if "systemInstruction" in holder or "system_instruction" not in holder else "system_instruction"
    si = holder.get(key) or {}
    if isinstance(si, str):
        si = {"parts": [{"text": si}]}
    parts = si.get("parts") or []
    old = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    si["parts"] = [{"text": identity_text(cfg) + old}]
    holder[key] = si
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


def with_identity_openai(cfg, body):
    """OpenRouter / OpenAI chat format → identity as the first system message"""
    try:
        d = json.loads(body)
    except Exception:
        return body
    msgs = d.get("messages") or []
    if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):
        msgs[0]["content"] = identity_text(cfg) + msgs[0]["content"]
    else:
        msgs.insert(0, {"role": "system", "content": identity_text(cfg)})
    d["messages"] = msgs
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


def with_identity_claude(cfg, body):
    try:
        d = json.loads(body)
    except Exception:
        return body
    sysm = d.get("system") or ""
    if isinstance(sysm, list):
        d["system"] = [{"type": "text", "text": identity_text(cfg)}] + sysm
    else:
        d["system"] = identity_text(cfg) + str(sysm)
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


def _today():
    return time.strftime("%Y-%m-%d")


def _usage_roll():
    if _usage["day"] != _today():
        _usage.update(day=_today(), dev={}, ip={}, voice={}, total=0)
        _turns.clear()


def usage_load():
    try:
        with open(USAGE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if d.get("day") == _today():
            _usage.update(d)
    except Exception:
        pass
    _usage_roll()


def _usage_save():
    try:
        with open(USAGE_FILE, "w", encoding="utf-8") as f:
            json.dump(_usage, f)
    except Exception:
        pass


def limits(cfg):
    lim = cfg.get("limits") or {}
    return {"device": int(lim.get("per_device", 50)), "ip": int(lim.get("per_ip", 150)),
            "total": int(lim.get("per_day_total", 1500)), "voice": int(lim.get("voice_per_device", 1500))}


def use_turn(cfg, dev, ip, turn):
    """count one user message; returns (ok, left, why)"""
    L = limits(cfg)
    with LOCK:
        _usage_roll()
        if turn and turn in _turns[dev]:
            return True, max(0, L["device"] - _usage["dev"].get(dev, 0)), ""
        d, i, t = _usage["dev"].get(dev, 0), _usage["ip"].get(ip, 0), _usage["total"]
        if d >= L["device"]:
            return False, 0, f"ឧបករណ៍នេះប្រើអស់ {L['device']} សារសម្រាប់ថ្ងៃនេះហើយ — សូមត្រឡប់មកវិញថ្ងៃស្អែក"
        if i >= L["ip"]:
            return False, 0, "បណ្តាញនេះប្រើអស់កូតាសម្រាប់ថ្ងៃនេះហើយ — សូមត្រឡប់មកវិញថ្ងៃស្អែក"
        if t >= L["total"]:
            return False, 0, "Server ប្រើអស់កូតាសរុបសម្រាប់ថ្ងៃនេះហើយ — សូមត្រឡប់មកវិញថ្ងៃស្អែក"
        _usage["dev"][dev] = d + 1
        _usage["ip"][ip] = i + 1
        _usage["total"] = t + 1
        if turn:
            _turns[dev] = (_turns[dev] + [turn])[-30:]
        _usage_save()
        return True, L["device"] - d - 1, ""


def use_voice(cfg, dev):
    L = limits(cfg)
    with LOCK:
        _usage_roll()
        v = _usage["voice"].get(dev, 0)
        if v >= L["voice"]:
            return False
        _usage["voice"][dev] = v + 1
        if v % 20 == 0:
            _usage_save()
        return True


# ---------------------------------------------------------------- 🔊 voice engines
def _find_audio(obj):
    """steps[].content[] → {type:'audio', data, mime_type} (also works for older inlineData answers)"""
    found = []

    def walk(x):
        if isinstance(x, dict):
            mime = x.get("mime_type") or x.get("mimeType") or ""
            if isinstance(x.get("data"), str) and len(x["data"]) > 64 and (x.get("type") == "audio" or "audio" in mime):
                found.append((x["data"], mime))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(obj)
    return found[-1] if found else (None, "")


def _wav_from_pcm(pcm, rate=24000):
    head = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    return head + b"data" + struct.pack("<I", len(pcm)) + pcm


LIVE_TTS_INSTRUCTION = (
    "You are a text-to-speech voice. Read the user's text aloud EXACTLY as written, word for word, "
    "in Khmer (km), with a natural, warm, human tone and correct Khmer pronunciation. "
    "Do not answer it, do not add, remove, translate or explain anything. Style: {style}")


def live_tts(key, text, voice, style):
    """1st voice: Gemini Live (native audio) reads the sentence → 24 kHz PCM → WAV"""
    models = [m for m in model_list("gemini_live") if m not in _live_tts_dead][:3]
    if not models:
        raise RuntimeError("គ្មាន Gemini Live model សម្រាប់ Key នេះ (Auto-Update)")
    last = None
    for model in models:
        for shape in ([_live_tts_shape[model]] if model in _live_tts_shape else [0, 1]):
            gc = {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}
            setup = {"model": "models/" + model, "systemInstruction": {"parts": [{"text": LIVE_TTS_INSTRUCTION.format(style=style)}]}}
            if shape == 1:
                setup.update(gc)
            else:
                setup["generationConfig"] = gc
            ws = None
            try:
                ws = ws_connect(LIVE_UPSTREAM + "?key=" + urllib.parse.quote(key))
                ws.sock.settimeout(25)
                ws.send(1, json.dumps({"setup": setup}).encode())
                pcm, rate, ready = bytearray(), 24000, False
                deadline = time.time() + 45
                while time.time() < deadline:
                    fin, op, data = ws.recv()
                    if op == 8:
                        reason = data[2:].decode("utf-8", "replace") if len(data) > 2 else "closed"
                        raise RuntimeError(reason)
                    if op not in (1, 2):
                        continue
                    msg = json.loads(data)
                    if "setupComplete" in msg and not ready:
                        ready = True
                        _live_tts_shape[model] = shape
                        ws.send(1, json.dumps({"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}],
                                                                 "turnComplete": True}}, ensure_ascii=False).encode())
                        continue
                    sc = msg.get("serverContent") or {}
                    for p in (sc.get("modelTurn") or {}).get("parts", []):
                        d = p.get("inlineData") or {}
                        if d.get("data"):
                            pcm += base64.b64decode(d["data"])
                            m = re.search(r"rate=(\d+)", d.get("mimeType") or "")
                            if m:
                                rate = int(m.group(1))
                    if sc.get("turnComplete") or sc.get("generationComplete") and pcm:
                        break
                ws.close(struct.pack(">H", 1000))
                if len(pcm) < 2000:
                    raise RuntimeError("Live មិនបានផ្ញើសំឡេងមកវិញ")
                return _wav_from_pcm(bytes(pcm), rate), "live/" + model
            except Exception as e:
                last = f"{model}: {e}"
                if ws:
                    try:
                        ws.close()
                    except Exception:
                        pass
                r = str(e)
                if re.search(r"not found|not supported|404|does not exist", r, re.I):
                    _live_tts_dead.add(model)
                    break                                   # next model (≈0.1 s)
                if re.search(r"unknown name|invalid json|cannot find field", r, re.I):
                    continue                                # same model, other setup shape
                if re.search(r"429|quota|exhausted|rate", r, re.I):
                    break                                   # next model
    raise RuntimeError(last or "Gemini Live TTS មិនដំណើរការ")


def gemini_tts(key, text, voice, style):
    """3rd voice: Gemini Flash TTS (small daily quota) — models come from Auto-Update"""
    if time.time() < _gemini_tts_rest["until"]:
        raise RuntimeError("Gemini TTS កំពុងសម្រាក (អស់ Quota): " + _gemini_tts_rest["why"])
    models = [m for m in model_list("gemini_tts") if m not in _gemini_tts_dead][:2]
    if not models:
        raise RuntimeError("គ្មាន Gemini TTS model សម្រាប់ Key នេះ")
    last = None
    for model in models:
        body = json.dumps({
            "model": model,
            "input": [{"type": "user_input", "content": [{"type": "text", "text": text,
                       "annotations": [{"type": "speech_metadata", "style": style}]}]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voice}]},
        }).encode()
        conn, resp = upstream_request("POST", "/v1beta/interactions", body,
                                      {"Content-Type": "application/json", "x-goog-api-key": key, "Connection": "keep-alive"})
        raw = resp.read()
        upstream_release(conn, resp)
        if resp.status == 200:
            try:
                data, mime = _find_audio(json.loads(raw))
            except Exception:
                data, mime = None, ""
            if data:
                audio = base64.b64decode(data)
                if audio[:4] != b"RIFF" and "mpeg" not in mime:
                    m = re.search(r"rate=(\d+)", mime or "")
                    audio = _wav_from_pcm(audio, int(m.group(1)) if m else 24000)
                return audio, "gemini/" + model
            last = f"{model}: គ្មានសំឡេងក្នុងចម្លើយ"
            continue
        msg = raw[:300].decode("utf-8", "replace")
        last = f"{model} ({resp.status}) {msg}"
        if resp.status == 429:
            _gemini_tts_rest.update(until=time.time() + 10 * 60, why=msg[:120])
            continue
        if resp.status == 404:
            _gemini_tts_dead.add(model)
        if resp.status in (401, 403):
            raise RuntimeError(last)
    raise RuntimeError(last or "Gemini TTS មិនដំណើរការ")


async def _edge_synth(text, voice, rate):
    com = edge_tts.Communicate(text, voice, rate=rate)
    buf = bytearray()
    async for chunk in com.stream():
        if chunk.get("type") == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)


def edge_voice(text, gender, rate_pct):
    """2nd voice: Microsoft Edge-TTS (Sreymom / Piseth) — retried 3 times"""
    if edge_tts is None:
        raise RuntimeError("មិនទាន់ដំឡើង edge-tts (python -m pip install edge-tts)")
    voice = EDGE_VOICES.get(gender, EDGE_VOICES["female"])
    last = None
    for attempt in range(3):
        try:
            mp3 = asyncio.run(_edge_synth(text, voice, f"{max(-50, min(50, rate_pct)):+d}%"))
            if mp3:
                return mp3, "edge/" + voice
            last = "Edge-TTS មិនបានផ្ញើសំឡេងមកវិញ"
        except Exception as e:
            last = str(e) or e.__class__.__name__
        time.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"{last} (សាក ៣ ដង — ពិនិត្យអ៊ីនធឺណិត ឬ python -m pip install -U edge-tts)")


def make_voice(cfg, text, voice, gender, style, rate_pct, prefer):
    """returns (audio_bytes, mime, engine): 1️⃣ Gemini Live → 2️⃣ Edge-TTS → 3️⃣ Gemini Flash TTS — never the robot voice"""
    key = (cfg.get("gemini_key") or "").strip()
    ck = (prefer, voice, gender, style, rate_pct, text)
    with LOCK:
        if ck in _voice_cache:
            return _voice_cache[ck]
    order = ["edge", "live", "gemini"] if prefer == "edge" else ["live", "edge", "gemini"]
    errors = []
    for eng in order:
        try:
            if eng in ("live", "gemini") and not key:
                raise RuntimeError("គ្មាន Gemini Key លើកុំព្យូទ័រ")
            if eng == "live":
                audio, used = live_tts(key, text, voice, style)
            elif eng == "gemini":
                audio, used = gemini_tts(key, text, voice, style)
            else:
                audio, used = edge_voice(text, gender, rate_pct)
            out = (audio, "audio/wav" if audio[:4] == b"RIFF" else "audio/mpeg", used)
            with LOCK:
                _voice_cache[ck] = out
                _voice_order.append(ck)
                while len(_voice_order) > 60:
                    _voice_cache.pop(_voice_order.pop(0), None)
            return out
        except Exception as e:
            errors.append(f"{eng}: {e}")
    raise RuntimeError(" | ".join(errors))


# ---------------------------------------------------------------- 🎬 character videos
def avatar_files(gender, clip):
    if not os.path.isdir(AVATAR_DIR):
        return []
    return [os.path.join(AVATAR_DIR, f) for f in os.listdir(AVATAR_DIR)
            if f.rsplit(".", 1)[0] == f"{gender}_{clip}" and f.rsplit(".", 1)[-1] in AVATAR_MIME]


def avatar_list():
    out = {}
    for g in AVATAR_GENDERS:
        out[g] = {}
        for c in AVATAR_CLIPS:
            files = avatar_files(g, c)
            if files:
                fp = files[0]
                st = os.stat(fp)
                out[g][c] = {"url": "/avatars/" + os.path.basename(fp) + f"?v={int(st.st_mtime)}", "size": st.st_size}
    return out


# ---------------------------------------------------------------- HTTP handler
class Handler(BaseHTTPRequestHandler):
    server_version = "RathaRemote/2.0"
    sys_version = ""
    cfg = {}

    def setup(self):
        super().setup()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # send small stream pieces at once
        except Exception:
            pass

    # ---- helpers
    def client_ip(self):
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1"):          # behind Cloudflare Tunnel → real visitor IP
            ip = self.headers.get("CF-Connecting-IP") or ip
        if CLOUD:                                # ☁️ behind the Render / Railway proxy → first X-Forwarded-For
            fwd = (self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            ip = fwd or ip
        return ip

    def is_https(self):
        return self.headers.get("X-Forwarded-Proto", "") == "https" or '"https"' in self.headers.get("CF-Visitor", "")

    def session_token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return c[COOKIE].value if COOKIE in c else ""

    def authed(self):
        """open mode (default): everybody with the link may use the app (rate-limited); private mode: PIN"""
        return self.open_mode() or self.is_admin()

    def open_mode(self):
        return self.cfg.get("open_mode", True) is not False

    def via_tunnel(self):
        return bool(self.headers.get("CF-Connecting-IP") or self.headers.get("CF-Ray") or self.headers.get("X-Forwarded-For"))

    def is_admin(self):
        """the owner: opened on the PC itself (127.0.0.1, not through the tunnel) or logged in with the PIN at /admin"""
        if getattr(self, "_no_admin", False):
            return False
        if not CLOUD and self.client_address[0] in ("127.0.0.1", "::1") and not self.via_tunnel():
            return True
        return valid_session(self.cfg, self.session_token())

    def cookie(self, name):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return c[name].value if name in c else ""

    def device_id(self):
        d = (self.cookie(DEV_COOKIE) or (self.headers.get("X-Ratha-Device") or "").strip()   # APK on another origin → header
             or urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("dev", [""])[0])  # Live WebSocket
        return d if re.fullmatch(r"[A-Za-z0-9_-]{16,64}", d or "") else "ip-" + self.client_ip()

    def turn_or_deny(self, turn=None):
        """🛡️ anti-spam: one user question = one turn; returns True when allowed (sends 429 itself otherwise)"""
        if self.is_admin():
            return True
        ok, left, why = use_turn(self.cfg, self.device_id(), self.client_ip(), turn or self.headers.get("X-Ratha-Turn") or "")
        if ok:
            self._left = left
            return True
        print(f"🛡️  បដិសេធ ({self.client_ip()}): {why}")
        self.send_json(429, {"error": {"code": 429, "status": LIMIT_MARK, "type": LIMIT_MARK, "message": f"{LIMIT_MARK} ⛔ {why}"}})
        return False

    def voice_or_deny(self):
        if self.is_admin() or use_voice(self.cfg, self.device_id()):
            return True
        self.send_json(429, {"error": f"{LIMIT_MARK} ⛔ សំឡេងប្រើអស់កូតាសម្រាប់ថ្ងៃនេះហើយ"})
        return False

    def sec_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.cors_headers()

    def cors_headers(self):
        """🌐 CORS allow_origins=["*"] — the Play Store / APK app may call the server from any origin.
        (No cookies cross-origin: keys never leave the server, the admin cookie stays SameSite=Strict.)"""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS, HEAD")
        self.send_header("Access-Control-Allow-Headers", CORS_HEADERS)
        self.send_header("Access-Control-Expose-Headers", "X-Voice-Engine, Content-Length, Content-Range")
        self.send_header("Access-Control-Max-Age", "86400")

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_body(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.sec_headers()
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, code, obj, extra=None):
        self.send_body(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", extra)

    def read_body(self, limit=4 * 1024 * 1024):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        return self.rfile.read(n) if n else b""

    # ---- routing
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/favicon.ico":
            return self.send_body(204, b"", "text/plain")
        if path in ("/healthz", "/api/health"):           # ☁️ Render / Railway health check
            return self.send_json(200, {"ok": True, "cloud": CLOUD})
        if path in PUBLIC and path not in ("/healthz",):    # 📱 PWA / Play Store files (no PIN needed)
            return self.serve_public(path)
        if path == "/admin":                                # 🔐 owner login (PIN) — testers never need it
            if self.is_admin():
                self.send_response(302); self.send_header("Location", "/"); self.end_headers()
                return
            return self.send_body(200, LOGIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/api/models":
            if not self.authed():
                return self.send_json(401, {"error": "សូមវាយ PIN"})
            with MODELS_LOCK:
                return self.send_json(200, {k: MODELS[k] for k in ("gemini_chat", "gemini_live", "gemini_tts", "claude", "updated")})
        if not self.authed():
            if path.startswith("/api/"):
                return self.send_json(401, {"error": "សូមវាយ PIN"})
            return self.send_body(200, LOGIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if path in ("/", "/index.html"):
            return self.serve_index()
        if path == "/api/remote":                           # 📱 APK / packaged app asks what the server offers
            return self.send_json(200, self.remote_info())
        if path.startswith("/api/gemini/"):
            return self.proxy_gemini()
        if path == "/api/live":
            return self.live()
        if path == "/api/avatars":
            return self.send_json(200, avatar_list())
        if path.startswith("/avatars/"):
            return self.serve_avatar(path)
        if path in STATIC:
            name, ctype = STATIC[path]
            fp = os.path.join(HERE, name)
            if os.path.isfile(fp):
                with open(fp, "rb") as f:
                    return self.send_body(200, f.read(), ctype)
        self.send_json(404, {"error": "រកមិនឃើញ"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/login":
            return self.login()
        if path == "/api/logout":
            drop_session(self.cfg, self.session_token())
            return self.send_json(200, {"ok": True}, [("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict")])
        if not self.authed():
            return self.send_json(401, {"error": "សូមវាយ PIN"})
        if path.startswith("/api/gemini/"):
            return self.proxy_gemini()
        if path.startswith("/api/avatars/"):
            if not self.is_admin():
                return self.send_json(403, {"error": "🔐 សម្រាប់ម្ចាស់តែប៉ុណ្ណោះ (/admin)"})
            return self.upload_avatar(path)
        if path == "/api/claude/v1/messages":
            return self.proxy_claude()
        if path == "/api/openrouter/v1/chat/completions":
            return self.proxy_openrouter()
        if path == "/api/config/claude":
            if not self.is_admin():
                return self.send_json(403, {"error": "🔐 សម្រាប់ម្ចាស់តែប៉ុណ្ណោះ (/admin)"})
            return self.set_claude_key()
        if path == "/api/voice":
            return self.voice()
        self.send_json(404, {"error": "រកមិនឃើញ"})

    # ---- 🔊 human voice
    def voice(self):
        try:
            data = json.loads(self.read_body(64 * 1024) or b"{}")
        except Exception:
            return self.send_json(400, {"error": "JSON មិនត្រឹមត្រូវ"})
        text = str(data.get("text") or "").strip()[:3000]
        if not text:
            return self.send_json(400, {"error": "គ្មានអក្សរសម្រាប់អាន"})
        voice = re.sub(r"[^A-Za-z]", "", str(data.get("voice") or "Kore"))[:20] or "Kore"
        gender = "male" if data.get("gender") == "male" else "female"
        style = str(data.get("style") or "Natural, warm and friendly Cambodian (Khmer) speaker")[:200]
        prefer = "edge" if data.get("prefer") == "edge" else "gemini"
        try:
            rate = int(float(data.get("rate") or 0))
        except Exception:
            rate = 0
        if not self.voice_or_deny():
            return
        t0 = time.time()
        try:
            audio, mime, used = make_voice(self.cfg, text, voice, gender, style, rate, prefer)
        except Exception as e:
            print(f"🔇 សំឡេងមិនបាន៖ {e}")
            return self.send_json(502, {"error": f"មិនអាចបង្កើតសំឡេងបាន — {e}"})
        print(f"🔊 {used}  {len(text)} តួអក្សរ  {time.time() - t0:.1f}s")
        self.send_body(200, audio, mime, [("X-Voice-Engine", used)])

    # ---- ✳️ Claude (Anthropic)
    def set_claude_key(self):
        """Save / remove the Claude key from the phone's ⚙️ — stored only in ratha_config.json, never sent back."""
        try:
            key = str(json.loads(self.read_body(4096) or b"{}").get("key", "")).strip()
        except Exception:
            return self.send_json(400, {"error": "JSON មិនត្រឹមត្រូវ"})
        if key and not re.fullmatch(r"[A-Za-z0-9_\-]{20,300}", key):
            return self.send_json(400, {"error": "Claude Key មិនត្រឹមត្រូវ"})
        with LOCK:
            self.cfg["claude_key"] = key
            save_config(self.cfg)
        print("✳️  " + ("បានរក្សាទុក Claude Key" if key else "បានលុប Claude Key"))
        self.send_json(200, {"claude": bool(key)})

    def proxy_claude(self):
        key = (self.cfg.get("claude_key") or "").strip()
        if not key:
            return self.send_json(503, {"type": "error", "error": {"type": "no_key", "message": "មិនទាន់មាន Claude API Key លើកុំព្យូទ័រ"}})
        if not self.turn_or_deny():
            return
        try:
            body = self.read_body(16 * 1024 * 1024)
        except ValueError:
            return self.send_json(413, {"type": "error", "error": {"type": "too_large", "message": "too large"}})
        body = with_identity_claude(self.cfg, body)                  # 🇰🇭 Ratha / Bopha identity, added on the PC
        headers = {"Content-Type": "application/json", "x-api-key": key, "Connection": "keep-alive",
                   "anthropic-version": self.headers.get("anthropic-version") or "2023-06-01",
                   "Accept": self.headers.get("Accept") or "application/json"}
        try:
            conn, resp = upstream_request("POST", "/v1/messages", body, headers, upstream=CLAUDE_UPSTREAM)
        except Exception as e:
            return self.send_json(502, {"type": "error", "error": {"type": "network", "message": f"កុំព្យូទ័រមិនអាចភ្ជាប់ Anthropic បាន៖ {e}"}})
        if resp.status >= 400:
            raw = resp.read()
            upstream_release(conn, resp)
            return self.send_body(resp.status, raw, resp.getheader("Content-Type", "application/json"))
        # stream (SSE) to the phone as it arrives — same path as Gemini, so voice can start early
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.getheader("Content-Type", "text/event-stream"))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.sec_headers()
        self.end_headers()
        ok = False
        try:
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
            ok = True
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            if ok:
                upstream_release(conn, resp)
            else:
                conn.close()
        self.close_connection = True

    def proxy_openrouter(self):
        """🔀 OpenRouter with the key from OPENROUTER_API_KEY (never sent to the phone)"""
        key = (self.cfg.get("openrouter_key") or "").strip()
        if not key:
            return self.send_json(503, {"error": {"code": 503, "message": "មិនទាន់មាន OpenRouter API Key លើ Server"}})
        if not self.turn_or_deny():
            return
        try:
            body = self.read_body(16 * 1024 * 1024)
        except ValueError:
            return self.send_json(413, {"error": {"code": 413, "message": "too large"}})
        body = with_identity_openai(self.cfg, body)                  # 🇰🇭 identity
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key, "Connection": "keep-alive",
                   "X-Title": "Ratha AI", "Accept": self.headers.get("Accept") or "application/json"}
        try:
            conn, resp = upstream_request("POST", "/v1/chat/completions", body, headers, upstream=OPENROUTER_UPSTREAM)
        except Exception as e:
            return self.send_json(502, {"error": {"code": 502, "message": f"Server មិនអាចភ្ជាប់ OpenRouter បាន៖ {e}"}})
        raw = resp.read()
        upstream_release(conn, resp)
        self.send_body(resp.status, raw, resp.getheader("Content-Type", "application/json"))

    def serve_public(self, path):
        if path == "/privacy":
            path = "/privacy.html"
        if path == "/.well-known/assetlinks.json":          # 🤖 Play Store (TWA) — proves the app owns this domain
            raw = (os.environ.get("ASSETLINKS_JSON") or "").strip()
            fp = os.path.join(HERE, "assetlinks.json")
            if not raw and os.path.isfile(fp):
                with open(fp, "r", encoding="utf-8") as f:
                    raw = f.read()
            if not raw:
                return self.send_json(404, {"error": "assetlinks.json មិនទាន់មាន"})
            return self.send_body(200, raw.encode("utf-8"), "application/json")
        name, ctype = STATIC[path]
        fp = os.path.join(HERE, name)
        if not os.path.isfile(fp):
            return self.send_json(404, {"error": "រកមិនឃើញ"})
        with open(fp, "rb") as f:
            data = f.read()
        extra = [("Service-Worker-Allowed", "/")] if path == "/sw.js" else []
        self.send_body(200, data, ctype, extra)

    def do_DELETE(self):
        path = urllib.parse.urlsplit(self.path).path
        if not self.is_admin():
            return self.send_json(403, {"error": "🔐 សម្រាប់ម្ចាស់តែប៉ុណ្ណោះ (/admin)"})
        m = re.fullmatch(r"/api/avatars/(female|male)/(greet|idle|talking)", path)
        if not m:
            return self.send_json(404, {"error": "រកមិនឃើញ"})
        for fp in avatar_files(m.group(1), m.group(2)):
            try:
                os.remove(fp)
            except OSError:
                pass
        print(f"🎬 លុបវីដេអូ {m.group(1)}/{m.group(2)}")
        self.send_json(200, avatar_list())

    # ---- 🎬 character videos
    def upload_avatar(self, path):
        m = re.fullmatch(r"/api/avatars/(female|male)/(greet|idle|talking)", path)
        if not m:
            return self.send_json(404, {"error": "រកមិនឃើញ"})
        gender, clip = m.groups()
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return self.send_json(400, {"error": "គ្មានឯកសារ"})
        if n > AVATAR_MAX:
            self.close_connection = True
            return self.send_json(413, {"error": f"វីដេអូធំពេក — អតិបរមា {AVATAR_MAX // (1024 * 1024)} MB"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        name = urllib.parse.unquote(self.headers.get("X-Filename") or "")
        ext = AVATAR_EXT.get(ctype) or (name.rsplit(".", 1)[-1].lower() if "." in name else "")
        if ext not in AVATAR_MIME:
            self.close_connection = True
            return self.send_json(415, {"error": "សូមប្រើវីដេអូ .mp4 (ល្អបំផុត) .webm ឬ .mov"})
        os.makedirs(AVATAR_DIR, exist_ok=True)
        tmp = os.path.join(AVATAR_DIR, f".{gender}_{clip}.upload")
        left = n
        try:
            with open(tmp, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(1024 * 1024, left))
                    if not chunk:
                        raise IOError("upload cut")
                    f.write(chunk)
                    left -= len(chunk)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self.send_json(400, {"error": "Upload មិនពេញលេញ — សូមសាកម្តងទៀត"})
        for old in avatar_files(gender, clip):
            try:
                os.remove(old)
            except OSError:
                pass
        os.replace(tmp, os.path.join(AVATAR_DIR, f"{gender}_{clip}.{ext}"))
        print(f"🎬 បានរក្សាទុកវីដេអូ {gender}/{clip} ({n // 1024} KB)")
        self.send_json(200, avatar_list())

    def serve_avatar(self, path):
        m = re.fullmatch(r"/avatars/(female|male)_(greet|idle|talking)\.(mp4|webm|mov|m4v)", path)
        fp = os.path.join(AVATAR_DIR, f"{m.group(1)}_{m.group(2)}.{m.group(3)}") if m else ""
        if not fp or not os.path.isfile(fp):
            return self.send_json(404, {"error": "រកមិនឃើញ"})
        size = os.path.getsize(fp)
        start, end = 0, size - 1
        rng = re.fullmatch(r"bytes=(\d*)-(\d*)", (self.headers.get("Range") or "").strip())
        if rng and (rng.group(1) or rng.group(2)):            # phones ask for pieces of the video
            if rng.group(1):
                start = int(rng.group(1))
                end = min(int(rng.group(2)), size - 1) if rng.group(2) else size - 1
            else:
                start = max(0, size - int(rng.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", AVATAR_MIME[m.group(3)])
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, max-age=86400")
        self.sec_headers()
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(fp, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---- pages / endpoints
    def serve_index(self):
        fp = os.path.join(HERE, "index.html")
        if not os.path.isfile(fp):
            return self.send_body(500, "រកមិនឃើញ index.html — ដាក់វានៅក្នុង Folder ជាមួយ ratha_server.py".encode("utf-8"), "text/plain; charset=utf-8")
        with open(fp, "r", encoding="utf-8") as f:
            html = f.read()
        info = self.remote_info()
        inject = "<script>window.RATHA_REMOTE=" + json.dumps(info) + ";</script>\n"
        html = html.replace("<head>", "<head>\n" + inject, 1)
        extra = []
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", self.cookie(DEV_COOKIE) or ""):
            extra.append(("Set-Cookie", f"{DEV_COOKIE}={secrets.token_urlsafe(18)}; Path=/; Max-Age={365 * 86400}; HttpOnly; SameSite=Lax"
                          + ("; Secure" if self.is_https() else "")))
        self.send_body(200, html.encode("utf-8"), "text/html; charset=utf-8", extra)

    def remote_info(self):
        """what the app may use — true/false only, NEVER the keys"""
        info = {"gemini": bool(self.cfg.get("gemini_key")), "live": bool(self.cfg.get("gemini_key")), "claude": bool(self.cfg.get("claude_key")),
                "openrouter": bool(self.cfg.get("openrouter_key")),
                "voice": bool(self.cfg.get("gemini_key")) or edge_tts is not None, "edge": edge_tts is not None,
                "admin": self.is_admin(), "open": self.open_mode(), "limit": limits(self.cfg)["device"], "cloud": CLOUD}
        with MODELS_LOCK:                                    # 🔄 latest model names (never the keys)
            info["models"] = {k: MODELS[k][:8] for k in ("gemini_chat", "gemini_live", "claude")}
        return info

    def login(self):
        ip = self.client_ip()
        blocked = login_blocked(ip)
        if blocked == "global":
            return self.send_json(429, {"error": "🔒 ចាក់សោ — មានការវាយ PIN ខុសច្រើនពេក។ សូមបិទបើក Server លើកុំព្យូទ័រឡើងវិញ។"})
        if blocked:
            return self.send_json(429, {"error": f"🔒 វាយខុសច្រើនដង — សូមរង់ចាំ {blocked // 60 + 1} នាទី"})
        try:
            pin = str(json.loads(self.read_body(1024) or b"{}").get("pin", ""))
        except Exception:
            pin = ""
        good = bool(re.fullmatch(r"\d{4}", pin)) and hmac.compare_digest(hash_pin(pin, self.cfg["pin_salt"]), self.cfg["pin_hash"])
        if not good:
            time.sleep(0.8)
            left = record_fail(ip)
            return self.send_json(401, {"error": f"PIN មិនត្រឹមត្រូវ — នៅសល់ {left} ដង" if left else "🔒 វាយខុសច្រើនដង — សូមរង់ចាំ ១៥ នាទី"})
        with LOCK:
            fails_ip.pop(ip, None)
        tok = new_session(self.cfg)
        cookie = f"{COOKIE}={tok}; Path=/; Max-Age={SESSION_DAYS * 86400}; HttpOnly; SameSite=Strict" + ("; Secure" if self.is_https() else "")
        print(f"✅ ចូលប្រើដោយជោគជ័យពី {ip}")
        self.send_json(200, {"ok": True}, [("Set-Cookie", cookie)])

    def proxy_gemini(self):
        key = (self.cfg.get("gemini_key") or "").strip()
        if not key:
            return self.send_json(503, {"error": {"code": 503, "message": "មិនទាន់មាន Gemini API Key លើកុំព្យូទ័រ — រត់ python ratha_server.py --setup"}})
        parts = urllib.parse.urlsplit(self.path)
        sub = parts.path[len("/api/gemini"):]
        if not re.fullmatch(r"/v1(beta|alpha)?/[A-Za-z0-9._:/-]+", sub):
            return self.send_json(400, {"error": {"code": 400, "message": "bad path"}})
        query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k != "key"]
        path = sub + ("?" + urllib.parse.urlencode(query) if query else "")
        if self.command == "POST":                          # 🛡️ answers count as messages; speech-to-text / voice count as voice
            kind = (self.headers.get("X-Ratha-Kind") or "").lower()
            if "interactions" in sub or kind in ("dictation", "voice"):
                if not self.voice_or_deny():
                    return
            elif re.search(r":(stream)?[gG]enerateContent$", sub) and not self.turn_or_deny():
                return
        try:
            body = self.read_body(8 * 1024 * 1024) if self.command == "POST" else None
        except ValueError:
            return self.send_json(413, {"error": {"code": 413, "message": "too large"}})
        if body and re.search(r":(stream)?[gG]enerateContent$", sub) and (self.headers.get("X-Ratha-Kind") or "").lower() not in ("dictation", "voice"):
            body = with_identity_gemini(self.cfg, body)          # 🇰🇭 Ratha / Bopha identity, added on the PC
        headers = {"Content-Type": "application/json", "x-goog-api-key": key, "Connection": "keep-alive"}
        try:
            conn, resp = upstream_request(self.command, path, body, headers)
        except Exception as e:
            return self.send_json(502, {"error": {"code": 502, "message": f"កុំព្យូទ័រមិនអាចភ្ជាប់ Google បាន៖ {e}"}})
        if resp.status >= 400:
            raw = resp.read()
            upstream_release(conn, resp)
            return self.send_body(resp.status, raw, resp.getheader("Content-Type", "application/json"))
        # stream (SSE / audio) straight to the phone, chunk by chunk — the first words arrive immediately
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.getheader("Content-Type", "application/json"))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.sec_headers()
        self.end_headers()
        ok = False
        try:
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
            ok = True
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            if ok:
                upstream_release(conn, resp)
            else:
                conn.close()
        self.close_connection = True

    def live(self):
        """WebSocket: phone ⇄ PC ⇄ Gemini Live. Real-time voice both ways, barge-in handled by Gemini."""
        if self.headers.get("Upgrade", "").lower() != "websocket" or not self.headers.get("Sec-WebSocket-Key"):
            return self.send_json(400, {"error": "WebSocket only"})
        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        if origin and urllib.parse.urlsplit(origin).netloc != host:
            # 🌐 APK / other origin (CORS "*"): allowed, but always as a normal user (counted, never admin)
            self._no_admin = True
        key = (self.cfg.get("gemini_key") or "").strip()
        if not key:
            return self.send_json(503, {"error": "មិនទាន់មាន Gemini API Key លើកុំព្យូទ័រ"})
        accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + WS_GUID).encode()).digest()).decode()
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        self.wfile.flush()
        self.close_connection = True
        phone = WSConn(self.connection, self.rfile, mask=False)
        ip = self.client_ip()
        if not self.is_admin():
            ok, left, why = use_turn(self.cfg, self.device_id(), ip, "live-" + secrets.token_hex(6))
            if not ok:
                print(f"🛡️  បដិសេធ Live ({ip}): {why}")
                return phone.close(struct.pack(">H", 1008) + f"{LIMIT_MARK} {why}".encode("utf-8")[:118])
        api = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("v", ["v1beta"])[0]
        api = api if api in ("v1beta", "v1alpha") else "v1beta"
        upstream = LIVE_UPSTREAM.replace(".v1beta.", f".{api}.")
        try:
            google = ws_connect(upstream + "?key=" + urllib.parse.quote(key))
        except Exception as e:
            print("❌ Live:", e)
            reason = str(e).encode("utf-8")[:120]
            return phone.close(struct.pack(">H", 1011) + reason)
        print(f"🎙️  Live ចាប់ផ្តើម ({ip}, {api})")
        try:                                                     # 🇰🇭 identity into the Live setup message
            fin, op, data = phone.recv()
            if op in (1, 2) and b'"setup"' in data:
                data = with_identity_gemini(self.cfg, data)
            if op == 8:
                google.close(data)
                return
            google.send(op if op in (1, 2) else 1, data, fin)
        except Exception:
            google.close()
            return
        t = threading.Thread(target=ws_relay, args=(google, phone, "Google"), daemon=True)
        t.start()
        ws_relay(phone, google, "phone")
        t.join(5)
        print(f"🎙️  Live បញ្ចប់ ({ip})")

    def log_message(self, fmt, *args):
        pass


# ---------------------------------------------------------------- Cloudflare Tunnel
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"


def find_cloudflared():
    local = os.path.join(HERE, "cloudflared.exe" if os.name == "nt" else "cloudflared")
    if os.path.isfile(local):
        return local
    found = shutil.which("cloudflared")
    if found:
        return found
    if os.name != "nt":
        print("⚠️ រកមិនឃើញ cloudflared — សូមដំឡើងពី https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/")
        return None
    print("⬇️  កំពុងទាញយក cloudflared.exe (ធ្វើតែម្តង ~60MB)...")
    try:
        urllib.request.urlretrieve(CLOUDFLARED_URL, local + ".part")
        os.replace(local + ".part", local)
        return local
    except Exception as e:
        print("❌ ទាញយក cloudflared មិនបាន៖", e)
        return None


def show_url(url):
    with open(URL_FILE, "w", encoding="utf-8") as f:
        f.write(url + "\n")
    print("\n" + "=" * 62)
    print("  🌍 Link សម្រាប់ទូរស័ព្ទ (HTTPS — ប្រើបានគ្រប់ទីកន្លែង):")
    print("     " + url)
    print("=" * 62)
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
        print("  📷 ស្កេន QR នេះដោយកាមេរ៉ាទូរស័ព្ទ ឬបើក Link ខាងលើក្នុង Chrome")
    except Exception:
        pass
    print("  ℹ️  Link នេះប្តូររាល់ពេលបិទបើក Server ថ្មី (បានរក្សាទុកក្នុង remote_url.txt)\n")


def start_tunnel(port):
    exe = find_cloudflared()
    if not exe:
        return None
    print("🔗 កំពុងបើក Cloudflare Tunnel...")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://localhost:{port}"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)

    def reader():
        shown = False
        for line in proc.stdout:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m and not shown:
                shown = True
                show_url(m.group(0))
        print("⚠️ Cloudflare Tunnel បានបិទ — ទូរស័ព្ទភ្ជាប់ពីឆ្ងាយលែងបាន (បិទបើក Server ឡើងវិញ)")

    threading.Thread(target=reader, daemon=True).start()
    return proc


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "IP-កុំព្យូទ័រ"


def main():
    cfg = load_config()
    setup(cfg, force="--setup" in sys.argv)
    Handler.cfg = cfg
    if "open_mode" not in cfg:
        cfg["open_mode"] = True                              # testers open the link without PIN (rate-limited)
        cfg.setdefault("limits", {"per_device": 50, "per_ip": 150, "per_day_total": 1500, "voice_per_device": 1500})
        save_config(cfg)
    if "--private" in sys.argv:
        cfg["open_mode"] = False
        save_config(cfg)
    if "--open" in sys.argv:
        cfg["open_mode"] = True
        save_config(cfg)
    usage_load()
    load_models_cache()
    threading.Thread(target=models_loop, args=(cfg,), daemon=True).start()
    if not os.path.isfile(os.path.join(HERE, "index.html")):
        print("⚠️ រកមិនឃើញ index.html — សូមដាក់វានៅក្នុង Folder ជាមួយ ratha_server.py")
    try:
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f"❌ Port {PORT} កំពុងប្រើរួចហើយ — Server ប្រហែលបើករួចហើយ ឬកម្មវិធីផ្សេងកំពុងប្រើ Port នេះ")
        return
    srv.daemon_threads = True
    if CLOUD:
        url = (os.environ.get("RENDER_EXTERNAL_URL") or
               ("https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"] if os.environ.get("RAILWAY_PUBLIC_DOMAIN") else "") or
               os.environ.get("RATHA_PUBLIC_URL") or f"http://0.0.0.0:{PORT}")
        L = limits(cfg)
        print("=" * 62)
        print("  ☁️  រដ្ឋា & បុប្ផា AI — Cloud Server (ដើរ 24/7)")
        print(f"  🌐 Link៖             {url}")
        print(f"  🔌 Port៖             {PORT}  (ពី Environment PORT)")
        for field, names in ENV_KEYS.items():
            src = ("Environment " + ENV_FROM[field]) if field in ENV_FROM else "ratha_config.json"
            print(f"  🔑 {names[0]:<20}{'✅ ' + src if cfg.get(field) else '— គ្មាន'}")
        print(f"  🔐 Admin (/admin)៖    {'✅ ADMIN_PIN' if cfg.get('pin_hash') else '— បិទ (គ្មាន ADMIN_PIN)'}")
        print(f"  👥 Mode៖             {'Open · ' + str(L['device']) + ' សារ/ឧបករណ៍/ថ្ងៃ' if cfg.get('open_mode', True) is not False else 'Private (PIN)'}")
        print(f"  🔊 Edge-TTS៖          {'✅' if edge_tts else '⚠️ គ្មាន (requirements.txt)'}")
        print(f"  💾 Data៖             {DATA_DIR}")
        print("=" * 62, flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    if os.name == "nt":                      # keep the PC awake while the server is running
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
        except Exception:
            pass
    print("=" * 62)
    print("  🤖 រដ្ឋា & បុប្ផា AI — Remote Server")
    print(f"  💻 កុំព្យូទ័រ៖        http://127.0.0.1:{PORT}")
    print(f"  📶 Wi-Fi ផ្ទះ៖        http://{lan_ip()}:{PORT}  (🎤 មិនដើរតាម http — ប្រើ Link HTTPS)")
    print("  🎙️  Live Voice៖       wss://…/api/live  (Gemini Live API — និយាយផ្ទាល់)")
    print(f"  🔊 សំឡេងឆ្លើយ៖       Gemini Live{' → Edge-TTS ស្រីមុំ/ពិសិដ្ឋ (៣ ដង)' if edge_tts else ' — ⚠️ គ្មាន Edge-TTS បម្រុង (python -m pip install edge-tts)'} → Gemini Flash TTS")
    print(f"  ✨ Gemini Key៖        {'✅ នៅលើកុំព្យូទ័រ' if cfg.get('gemini_key') else '— គ្មាន (ទូរស័ព្ទត្រូវបញ្ចូល Key ខ្លួនឯង)'}")
    print(f"  ✳️  Claude Key៖        {'✅ នៅលើកុំព្យូទ័រ (ឆ្លាស់វេនជាមួយ Gemini)' if cfg.get('claude_key') else '— គ្មាន (ប្រើ Gemini តែឯង)'}")
    L = limits(cfg)
    if cfg.get("open_mode", True) is not False:
        print(f"  👥 Open mode៖         អ្នកតេស្តបើក Link ប្រើភ្លាម (គ្មាន PIN) · {L['device']} សារ/ឧបករណ៍/ថ្ងៃ · {L['total']} សារសរុប/ថ្ងៃ")
        print("  🔐 ម្ចាស់ (Admin)៖     បើក Link + /admin ហើយវាយ PIN  (ឬបើកលើកុំព្យូទ័រនេះផ្ទាល់)")
        print("  🔒 បិទ Open mode៖     python ratha_server.py --private --tunnel")
    else:
        print("  🔐 PIN៖               ✅ ត្រូវវាយ PIN (Private mode) · បើកឱ្យអ្នកតេស្ត៖ --open")
    print("  ⏹  បិទ Server៖       ចុច Ctrl+C ឬបិទផ្ទាំងនេះ")
    print("=" * 62)
    tunnel = start_tunnel(PORT) if "--tunnel" in sys.argv else None
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if tunnel:
            tunnel.terminate()
        print("\n👋 បានបិទ Server")


if __name__ == "__main__":
    main()
