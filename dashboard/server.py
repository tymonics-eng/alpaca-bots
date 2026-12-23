#!/usr/bin/env python3
"""Day bot dashboard. Runs on this computer only: python3 dashboard/server.py, then http://localhost:8787
Shows what the bot did and edits its risk settings. Saving commits day_bot_config.json to GitHub, where the next
trade run reads it. It cannot place, change or cancel orders.
It works in its own clone (~/alpaca-bot/.dashboard-repo), so your working copy is never touched.
Figures come from bot_logs_day/state.json, written after each bot run. With paper keys in ~/alpaca-bot/day.env
(APCA_API_KEY_ID=..., APCA_API_SECRET_KEY=...) they are read live from Alpaca instead."""
import csv, io, json, os, re, secrets, subprocess, sys, threading, time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
BOT_HOME = HERE.parent.parent
REMOTE = os.environ.get("DASH_REMOTE", "https://github.com/tymonics-eng/alpaca-bots.git")
CLONE = Path(os.environ.get("DASH_CLONE", BOT_HOME / ".dashboard-repo"))
PORT = int(os.environ.get("DASH_PORT", 8787))
CONFIG = "day_bot_config.json"
ET = ZoneInfo("America/New_York")
TOKEN = secrets.token_urlsafe(24)
LOCK = threading.Lock()
_last_sync = 0.0
_live = {"at": 0.0, "state": None, "error": None}

# key: (kind, lowest, highest). Only these can be changed from the page.
FIELDS = {
    "trading_enabled": ("bool", None, None),
    "max_loss_per_trade_usd": ("num", 0.10, 100), "max_daily_loss_usd": ("num", 0.10, 300),
    "max_trades_per_day": ("int", 1, 10), "max_position_pct": ("num", 10, 100), "cash_buffer_pct": ("num", 2, 90),
    "target_r": ("num", 1, 5), "min_risk_pct": ("num", 0.1, 5), "max_chase_r": ("num", 0, 2),
    "min_price": ("num", 1, 500), "max_price": ("num", 1, 1000),
    "no_entries_after": ("time", "10:00", "15:30"), "blocked": ("tickers", None, None),
}

def validate(new):
    """Returns (clean values, {field: problem})."""
    ok, bad = {}, {}
    for k, v in new.items():
        if k not in FIELDS: bad[k] = "cannot be changed here"; continue
        kind, lo, hi = FIELDS[k]
        if kind == "bool":
            if isinstance(v, bool): ok[k] = v
            else: bad[k] = "must be on or off"
        elif kind in ("num", "int"):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v: bad[k] = "enter a number"
            elif not lo <= v <= hi: bad[k] = f"must be between {lo:g} and {hi:g}"
            elif kind == "int" and v != int(v): bad[k] = "must be a whole number"
            else: ok[k] = int(v) if kind == "int" else round(v, 2)
        elif kind == "time":
            if not isinstance(v, str) or not re.fullmatch(r"\d\d:[0-5]\d", v): bad[k] = "enter a time like 15:30"
            elif not lo <= v <= hi: bad[k] = f"must be between {lo} and {hi}"
            else: ok[k] = v
        else:
            v = v if isinstance(v, list) else None
            if v is None or len(v) > 200 or not all(isinstance(s, str) and re.fullmatch(r"[A-Z]{1,5}", s) for s in v): bad[k] = "use tickers of 1 to 5 letters"
            else: ok[k] = list(dict.fromkeys(v))
    return ok, bad

def cross_check(cfg):
    bad = {}
    if cfg["max_daily_loss_usd"] < cfg["max_loss_per_trade_usd"]: bad["max_daily_loss_usd"] = "must be at least the loss limit per trade"
    if cfg["max_price"] <= cfg["min_price"]: bad["max_price"] = "must be above the lowest price"
    return bad

