"""Offline tests for day_bot.py rules. Run: python3 -m unittest test_day_bot -v"""
import unittest, unittest.mock
from datetime import datetime, timedelta, date
import day_bot as d

DAY = date(2026, 11, 25)
CFG = dict(d.DEFAULTS)

def bars(spec, day=DAY):
    """spec: list of (HH:MM, o, h, l, c, v) in New York time."""
    out = []
    for hhmm, o, h, l, c, v in spec:
        t = d.at(day, hhmm).astimezone(d.timezone.utc)
        out.append({"t": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "o": o, "h": h, "l": l, "c": c, "v": v})
    return out

RANGE = [("09:30", 10.00, 10.20, 9.90, 10.10, 9000), ("09:35", 10.10, 10.25, 10.00, 10.15, 7000), ("09:40", 10.15, 10.30, 10.05, 10.20, 6000)]

class Session(unittest.TestCase):
    def test_normal_day(self):
        t = d.session_times(DAY, CFG, d.at(DAY, "16:00"))
        self.assertEqual((t["first_entry"].strftime("%H:%M"), t["last_entry"].strftime("%H:%M"), t["flat_by"].strftime("%H:%M")), ("09:45", "15:30", "15:55"))

    def test_early_close(self):
        day = date(2026, 11, 27)
        t = d.session_times(day, CFG, d.at(day, "13:00"))
        self.assertEqual((t["last_entry"].strftime("%H:%M"), t["flat_by"].strftime("%H:%M")), ("12:30", "12:55"))

class Signals(unittest.TestCase):
    def setUp(self): self.t = d.session_times(DAY, CFG, d.at(DAY, "16:00"))

    def test_range_needs_all_three_bars(self):
        self.assertIsNone(d.opening_range(bars(RANGE[:2]), self.t))
        r = d.opening_range(bars(RANGE), self.t)
        self.assertEqual((r["high"], r["low"], round(r["mid"], 3), r["volume"]), (10.30, 9.90, 10.10, 22000))

    def test_waits_for_a_completed_close_above(self):
        b = bars(RANGE + [("09:45", 10.20, 10.40, 10.15, 10.28, 5000), ("09:50", 10.28, 10.45, 10.25, 10.38, 8000)])
        self.assertIsNone(d.find_trigger(b, self.t, d.at(DAY, "09:52")))        # 09:50 bar still forming
        trig = d.find_trigger(b, self.t, d.at(DAY, "09:55"))
        self.assertFalse(trig["expired"]); self.assertEqual((trig["close"], trig["bar_end"].strftime("%H:%M")), (10.38, "09:55"))

    def test_wick_above_is_not_a_trigger(self):
        b = bars(RANGE + [("09:45", 10.20, 10.50, 10.15, 10.29, 5000)])
        self.assertIsNone(d.find_trigger(b, self.t, d.at(DAY, "10:00")))

    def test_breakout_after_cutoff_is_expired(self):
        b = bars(RANGE + [("15:30", 10.2, 10.5, 10.2, 10.4, 5000)])
        self.assertTrue(d.find_trigger(b, self.t, d.at(DAY, "15:40"))["expired"])

class Plan(unittest.TestCase):
    trig = {"close": 10.38, "range": {"high": 10.30, "low": 9.90, "mid": 10.10, "volume": 22000}}

    def test_stop_mid_target_1r(self):
        p, why = d.plan_trade(self.trig, 10.38, CFG)
        self.assertIsNone(why); self.assertEqual((p["stop"], p["risk"], p["target"]), (10.10, 0.28, 10.66))

    def test_sizes_from_the_higher_price(self):
        p, _ = d.plan_trade(self.trig, 10.45, CFG)
        self.assertEqual((p["entry"], p["risk"], p["target"]), (10.45, 0.35, 10.80))

    def test_ran_away(self):
        p, why = d.plan_trade(self.trig, 10.60, CFG)   # 0.22 over the trigger, more than 0.5 x 0.28
        self.assertIsNone(p); self.assertIn("ran away", why)

    def test_below_stop(self):
        p, why = d.plan_trade(self.trig, 10.05, CFG)
        self.assertIsNone(p)

    def test_too_tight(self):
        trig = {"close": 10.31, "range": {"high": 10.30, "low": 10.29, "mid": 10.295, "volume": 1}}
        p, why = d.plan_trade(trig, 10.31, CFG)
        self.assertIsNone(p); self.assertIn("tight", why)

