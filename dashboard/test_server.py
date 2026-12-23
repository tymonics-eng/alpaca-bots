"""Offline tests for the dashboard. Run: python3 -m unittest discover -s dashboard"""
import http.client, json, os, subprocess, sys, tempfile, threading, unittest
from pathlib import Path
TMP = tempfile.TemporaryDirectory(); T = Path(TMP.name)
os.environ.update(DASH_REMOTE=str(T / "remote.git"), DASH_CLONE=str(T / "clone"), DASH_PORT="0")
sys.path.insert(0, str(Path(__file__).resolve().parent)); import server as s
s.git = (lambda real: lambda *a, cwd=None: real("-c", "user.name=t", "-c", "user.email=t@t", *a, cwd=cwd))(s.git)

def sh(*a, cwd): subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True)
def setUpModule():
    w = T / "work"; w.mkdir(); sh("init", "-q", "-b", "main", cwd=w)
    (w / s.CONFIG).write_text((s.HERE.parent / s.CONFIG).read_text()); sh("add", ".", cwd=w); sh("commit", "-qm", "x", cwd=w)
    sh("clone", "-q", "--bare", str(w), str(T / "remote.git"), cwd=T)
def tearDownModule(): TMP.cleanup()
def remote(): return json.loads(subprocess.run(["git", "show", f"main:{s.CONFIG}"], cwd=T / "remote.git", capture_output=True, text=True, check=True).stdout)

class Save(unittest.TestCase):
    def test_saves_only_the_change(self):
        before = remote(); self.assertTrue(s.save({"max_loss_per_trade_usd": 0.5, "blocked": ["TQQQ"]})["ok"])
        self.assertEqual(remote(), {**before, "max_loss_per_trade_usd": 0.5, "blocked": ["TQQQ"]})
    def test_conflicting_limits_are_refused(self):
        before = remote(); self.assertIn("max_daily_loss_usd", s.save({"max_daily_loss_usd": 0.1, "max_loss_per_trade_usd": 1})["errors"]); self.assertEqual(remote(), before)
    def test_push_race_keeps_both_changes(self):
        real, raced = s.git, []
        def racing(*a, **k):
            if a[0] == "push" and not raced:
                raced.append(1); o = T / "other"; sh("clone", "-q", str(T / "remote.git"), str(o), cwd=T); (o / "log").write_text("x"); sh("add", ".", cwd=o); sh("commit", "-qm", "bot log", cwd=o); sh("push", "-q", cwd=o)
            return real(*a, **k)
        s.git = racing
        try: self.assertTrue(s.save({"max_trades_per_day": 2})["ok"])
        finally: s.git = real
        self.assertEqual(remote()["max_trades_per_day"], 2); sh("cat-file", "-e", "main:log", cwd=T / "remote.git")

class Rules(unittest.TestCase):
    def test_bad_values(self):
        bad = {"max_loss_per_trade_usd": -1, "max_trades_per_day": 2.5, "target_r": True, "no_entries_after": "15:45", "blocked": ["a b"], "budget": 5, "min_price": None, "trading_enabled": "no", "max_price": float("nan")}
        self.assertEqual(set(s.validate(bad)[1]), set(bad))
    def test_current_config_is_valid(self):
        cfg = json.loads((s.HERE.parent / s.CONFIG).read_text()); self.assertEqual(s.validate({k: cfg[k] for k in s.FIELDS})[1], {}); self.assertEqual(s.cross_check(cfg), {})
    def test_round_trips(self):
        f = lambda t, y, side, q, p: {"t": f"2026-12-{t}Z", "symbol": y, "side": side, "qty": q, "price": p}
        o = lambda t, y, side, st="", tg="": {"time_utc": f"2026-12-{t}+00:00", "symbol": y, "side": side, "stop": st, "target": tg}
        r = s.round_trips([f("18T14:50:05", "EVLV", "buy", 1, 5.94), f("18T14:50:06", "EVLV", "buy", 2, 5.94), f("18T15:14:09", "EVLV", "sell", 3, 6.11),
                           f("17T20:05:07", "CXM", "buy", 3, 5.69), f("17T20:50:54", "CXM", "sell", 3, 5.63), f("21T14:50:05", "STLA", "buy", 6, 3.03), f("21T14:56:34", "STLA", "sell", 6, 2.98), f("23T16:10:05", "PBR", "buy", 1, 16.35)],
                          [o("18T14:50:07", "EVLV", "buy", "5.75", "6.11"), o("17T20:05:07", "CXM", "buy", "5.63", "5.74"), o("17T20:50:55", "CXM", "sell"), o("21T14:50:10", "STLA", "buy", "2.98", "3.06")])
        self.assertEqual([(t["symbol"], t.get("how"), t.get("pl")) for t in r], [("PBR", None, None), ("STLA", "Stop hit", -0.3), ("EVLV", "Target hit", 0.51), ("CXM", "Closed at end of day", -0.18)])

class Http(unittest.TestCase):
    def test_other_sites_cannot_change_settings(self):
        srv = s.ThreadingHTTPServer(("127.0.0.1", 0), s.Handler); s.PORT = srv.server_port; threading.Thread(target=srv.serve_forever, daemon=True).start()
        def go(method, path, headers={}, body=None):
            c = http.client.HTTPConnection("127.0.0.1", s.PORT); c.request(method, path, body, headers); return c.getresponse().status
        before = remote(); b = json.dumps({"max_trades_per_day": 9})
        self.assertEqual(go("POST", "/api/settings", {}, b), 403); self.assertEqual(go("POST", "/api/settings", {"X-Dash-Token": s.TOKEN, "Host": "evil.test"}, b), 403)
        self.assertEqual(go("GET", "/", {"Host": "evil.test"}), 403); self.assertEqual(remote(), before)
        self.assertEqual(go("POST", "/api/settings", {"X-Dash-Token": s.TOKEN}, json.dumps({"target_r": 99})), 422); self.assertEqual(go("GET", "/api/overview"), 200)
        srv.shutdown(); srv.server_close()
if __name__ == "__main__": unittest.main()
