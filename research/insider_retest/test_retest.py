import json, tempfile, unittest
from pathlib import Path
from unittest import mock
import numpy as np, pandas as pd
import retest as r

DAYS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2023-01-02", periods=100)]
FILED = DAYS[69]                                   # buy on day 70, sell on day 75
def day(d, p, v=1e6): return {"t": d + "T05:00:00Z", "o": p, "c": p, "v": v}
def minute(d, hm, p): return {"t": pd.Timestamp(f"{d} {hm}", tz="America/New_York").tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"), "o": p}

class Fake:
    """AAA rises 10% from 09:35 to 09:35. DEAD stops trading on day 73 at 5. THIN trades too little."""
    def __init__(self): self.asofs = set()
    def __call__(self, syms, frame, start, end, asof):
        self.asofs.add(asof); out = {}
        if frame == "1Day":
            full = {"SPY": [day(d, 100) for d in DAYS], "AAA": [day(d, 10) for d in DAYS], "DEAD": [day(d, 10 if k < 72 else 5) for k, d in enumerate(DAYS[:74])], "THIN": [day(d, 10, 100) for d in DAYS]}
            return {s: full[s] for s in syms if s in full}
        d = start[:10]
        for s in syms:
            if d == DAYS[70]: out[s] = [minute(d, "09:30", 9), minute(d, "09:36", 100 if s == "SPY" else 10), minute(d, "10:00", 20)]
            elif s != "DEAD": out[s] = [minute(d, "09:30", 9), minute(d, "09:35", 100 if s == "SPY" else 11), minute(d, "10:00", 20)]
        return out

class T(unittest.TestCase):
    def rows(self):
        f = Fake()
        with mock.patch.object(r, "bars", f): x = {q["sym"]: q for q in r.candidates(FILED, ["AAA", "DEAD", "THIN", "GONE"])}
        self.assertEqual(f.asofs, {FILED}); return x
    def test_dates_and_fills(self):
        a = self.rows()["AAA"]; self.assertEqual((a["day"], a["end"]), (DAYS[70], DAYS[75])); self.assertAlmostEqual(a["0935"], .1); self.assertAlmostEqual(a["spy_0935"], 0); self.assertAlmostEqual(a["1000"], 0); self.assertAlmostEqual(a["open"], 0)
    def test_dead_company_counts_as_loss_and_thin_is_skipped(self):
        x = self.rows(); self.assertEqual(set(x), {"AAA", "DEAD"}); self.assertTrue(x["DEAD"]["vanished"]); self.assertAlmostEqual(x["DEAD"]["0935"], -.5); self.assertAlmostEqual(x["DEAD"]["late"], -.5); self.assertFalse(x["AAA"]["vanished"])
    def test_fill_window_and_summer_time(self):
        self.assertTrue(np.isnan(r.fill([minute("2023-07-03", "09:34", 1), minute("2023-07-03", "10:00", 2)], "2023-07-03", 575))); self.assertEqual(r.fill([minute("2023-07-03", "09:59", 3)], "2023-07-03", 575), 3)
    def test_one_open_trade_per_company(self):
        x = self.rows()["AAA"]; again = {**x, "filed": DAYS[71], "day": DAYS[72], "end": DAYS[77]}; later = {**x, "filed": DAYS[75], "day": DAYS[76], "end": DAYS[81]}
        t = r.trades([later, again, x], {d: .02 for d in DAYS}, "0935"); self.assertEqual(list(t.day), [DAYS[70], DAYS[76]]); self.assertAlmostEqual(t.net[0], .1 - .003); self.assertAlmostEqual(t.excess[0], .1 - .003 - .02)
    def test_average_includes_dead_and_uses_only_past_volume(self):
        class P:
            def submit(self, f, *a): v = f(*a); return mock.Mock(result=lambda: v)
        with mock.patch.object(r, "bars", Fake()): b = r.average_stock("2023-04-01", ["AAA", "DEAD", "THIN"], P())
        self.assertAlmostEqual(b[DAYS[70]], -.25)
    def test_refused_symbol_does_not_drop_the_group(self):
        def get(p):
            if "BAD" in p["symbols"]: raise RuntimeError("HTTP 400: invalid symbol: BAD")
            return {"bars": {s: [1] for s in p["symbols"].split(",")}}
        with mock.patch.object(r, "get", get): self.assertEqual(set(r.bars(["A", "BAD", "BRK-B"], "1Day", "", "", "")), {"A", "BRK-B"})
    def test_pages_are_joined(self):
        pages = [{"bars": {"A": [1]}, "next_page_token": "x"}, {"bars": {"A": [2]}}]
        with mock.patch.object(r, "get", lambda p: pages.pop(0)): self.assertEqual(r.bars(["A"], "1Day", "", "", ""), {"A": [1, 2]})
    def test_pass_mark(self):
        s = {"t": 3, "at_double_cost_pct": .1, "vs_spy_pct": .1}; self.assertTrue(r.passes(s)); self.assertFalse(r.passes({**s, "t": 2.95})); self.assertFalse(r.passes(None))
    def test_full_run_saves_results(self):
        x = self.rows()["AAA"]; many = [{**x, "sym": f"S{k}", "filed": "2023-01-02"} for k in range(60)]; avg = {d: .02 for d in DAYS}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(r, "HERE", Path(d)), mock.patch.object(r, "candidates", lambda *a: many), mock.patch.object(r, "average_stock", lambda *a: avg), mock.patch("builtins.print"):
            (Path(d) / "events.csv").write_text("sym,filed\nAAA,2023-01-02\n"); (Path(d) / "universe.txt").write_text("AAA\n"); r.main("full")
            b = json.loads((Path(d) / "results.json").read_text()); self.assertEqual(b["priced"]["0935"], 60); self.assertEqual(b["results"]["0935"]["2022 on"]["trades"], 60)
    def test_no_order_code(self):
        s = open(r.__file__).read(); self.assertNotIn("/v2/orders", s); self.assertNotIn("api.alpaca.markets", s)

if __name__ == "__main__": unittest.main()