class Size(unittest.TestCase):
    def test_position_cap_binds_small_account(self):
        qty, why = d.size({"entry": 10.00, "risk": 0.30}, CFG, 21.20, 21.20)
        self.assertEqual((qty, why), (1, "position cap"))

    def test_max_loss_binds(self):
        cfg = dict(CFG, budget=1000, max_order_usd=1000)
        qty, why = d.size({"entry": 10.00, "risk": 0.30}, cfg, 1000, 1000)
        self.assertEqual((qty, why), (3, "max loss"))

    def test_unsettled_cash_blocks(self):
        qty, why = d.size({"entry": 10.00, "risk": 0.30}, CFG, 8.00, 21.20)
        self.assertEqual(qty, 0)

    def test_under_min_order(self):
        qty, why = d.size({"entry": 4.00, "risk": 0.30}, dict(CFG, max_loss_per_trade_usd=0.30), 21.20, 21.20)
        self.assertEqual(qty, 1 if 4.0 >= CFG["min_order_usd"] else 0)

class Limits(unittest.TestCase):
    def test_trades(self):
        ok, why = d.day_limits_ok({"trades": 3, "risk": 0}, 0.3, CFG, 21.2, 21.2); self.assertFalse(ok)
    def test_day_risk(self):
        ok, why = d.day_limits_ok({"trades": 1, "risk": 1.0}, 1.01, CFG, 21.2, 21.2); self.assertFalse(ok)
        ok, why = d.day_limits_ok({"trades": 1, "risk": 1.0}, 1.0, CFG, 21.2, 21.2); self.assertTrue(ok)
    def test_equity_drop(self):
        ok, why = d.day_limits_ok({"trades": 1, "risk": 0.3}, 0.3, CFG, 19.2, 21.2); self.assertFalse(ok)

class Exits(unittest.TestCase):
    plan = {"entry": 10.38, "stop": 10.10, "target": 10.66}
    def setUp(self): self.flat = d.at(DAY, "15:55")
    def test_target(self):
        self.assertEqual(d.simulate_exit(bars([("10:00", 10.4, 10.7, 10.3, 10.6, 1)]), self.plan, self.flat), ("target", 10.66))
    def test_stop_first_when_both(self):
        self.assertEqual(d.simulate_exit(bars([("10:00", 10.4, 10.7, 10.0, 10.6, 1)]), self.plan, self.flat)[0], "stop")
    def test_gap_below_stop_fills_worse(self):
        self.assertEqual(d.simulate_exit(bars([("10:00", 10.0, 10.1, 9.9, 10.0, 1)]), self.plan, self.flat), ("stop", 10.0))
    def test_flat_by(self):
        self.assertEqual(d.simulate_exit(bars([("15:55", 10.5, 10.6, 10.4, 10.5, 1)]), self.plan, self.flat), ("flat", 10.5))

class Ids(unittest.TestCase):
    def test_roundtrip(self):
        cid = d.client_id(DAY, "NU", 0.28)
        self.assertLessEqual(len(cid), 48)
        self.assertEqual(d.parse_client_id(cid), ("20261125", "NU", 0.28))
        self.assertIsNone(d.parse_client_id("other-bot-123"))

