#!/usr/bin/env python3
"""Retest of one idea with Alpaca prices: buy after a CEO or CFO buys $100k+ of their own stock, hold 5 trading days.
Read-only: it downloads historical prices and never touches orders or the account.

RULES, committed before any result was seen:
- Signal: unchanged from the first study. events.csv = company and day of every such SEC filing (public data).
- Buy at the first trade from 09:35 to 09:59 New York time on the first trading day after the filing. Sell the same way 5 trading days later.
  No trade in that window on the buy day: skipped. None on the sell day: that day's close.
- A stock that stops trading while held is sold at its last close, so failed and bought-out companies count.
- Only stocks trading $1M+ a day, with prices 60 trading days earlier. One open trade per company. Same assumed costs as before.
- excess = result minus the average of all $1M+ stocks in universe.txt over the same days (open to open), dead companies included.
- Tickers are looked up as of the filing day, so a reused ticker does not bring in the wrong company.
- PASS MARK on filings from 2022: t >= 3, still positive at double cost, better than SPY. The same mark as before.
- These years were already seen in the first study, with other prices. A pass therefore only earns a paper trial, not proof.
Buying at the open, 09:31, 10:00 and one day later is reported for information only and cannot change the verdict.

  retest.py smoke    a few days, prints only how much data was found, no returns
  retest.py full     the test; writes results.json and trades.csv"""
import json, os, sys, threading, time, urllib.error, urllib.parse, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np, pandas as pd

HERE = Path(__file__).resolve().parent; NY = ZoneInfo("America/New_York"); URL = "https://data.alpaca.markets/v2/stocks/bars"
HOLD, SPLIT, PER_MINUTE, FILL_WINDOW = 5, "2022-01-01", 160, 25
ENTRIES = {"open": None, "0931": 571, "0935": 575, "1000": 600}; MAIN = "0935"      # minutes after midnight
lock = threading.Lock(); slot = [0.0]; asked = Counter()

# ---------------------------------------------------------------- data
def quiet_hours():
    """The day bot shares this key and its rate limit, so the test stays out of its hours."""
    n = datetime.now(NY); return n.weekday() >= 5 or not 8 <= n.hour < 17