def rewrite(text, changes):
    """Change single values in the config file and leave its layout alone."""
    want = {**json.loads(text), **changes}
    for k, v in changes.items():
        pat = rf'("{k}"\s*:\s*)(\[[^\]]*\]|"[^"]*"|[^,\n}}]+)'
        if re.search(pat, text): text = re.sub(pat, lambda m: m[1] + json.dumps(v), text, count=1)
        else: text = text.replace("{", f'{{\n  "{k}": {json.dumps(v)},', 1)
    if json.loads(text) != want: raise ValueError("config rewrite did not match")
    return text

# ------------------------------------------------------------------ git
def git(*a, cwd=None):
    r = subprocess.run(["git", *a], cwd=cwd or CLONE, capture_output=True, text=True, timeout=60, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode: raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1][:300] if (r.stderr or r.stdout).strip() else "git failed")
    return r.stdout

def sync(force=False):
    global _last_sync
    if not (CLONE / ".git").exists():
        CLONE.parent.mkdir(parents=True, exist_ok=True); git("clone", "-q", REMOTE, str(CLONE), cwd=CLONE.parent)
    elif force or time.time() - _last_sync > 20:
        git("fetch", "-q", "origin", "main"); git("reset", "-q", "--hard", "origin/main")
    _last_sync = time.time()

def save(changes):
    with LOCK:
        for attempt in range(3):          # a bot run may push its logs between our fetch and our push
            sync(force=True)
            f = CLONE / CONFIG; text = f.read_text(); cfg = json.loads(text)
            changes = {k: v for k, v in changes.items() if cfg.get(k, True if k == "trading_enabled" else None) != v}
            if not changes: return {"ok": True, "changed": []}
            bad = cross_check({**cfg, **changes})
            if bad: return {"ok": False, "errors": bad}
            f.write_text(rewrite(text, changes))
            lines = "\n".join(f"{k}: {json.dumps(cfg.get(k))} -> {json.dumps(v)}" for k, v in changes.items())
            git("add", CONFIG); git("commit", "-q", "-m", "Day bot settings changed from the dashboard\n\n" + lines)
            try: git("push", "-q", "origin", "HEAD:main"); return {"ok": True, "changed": sorted(changes)}
            except RuntimeError as e:
                err = e; git("reset", "-q", "--hard", "origin/main")
        raise RuntimeError(f"GitHub did not accept the change: {err}")

# ------------------------------------------------------------------ reading
def round_trips(fills, orders):
    """Pair buys with sells per symbol. orders = rows of trades.csv, for the planned stop and target."""
    open_, done = {}, []
    for f in sorted(fills, key=lambda f: f["t"]):
        s = f["symbol"]
        if f["side"] == "buy":
            o = open_.setdefault(s, {"symbol": s, "opened": f["t"], "qty": 0.0, "cost": 0.0, "sold": 0.0, "got": 0.0})
            o["qty"] += f["qty"]; o["cost"] += f["qty"] * f["price"]
        elif s in open_:
            o = open_[s]; o["sold"] += f["qty"]; o["got"] += f["qty"] * f["price"]; o["closed"] = f["t"]
            if o["sold"] >= o["qty"] - 1e-9: done.append(open_.pop(s))
    out = []
    for o in done + list(open_.values()):
        plan = next((r for r in orders if r["side"] == "buy" and r["symbol"] == o["symbol"] and r["time_utc"][:10] == o["opened"][:10]), {})
        num = lambda k: float(plan[k]) if plan.get(k) else None
        entry = o["cost"] / o["qty"]; stop, target = num("stop"), num("target")
        t = {"symbol": o["symbol"], "qty": o["qty"], "opened": o["opened"], "entry": round(entry, 4), "stop": stop, "target": target}
        if "closed" in o and o["sold"] >= o["qty"] - 1e-9:
            x = o["got"] / o["sold"]; by_bot = any(r["side"] == "sell" and r["symbol"] == o["symbol"] and o["opened"][:19] < r["time_utc"][:19]
                                                   and r["time_utc"][:10] <= o["closed"][:10] for r in orders)
            how = "Closed at end of day" if by_bot else "Stop hit" if stop and x <= stop + .005 else "Target hit" if target and x >= target - .005 else "Sold"
            t.update(closed=o["closed"], exit=round(x, 4), pl=round(o["got"] - o["cost"], 2), how=how)
        out.append(t)
    return sorted(out, key=lambda t: t["opened"], reverse=True)