class Timing(unittest.TestCase):
    def test_checks_right_after_each_bar_close(self):
        n = lambda hhmmss: datetime(2026, 11, 25, *map(int, hhmmss.split(":")), tzinfo=d.ET)
        self.assertEqual(d.next_check(n("09:49:50"), CFG), n("09:50:03"))
        self.assertEqual(d.next_check(n("09:50:03"), CFG), n("09:50:20"))
        self.assertEqual(d.next_check(n("09:50:21"), CFG), n("09:55:03"))
        self.assertEqual(d.next_check(n("09:58:59"), CFG), n("10:00:03"))

class AllIn(unittest.TestCase):
    def test_uses_all_settled_cash(self):
        # The dashboard can change these three, so the test sets its own values.
        cfg = dict(d.load_cfg(str(d.HERE / "day_bot_config.json")), max_loss_per_trade_usd=1.0, cash_buffer_pct=2, max_position_pct=100)
        self.assertEqual(d.size({"entry": 6.90, "risk": 0.12}, cfg, 21.20, 21.20)[0], 3)     # $20.70 of $21.20
        self.assertEqual(d.size({"entry": 20.50, "risk": 0.30}, cfg, 21.20, 21.20)[0], 1)
        self.assertEqual(d.size({"entry": 21.00, "risk": 0.30}, cfg, 21.20, 21.20)[0], 0)          # over the 2% buffer
        self.assertEqual(d.size({"entry": 5.00, "risk": 0.30}, cfg, 21.20, 21.20), (3, "max loss"))  # $1 max loss still holds

class Scanner(unittest.TestCase):
    def _w(self, made):
        import json, tempfile, os
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump({"created_at": made, "as_of": "2026-11-25 close", "hits": [{"symbol": "NU"}, {"symbol": "F"}]}, f); f.close()
        self.addCleanup(os.unlink, f.name); return f.name
    def test_todays_scan_is_used(self):
        syms, note = d.scanner_symbols(self._w("2026-11-27T14:05:00Z"), date(2026, 11, 27))
        self.assertEqual(syms, ["NU", "F"])
    def test_stale_scan_trades_nothing(self):
        syms, note = d.scanner_symbols(self._w("2026-11-26T14:05:00Z"), date(2026, 11, 27))
        self.assertEqual(syms, []); self.assertIn("not today", note)
    def test_missing_scan_trades_nothing(self):
        self.assertEqual(d.scanner_symbols("/nonexistent/watchlist.json", date(2026, 11, 27))[0], [])
    def test_replay_accepts_any_date(self):
        self.assertEqual(d.scanner_symbols(self._w("2026-11-20T14:05:00Z"))[0], ["NU", "F"])

class FakeBroker:
    """Just enough of Alpaca for flatten(): cancelling one bracket leg cancels its pair, and shares stay
    reserved (qty_available 0) for a couple of polls after the cancel, so an early sell is refused (403)."""
    def __init__(self, positions, orders, is_open=True):
        self.pos = {s: {"symbol": s, "qty": str(q), "qty_available": "0" if any(o["symbol"] == s and any(x["status"] in d.OPEN for x in o["legs"]) for o in orders) else str(q)}
                    for s, q in positions.items()}
        self.orders, self.is_open, self.sold, self.release_in = orders, is_open, [], {}
    def __call__(self, method, url, body=None, params=None):
        if url == "/clock": return {"is_open": self.is_open}
        if url == "/orders" and method == "GET":
            if params.get("status") == "open":
                return [o for o in self.orders if o["symbol"] == params["symbols"] and any(x["status"] in d.OPEN for x in o["legs"])]
            return self.orders
        if url.startswith("/orders/") and method == "DELETE":
            oid = url.split("/")[-1]
            for o in self.orders:
                if any(x["id"] == oid for x in o["legs"]):
                    for x in o["legs"]: x["status"] = "canceled"          # OCO: both legs go
                    self.release_in[o["symbol"]] = 2
            return {}
        if url == "/positions": return list(self.pos.values())
        if url.startswith("/positions/"):
            sym = url.split("/")[-1]; p = self.pos.get(sym)
            if method == "GET":
                if p and self.release_in.get(sym) is not None:
                    self.release_in[sym] -= 1
                    if self.release_in[sym] <= 0: p["qty_available"] = p["qty"]
                return p
            if p is None: return None
            if float(p["qty_available"]) < float(p["qty"]): raise RuntimeError("403 insufficient qty available for order")
            self.sold.append(sym); del self.pos[sym]; return {"id": "sell-" + sym}
        raise AssertionError(f"unexpected {method} {url}")