def get(params, tries=7):
    if not quiet_hours(): sys.exit("Stopped: the trading bots are active 08:00 to 17:00 New York time.")
    req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(params), headers={"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]})
    for k in range(tries):
        with lock: slot[0] = at = max(time.time(), slot[0] + 60 / PER_MINUTE)
        time.sleep(max(0, at - time.time())); asked["requests"] += 1
        try:
            with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500: raise RuntimeError(f"HTTP {e.code}: {e.read()[:200]!r}") from None
        except (OSError, ValueError): pass
        time.sleep(min(60, 3 * 2 ** k))
    raise RuntimeError("Alpaca did not answer")

def bars(syms, frame, start, end, asof):
    """{symbol: [bar, ...]}. A symbol Alpaca refuses is dropped alone, not with its whole group."""
    p = {"symbols": ",".join(s.replace("-", ".") for s in syms), "timeframe": frame, "start": start, "end": end, "asof": asof, "adjustment": "all", "feed": "sip", "limit": 10000}; out = {}
    try:
        while True:
            r = get(p)
            for s, b in (r.get("bars") or {}).items(): out.setdefault(s.replace(".", "-"), []).extend(b)
            if not r.get("next_page_token"): return out
            p["page_token"] = r["next_page_token"]
    except RuntimeError as e:
        if "HTTP 400" not in str(e) or "symbol" not in str(e): raise
        if len(syms) == 1: asked["refused symbols"] += 1; return {}
        m = len(syms) // 2; return {**bars(syms[:m], frame, start, end, asof), **bars(syms[m:], frame, start, end, asof)}

def shift(day, n): return (pd.Timestamp(day) + pd.Timedelta(days=n)).strftime("%Y-%m-%d")

def table(b, days):
    """Open, close and dollars traded, one row per trading day and one column per symbol."""
    at = {d: k for k, d in enumerate(days)}; syms = sorted(b); O, C, V = (np.full((len(days), len(syms)), np.nan) for _ in range(3))
    for j, s in enumerate(syms):
        for x in b[s]:
            k = at.get(x["t"][:10])
            if k is not None and x["o"] > 0 and x["c"] > 0: O[k, j], C[k, j], V[k, j] = x["o"], x["c"], x["c"] * x["v"]
    return syms, O, C, V

def dollars(V, i):
    """Average dollars traded over the 20 days up to row i; needs 15 of them."""
    w = V[max(0, i - 19):i + 1]; n = np.isfinite(w).sum(0)
    return np.where(n >= 15, np.nansum(w, 0) / np.maximum(n, 1), np.nan)

def exit_price(o, c, a, b):
    """Open on day b, else the last close since day a. o and c are one stock's columns."""
    if o[b] > 0: return o[b]
    w = c[a:b]; w = w[np.isfinite(w)]; return w[-1] if len(w) else np.nan

def fill(minutes, day, start):
    """First trade price from `start` (minutes after midnight, New York) within the fill window."""
    for x in minutes:
        t = datetime.fromisoformat(x["t"].replace("Z", "+00:00")).astimezone(NY)
        if t.strftime("%Y-%m-%d") == day and start <= t.hour * 60 + t.minute < start + FILL_WINDOW: return x["o"]
    return np.nan

# ---------------------------------------------------------------- test
def cost(d): return .0005 if d >= 20e6 else .0015 if d >= 5e6 else .004 if d >= 1e6 else np.nan

def candidates(filed, syms):
    """All possible trades for the filings of one day."""
    b = bars(sorted(set(syms) | {"SPY"}), "1Day", shift(filed, -110), shift(filed, 25), filed); days = [x["t"][:10] for x in b.get("SPY", [])]; i = sum(d <= filed for d in days) - 1
    asked["filings"] += len(syms); asked["with daily prices"] += len(set(syms) & set(b))
    if i < 60 or i + 2 + HOLD >= len(days): return []
    names, O, C, V = table(b, days); D = dollars(V, i); a, z = i + 1, i + 1 + HOLD; spy = names.index("SPY")
    ok = [j for j, s in enumerate(names) if s in set(syms) and D[j] >= 1e6 and C[i, j] > 0 and C[i - 60, j] > 0]
    if not ok: return []
    want = [names[j] for j in ok] + ["SPY"]; et = lambda day, hm: datetime.fromisoformat(f"{day}T{hm}:00").replace(tzinfo=NY).isoformat()
    m = [bars(want, "1Min", et(days[k], "09:30"), et(days[k], "10:30"), filed) for k in (a, z)]; out = []
    def result(j, how, a=a, z=z):
        s = names[j]
        if how == "open" or how == "late": buy, sell = O[a, j], exit_price(O[:, j], C[:, j], a, z)
        else:
            buy = fill(m[0].get(s, []), days[a], ENTRIES[how]); sell = fill(m[1].get(s, []), days[z], ENTRIES[how])
            if not sell > 0: sell = C[z, j] if C[z, j] > 0 else exit_price(O[:, j], C[:, j], a, z)
        return sell / buy - 1 if buy > 0 and sell > 0 else np.nan
    for j in ok:
        r = {"sym": names[j], "filed": filed, "day": days[a], "end": days[z], "next_day": days[a + 1], "cost": 2 * cost(D[j]), "dollars": round(D[j]), "vanished": not C[z, j] > 0}
        for how in ENTRIES: r[how] = min(result(j, how), 5); r["spy_" + how] = result(spy, how)
        r["late"] = min(result(j, "late", a + 1, z + 1), 5); r["spy_late"] = result(spy, "late", a + 1, z + 1); out.append(r)
    return out

def average_stock(start, universe, pool):
    """{day: average open-to-open result of all $1M+ stocks bought that day}, for the days of one quarter."""
    end = (pd.Timestamp(start) + pd.DateOffset(months=3)).strftime("%Y-%m-%d"); cal = bars(["SPY"], "1Day", shift(start, -45), shift(end, 15), start)
    days = [x["t"][:10] for x in cal.get("SPY", [])]; jobs = [pool.submit(bars, universe[k:k + 400], "1Day", shift(start, -45), shift(end, 15), start) for k in range(0, len(universe), 400)]
    b = {}; [b.update(j.result()) for j in jobs]; _, O, C, V = table(b, days); out, n = {}, []
    for a, d in enumerate(days):
        if not start <= d < end or a + HOLD >= len(days): continue
        live = (np.nan_to_num(dollars(V, a - 1)) >= 1e6) & (O[a] > 0); g = [exit_price(O[:, j], C[:, j], a, a + HOLD) / O[a, j] - 1 for j in np.flatnonzero(live)]
        g = np.array(g); g = g[np.isfinite(g)]; n.append(len(g))
        if len(g): out[d] = float(np.clip(g, -1, 5).mean())
    print(start, "average of", int(np.mean(n)) if n else 0, "stocks a day", flush=True); return out

def trades(rows, base, how):
    """One open trade per company. The buy day of `late` is one day after the others."""
    out, busy = [], {}
    for r in sorted(rows, key=lambda r: (r["filed"], r["sym"])):
        g = r[how]; avg = base.get(r["next_day"] if how == "late" else r["day"], np.nan)
        if busy.get(r["sym"], "") >= r["day"] or not np.isfinite(g) or not np.isfinite(avg): continue
        busy[r["sym"]] = r["end"]; g -= r["cost"]; out.append({**{k: r[k] for k in ("sym", "filed", "day", "cost", "dollars", "vanished")}, "net": g, "excess": g - avg, "vs_spy": g - r["spy_" + how]})
    return pd.DataFrame(out)

def score(t):
    """Unchanged from the first study: average excess per trade; t resamples whole months, since trades in one month move together."""
    if len(t) < 50: return None
    g = t.groupby(pd.to_datetime(t.day).dt.to_period("M")).excess.agg(["sum", "count"]).values; r = np.random.default_rng(1).integers(0, len(g), (3000, len(g)))
    b = g[r, 0].sum(1) / g[r, 1].sum(1); se = b.std()
    return {"trades": len(t), "vanished": int(t.vanished.sum()), "net_pct": round(100 * t.net.mean(), 2), "excess_pct": round(100 * t.excess.mean(), 2), "at_double_cost_pct": round(100 * (t.excess - t.cost).mean(), 2),
            "vs_spy_pct": round(100 * t.vs_spy.mean(), 2), "median_excess_pct": round(100 * t.excess.median(), 2), "beat_avg_pct": round(100 * (t.excess > 0).mean(), 1), "t": round(t.excess.mean() / se, 2) if se else 0}

def passes(s): return bool(s and s["t"] >= 3 and s["at_double_cost_pct"] > 0 and s["vs_spy_pct"] > 0)

def main(what):
    ev = pd.read_csv(HERE / "events.csv", keep_default_na=False); universe = (HERE / "universe.txt").read_text().split(); by = ev.groupby("filed").sym.apply(list)
    if what == "smoke": by = by[(by.index.str[:7] == "2016-03") | (by.index.str[:7] == "2023-05")]
    with ThreadPoolExecutor(6) as pool:
        rows = []
        for k, r in enumerate(pool.map(lambda x: candidates(*x), by.items()), 1):
            rows += r
            if k % 100 == 0: print(k, "of", len(by), "filing days,", len(rows), "candidates", flush=True)
        starts = ["2016-01-01", "2023-04-01"] if what == "smoke" else [d.strftime("%Y-%m-%d") for d in pd.date_range("2016-01-01", by.index.max(), freq="QS")] + [shift((pd.Timestamp(by.index.max()) + pd.offsets.QuarterBegin(startingMonth=1)).strftime("%Y-%m-%d"), 0)]
        base = {}
        for s in sorted(set(starts)): base.update(average_stock(s, universe, pool))
    print(dict(asked)); found = {h: int(sum(np.isfinite(r[h]) for r in rows)) for h in [*ENTRIES, "late"]}; print(len(rows), "candidates; with a price by entry:", found, "; stopped trading while held:", sum(r["vanished"] for r in rows), "; days with an average:", len(base))
    if what == "smoke": return
    out = {"data": dict(asked), "priced": found, "results": {}}
    for how in [*ENTRIES, "late"]:
        t = trades(rows, base, how); out["results"][how] = {"2016-2021": score(t[t.filed < SPLIT]), "2022 on": score(t[t.filed >= SPLIT])}
        if how == MAIN: t.round(6).to_csv(HERE / "trades.csv", index=False)
        print(how, json.dumps(out["results"][how], indent=1), flush=True)
    out["verdict"] = "passed" if passes(out["results"][MAIN]["2022 on"]) else "failed"; (HERE / "results.json").write_text(json.dumps(out, indent=1)); print("VERDICT:", out["verdict"].upper())

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("smoke", "full"): sys.exit(__doc__)
    main(sys.argv[1])