def live_state():
    """Straight from Alpaca, only if the user put keys in day.env. Read-only calls."""
    env = BOT_HOME / "day.env"
    if not env.exists(): return None
    if time.time() - _live["at"] > 30:
        _live["at"] = time.time()
        try:
            for k, v in re.findall(r'(?:export )?(APCA_\w+)="?([^"\s]+)"?', env.read_text()): os.environ[k] = v
            sys.path.insert(0, str(HERE.parent)); import day_bot
            _live.update(state=day_bot.build_state(), error=None)
        except Exception as e: _live.update(state=None, error=str(e)[:200])
    return _live["state"]

def overview():
    with LOCK:
        problem = None
        try: sync()
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            if not (CLONE / CONFIG).exists(): raise
            problem = f"Could not reach GitHub, showing the last copy: {e}"
        logs = CLONE / "bot_logs_day"; read = lambda n: (logs / n).read_text() if (logs / n).exists() else ""
        cfg = json.loads((CLONE / CONFIG).read_text()); day_log = read("day.log"); snap = json.loads(read("state.json") or "{}")
        orders = list(csv.DictReader(io.StringIO(read("trades.csv"))))
        runs = {}
        for line in git("log", "-300", "--format=%cI|%s").splitlines():
            when, subj = line.split("|", 1); m = re.match(r"day bot (scan|trade|flatten) (\S+)$", subj)
            if m and m[1] not in runs: runs[m[1]] = {"day": m[2], "at": when}
    live = live_state(); st = live or snap
    trouble = [l[:220] for l in day_log.splitlines() if re.search(r"UTC (CRASH|ERROR|error:)", l)][-5:][::-1]
    settings = {k: cfg.get(k, True if k == "trading_enabled" else None) for k in FIELDS}
    return {"settings": settings, "limits": {k: [lo, hi] for k, (_, lo, hi) in FIELDS.items()}, "runs": runs, "trouble": trouble, "problem": problem,
            "live": bool(live), "live_error": _live["error"], "updated": st.get("updated"), "equity": st.get("equity"), "cash": st.get("cash"),
            "last_equity": st.get("last_equity"), "positions": st.get("positions", []), "equity_by_day": st.get("equity_by_day", []),
            "trades": round_trips(st.get("fills", []), orders)}

# ------------------------------------------------------------------ http
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, kind="application/json"):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", kind + "; charset=utf-8"); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.send_header("X-Frame-Options", "DENY"); self.end_headers(); self.wfile.write(body)
    def local(self):   # refuse other sites that point a name at this address
        return self.headers.get("Host") in (f"localhost:{PORT}", f"127.0.0.1:{PORT}")
    def do_GET(self):
        if not self.local(): return self.send(403, {"error": "local use only"})
        try:
            if self.path == "/": self.send(200, (HERE / "index.html").read_text().replace("__TOKEN__", TOKEN).encode(), "text/html")
            elif self.path == "/api/overview": self.send(200, overview())
            else: self.send(404, {"error": "not found"})
        except Exception as e: self.send(500, {"error": str(e)[:300]})
    def do_POST(self):
        if not self.local() or not secrets.compare_digest(self.headers.get("X-Dash-Token") or "", TOKEN):
            return self.send(403, {"error": "Reload the page and try again."})
        if self.path != "/api/settings": return self.send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0); data = json.loads(self.rfile.read(n)) if 0 < n < 20000 else None
            if not isinstance(data, dict): return self.send(400, {"error": "bad request"})
            ok, bad = validate(data)
            r = {"ok": False, "errors": bad} if bad else save(ok)
            self.send(200 if r["ok"] else 422, r)
        except Exception as e: self.send(500, {"error": str(e)[:300]})

if __name__ == "__main__":
    print(f"Day bot dashboard: http://localhost:{PORT}  (Ctrl+C stops it)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