def bracket(day, sym, legs_open=True):
    st = "new" if legs_open else "canceled"
    return {"client_order_id": d.client_id(day, sym, 0.3), "symbol": sym, "side": "buy", "status": "filled",
            "legs": [{"id": sym + "-tp", "symbol": sym, "type": "limit", "status": st},
                     {"id": sym + "-sl", "symbol": sym, "type": "stop", "status": "held" if legs_open else "canceled"}]}

class Flatten(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.p = [unittest.mock.patch.object(d, "log", lambda *a: self.logs.append(" ".join(map(str, a)))),
                  unittest.mock.patch.object(d, "record", lambda row: None),
                  unittest.mock.patch.object(d.time, "sleep", lambda s: None),
                  unittest.mock.patch.object(d, "wait_fill", lambda oid: {"status": "filled", "filled_avg_price": "1.00"})]
        for x in self.p: x.start()
        for x in self.p: self.addCleanup(x.stop)
    def run_with(self, fake, **kw):
        with unittest.mock.patch.object(d, "call", fake): d.flatten(date(2026, 12, 15), True, **kw)

    def test_todays_bracket_is_sold_after_its_legs_release(self):   # the Nov 30 / Dec 1 crash
        fake = FakeBroker({"BW": 2}, [bracket(date(2026, 12, 15), "BW")])
        self.run_with(fake)
        self.assertEqual(fake.sold, ["BW"]); self.assertFalse(any("ERROR" in l for l in self.logs))

    def test_leftovers_from_earlier_days_are_closed(self):          # PAGS and BW, stuck since Nov 30 / Dec 1
        fake = FakeBroker({"PAGS": 1, "BW": 2}, [bracket(date(2026, 11, 30), "PAGS", False), bracket(date(2026, 12, 1), "BW", False)])
        self.run_with(fake)
        self.assertEqual(sorted(fake.sold), ["BW", "PAGS"])

    def test_morning_cleanup_leaves_todays_trade_alone(self):
        fake = FakeBroker({"PAGS": 1, "NU": 3}, [bracket(date(2026, 11, 30), "PAGS", False), bracket(date(2026, 12, 15), "NU")])
        self.run_with(fake, only_older=True)
        self.assertEqual(fake.sold, ["PAGS"]); self.assertIn("NU", fake.pos)

    def test_other_holdings_are_never_touched(self):
        fake = FakeBroker({"QQQ": 1}, [])
        self.run_with(fake)
        self.assertEqual(fake.sold, [])

    def test_no_market_sells_after_the_close(self):
        fake = FakeBroker({"PAGS": 1}, [bracket(date(2026, 11, 30), "PAGS", False)], is_open=False)
        self.run_with(fake)
        self.assertEqual(fake.sold, []); self.assertTrue(any("market closed" in l for l in self.logs))

class Response:
    def __init__(self, text): self.text = text
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self.text.encode()

class Network(unittest.TestCase):
    """Dec 18: a read timeout (TimeoutError, not URLError) escaped call() and ended the trade job."""
    def run_call(self, *replies):
        opened = unittest.mock.Mock(side_effect=list(replies))
        with unittest.mock.patch.object(d, "H", {}), unittest.mock.patch.object(d.time, "sleep", lambda s: None), \
             unittest.mock.patch.object(d.urllib.request, "urlopen", opened):
            return d.call("GET", "/clock"), opened.call_count
    def test_read_timeout_is_retried(self):
        self.assertEqual(self.run_call(TimeoutError("The read operation timed out"), Response('{"is_open": true}')), ({"is_open": True}, 2))
    def test_dropped_connection_is_retried(self):
        self.assertEqual(self.run_call(ConnectionResetError(), d.http.client.IncompleteRead(b""), Response("{}")), ({}, 3))
    def test_lasting_outage_is_a_runtime_error(self):      # the kind the trade loop logs and survives
        with self.assertRaises(RuntimeError): self.run_call(*[TimeoutError()] * 5)

class SendOrder(unittest.TestCase):
    body = {"symbol": "NU", "client_order_id": "dtb-20261223-NU-r30-abc123"}
    def test_order_that_landed_before_the_timeout_is_found(self):
        def fake(method, url, body=None, params=None):
            if method == "POST": raise RuntimeError("422 client_order_id must be unique")
            self.assertEqual(params, {"client_order_id": self.body["client_order_id"]}); return {"id": "o1"}
        with unittest.mock.patch.object(d, "call", fake): self.assertEqual(d.send_order(self.body), {"id": "o1"})
    def test_refused_order_keeps_its_error(self):
        def fake(method, url, body=None, params=None):
            if method == "POST": raise RuntimeError("403 insufficient buying power")
            return None
        with unittest.mock.patch.object(d, "call", fake), self.assertRaisesRegex(RuntimeError, "403"): d.send_order(self.body)

class Pause(unittest.TestCase):
    def test_paused_closes_leftovers_but_never_trades(self):
        now = datetime.now(d.ET); did = []
        times = dict(open=now - timedelta(hours=1), first_entry=now, last_entry=now + timedelta(hours=1), flat_by=now + timedelta(hours=2))
        P = unittest.mock.patch.object
        with P(d, "call", lambda *a, **k: {"is_open": True}), P(d, "close_time", lambda day: now + timedelta(hours=3)), \
             P(d, "session_times", lambda *a: times), P(d, "log", lambda *a: None), \
             P(d, "flatten", lambda *a, **k: did.append(k)), P(d, "step", lambda *a: self.fail("traded while paused")):
            d.trade(dict(CFG, trading_enabled=False), True)
        self.assertEqual(did, [{"only_older": True}])

class State(unittest.TestCase):
    def test_reads_every_page_of_fills(self):
        f = lambda i: {"id": str(i), "transaction_time": "2026-12-16T14:50:07Z", "symbol": "M", "side": "buy", "qty": "1", "price": "17.73"}
        def fake(method, url, body=None, params=None):
            if url == "/account": return {"equity": "19", "cash": "5", "last_equity": "20"}
            if url.endswith("/FILL"): return [f(i) for i in range(100)] if "page_token" not in params else [f(100)]
            if url.endswith("/history"): return {"timestamp": [1795654800], "equity": [21.2]}
            return [{"symbol": "PBR", "qty": "1", "avg_entry_price": "16.35", "current_price": "16.38"}]
        with unittest.mock.patch.object(d, "call", fake): s = d.build_state()
        self.assertEqual((len(s["fills"]), s["equity_by_day"], s["positions"][0]["symbol"]), (101, [["2026-11-25", 21.2]], "PBR"))
    def test_equity_history_reaches_today(self):      # without an end, Alpaca stops one month after the start
        seen = {}
        def fake(method, url, body=None, params=None):
            if url == "/account": return {"equity": "19", "cash": "5"}
            if url.endswith("/history"): seen.update(params)
            return []
        with unittest.mock.patch.object(d, "call", fake): d.build_state()
        end = datetime.fromisoformat(seen["end"].replace("Z", "+00:00"))
        self.assertLess(abs(datetime.now(end.tzinfo) - end), timedelta(minutes=1)); self.assertNotIn("period", seen)
    def test_reporting_failure_never_stops_a_run(self):
        with unittest.mock.patch.object(d, "build_state", side_effect=RuntimeError("503")), unittest.mock.patch.object(d, "log") as l:
            d.save_state(); l.assert_called_once()

if __name__ == "__main__":
    unittest.main()
