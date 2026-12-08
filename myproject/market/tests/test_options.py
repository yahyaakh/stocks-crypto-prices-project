"""Options activity: parsing Yahoo, OCC and FINRA answers, the open-interest logic and the API.
No network: every fetch is replaced."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from market import options

FRIDAY = date(2026, 12, 4)
TRADED_FRI = datetime(2026, 12, 4, 19, 0, tzinfo=timezone.utc)       # 14:00 ET
TRADED_THU = datetime(2026, 12, 3, 19, 0, tzinfo=timezone.utc)
SATURDAY = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
MONDAY_0600_ET = datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc)
MONDAY_0700_ET = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
SPOT = 160.0
UNDERLYING = {"regularMarketPrice": SPOT, "shortName": "Duolingo, Inc.",
              "regularMarketVolume": 2_400_000, "averageDailyVolume3Month": 1_200_000,
              "regularMarketTime": int(datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc).timestamp())}


def contract(kind, expiry, strike, root="DUOL"):
    d = date.fromisoformat(expiry)
    return f"{root}{d:%y%m%d}{kind}{round(strike * 1000):08d}"


def row(kind, expiry, strike, volume, oi, last=1.0, traded=TRADED_FRI):
    return {"contract": contract(kind, expiry, strike), "kind": kind, "expiry": expiry,
            "strike": float(strike), "last": last, "volume": volume, "oi": oi, "iv": None,
            "last_trade": traded}


def chain():
    """Four contracts that traded on Friday, one that last traded Thursday, twelve quiet ones."""
    rows = [
        row("C", "2026-12-11", 175, volume=151, oi=19, last=1.5),     # unusual: new positions
        row("P", "2026-12-11", 150, volume=300, oi=1000, last=2.0),   # busy but below its OI
        row("P", "2026-12-18", 140, volume=120, oi=80, last=3.0),     # unusual: closing trades
        row("C", "2026-12-18", 165, volume=40, oi=500, last=4.0),
        row("C", "2026-12-18", 170, volume=900, oi=10, last=1.0, traded=TRADED_THU),
    ]
    rows += [row("C", "2027-01-15", 100 + 10 * i, volume=0, oi=50 + i, traded=TRADED_THU) for i in range(12)]
    return rows


def occ_from(rows, changes=None):
    """OCC's answer: the same OI as Yahoo, plus `changes` {contract: new OI}."""
    changes = changes or {}
    return {(options._root(r["contract"]), r["expiry"], r["strike"], r["kind"]): changes.get(r["contract"], r["oi"])
            for r in rows}


AFTER_FRIDAY = {contract("C", "2026-12-11", 175): 147, contract("P", "2026-12-11", 150): 1100,
                contract("P", "2026-12-18", 140): 0, contract("C", "2026-12-18", 165): 530}


@pytest.fixture(autouse=True)
def _data_dir(settings, tmp_path):
    from django.core.cache import cache
    cache.clear()                                    # cached_chain keeps chains in the cache
    settings.OPTIONS_DATA_DIR = str(tmp_path)
    settings.FINRA_SHORT_DATA = False
    settings.FINRA_CLIENT_ID = settings.FINRA_CLIENT_SECRET = ""


# ---------- parsing ----------

OCC_TEXT = """Series Search Results for DUOL

\t\tSeries/contract\t\tStrike\t\t\tOpen Interest\t\t\t
ProductSymbol\tyear\tMonth\tDay\tInteger\tDec\tC/P\tCall\tPut\tPosition Limit\t
DUOL  \t\t2026\t12\t11\t175\t000\tC P \t147\t12\t25000000
DUOL1 \t\t2026\t12\t11\t2\t500\tC P \t3\t0\t25000000
"""


def test_parse_occ_series_reads_call_and_put_oi():
    oi = options.parse_occ_series(OCC_TEXT)
    assert oi[("DUOL", "2026-12-11", 175.0, "C")] == 147
    assert oi[("DUOL", "2026-12-11", 175.0, "P")] == 12
    assert oi[("DUOL1", "2026-12-11", 2.5, "C")] == 3          # adjusted series keep their own root
    assert len(oi) == 4


def test_rows_from_frame_drops_placeholder_iv_and_nan_volume():
    frame = pd.DataFrame([
        {"contractSymbol": "DUOL261211C00175000", "lastTradeDate": pd.Timestamp(TRADED_FRI), "strike": 175.0,
         "lastPrice": 1.5, "bid": 0.0, "ask": 0.0, "volume": float("nan"), "openInterest": 19,
         "impliedVolatility": 0.125},
        {"contractSymbol": "DUOL261211P00150000", "lastTradeDate": pd.Timestamp(TRADED_FRI), "strike": 150.0,
         "lastPrice": 2.0, "bid": 1.9, "ask": 2.1, "volume": 300.0, "openInterest": 1000,
         "impliedVolatility": 0.62},
    ])
    first, second = options._rows_from_frame(frame, "C", "2026-12-11")
    assert first["volume"] == 0 and first["iv"] is None       # no bid/ask: Yahoo's IV is a placeholder
    assert second["volume"] == 300 and second["iv"] == 0.62
    assert second["last_trade"] == TRADED_FRI


def test_summarize_short_adds_up_facilities():
    daily = [{"tradeReportDate": "2026-12-04", "reportingFacilityCode": f, "shortParQuantity": s,
              "totalParQuantity": t} for f, s, t in (("NCTRF", 100, 200), ("NQTRF", 300, 800))]
    daily += [{"tradeReportDate": f"2026-11-{d:02d}", "reportingFacilityCode": "NQTRF",
               "shortParQuantity": 50, "totalParQuantity": 100} for d in range(10, 30)]
    interest = [{"settlementDate": "2026-10-31", "currentShortPositionQuantity": 7_147_962},
                {"settlementDate": "2026-11-13", "currentShortPositionQuantity": 6_910_375,
                 "previousShortPositionQuantity": 7_147_962, "changePercent": -3.32, "daysToCoverQuantity": 3.02}]
    short = options.summarize_short(daily, interest)
    assert short["daily"][0] == {"date": "2026-12-04", "short": 400, "total": 1000, "pct": 40.0}
    assert len(short["daily"]) == 20
    assert short["recent_pct"] == round((400 + 4 * 50) / (1000 + 4 * 100) * 100, 1)
    assert short["earlier_pct"] == 50.0
    assert short["interest"][0]["date"] == "2026-11-13" and short["interest"][0]["shares"] == 6_910_375


# ---------- open interest ----------

def test_oi_basis_follows_yahoos_morning_update():
    rows = chain()
    assert options.oi_basis(rows, FRIDAY, SATURDAY) == "before"
    assert options.oi_basis(rows, FRIDAY, MONDAY_0600_ET) == "before"
    assert options.oi_basis(rows, FRIDAY, MONDAY_0700_ET) == "after"
    zeros = [{**r, "oi": 0} for r in rows]
    assert options.oi_basis(zeros, FRIDAY, MONDAY_0700_ET) == "missing"


def test_occ_is_newer_only_when_busy_contracts_changed():
    rows = chain()
    traded = [r for r in rows if r["last_trade"] == TRADED_FRI]
    quiet = [r for r in rows if r["last_trade"] != TRADED_FRI]
    assert options.occ_is_newer(traded, quiet, occ_from(rows, AFTER_FRIDAY)) is True
    assert options.occ_is_newer(traded, quiet, occ_from(rows)) is False
    assert options.occ_is_newer(traded, quiet[:3], occ_from(rows, AFTER_FRIDAY)) is None   # too few to tell


@pytest.mark.parametrize("change, volume, expected", [
    (132, 151, "opening"), (-80, 120, "closing"), (10, 100, "mixed"), (200, 100, None), (5, 0, None)])
def test_positions(change, volume, expected):
    assert options._positions(change, volume) == expected


# ---------- analysis ----------

def test_analyze_counts_only_the_latest_session():
    a = options.analyze(chain(), UNDERLYING, SATURDAY)
    assert a["session"] == "2026-12-04" and not a["in_progress"]
    t = a["totals"]
    assert t["contracts_traded"] == 4                      # the Thursday contract is left out
    assert (t["call_volume"], t["put_volume"]) == (191, 420)
    assert t["put_call_volume"] == round(420 / 191, 2)
    assert t["stock_volume"] == 2_400_000
    assert [c["contract"] for c in a["contracts"]] == [contract("P", "2026-12-18", 140),
                                                       contract("C", "2026-12-11", 175)]
    assert a["unusual_count"] == 2 and a["showing"] == "unusual"
    top = a["contracts"][1]
    assert top["premium"] == 151 * 1.5 * 100 and top["otm"] is True and top["days"] == 7


def test_analyze_uses_occ_for_the_oi_change_before_yahoo_updates():
    rows = chain()
    a = options.analyze(rows, UNDERLYING, SATURDAY, occ=occ_from(rows, AFTER_FRIDAY))
    assert a["oi_basis"] == "before"
    assert a["oi_check"]["source"] == "occ" and a["oi_check"]["status"] == "ok"
    by = {c["contract"]: c for c in a["contracts"]}
    call = by[contract("C", "2026-12-11", 175)]
    assert call["oi_change"] == 128 and call["positions"] == "opening"
    put = by[contract("P", "2026-12-18", 140)]
    assert put["oi_change"] == -80 and put["positions"] == "closing"
    assert a["oi_check"]["net_change"] == 128 + 100 - 80 + 30
    assert a["oi_check"]["volume"] == 151 + 300 + 120 + 40


def test_analyze_waits_while_occ_has_not_updated():
    rows = chain()
    a = options.analyze(rows, UNDERLYING, SATURDAY, occ=occ_from(rows))
    assert a["oi_check"]["status"] == "not_yet"
    assert all(c["oi_change"] is None for c in a["contracts"])


def test_analyze_after_the_update_uses_the_saved_snapshot():
    before = chain()
    after = [{**r, "oi": AFTER_FRIDAY.get(r["contract"], r["oi"])} for r in before]
    snapshot = {"session": "2026-12-04", "oi": {r["contract"]: r["oi"] for r in before}}
    a = options.analyze(after, UNDERLYING, MONDAY_0700_ET, occ=occ_from(after), snapshot=snapshot)
    assert a["oi_basis"] == "after"
    assert a["oi_check"]["source"] == "snapshot"
    assert a["oi_check"]["occ_matched"] == a["oi_check"]["occ_compared"]
    by = {c["contract"]: c for c in a["contracts"]}
    assert by[contract("C", "2026-12-11", 175)]["oi_change"] == 128


def after_friday_rows(**changes):
    after = {**AFTER_FRIDAY, **changes}
    return [{**r, "oi": after.get(r["contract"], r["oi"])} for r in chain()]


def test_before_the_open_without_a_snapshot_contracts_are_only_possibly_unusual():
    # 175 call: 151 traded, 200 open after -> it may have started with as few as 49 open.
    rows = after_friday_rows(**{contract("C", "2026-12-11", 175): 200})
    a = options.analyze(rows, UNDERLYING, MONDAY_0700_ET)
    assert a["oi_basis"] == "after" and a["oi_shown"] == "end"
    assert a["unusual_count"] == 0 and a["showing"] == "possibly_unusual"
    # 140 put: 120 traded, 0 after. 150 put: 300 traded, 1,100 after -> started with at least 800.
    assert [c["contract"] for c in a["contracts"]] == [contract("P", "2026-12-18", 140),
                                                       contract("C", "2026-12-11", 175)]
    assert a["possibly_unusual_count"] == 2
    assert all(c["oi_change"] is None for c in a["contracts"])


def test_with_a_snapshot_the_rule_uses_the_starting_open_interest():
    snapshot = {"session": "2026-12-04", "oi": {r["contract"]: r["oi"] for r in chain() if r["oi"]}}
    a = options.analyze(after_friday_rows(), UNDERLYING, MONDAY_0700_ET, snapshot=snapshot)
    assert a["oi_shown"] == "start" and a["showing"] == "unusual" and a["possibly_unusual_count"] == 0
    call = next(c for c in a["contracts"] if c["contract"] == contract("C", "2026-12-11", 175))
    assert call["oi"] == 19 and call["unusual"] and call["oi_change"] == 128


def test_analyze_hides_oi_while_yahoo_shows_zeros():
    rows = [{**r, "oi": 0} for r in chain()]
    a = options.analyze(rows, UNDERLYING, MONDAY_0700_ET)
    assert a["oi_basis"] == "missing" and a["unusual_count"] == 0
    assert all(c["oi"] is None for c in a["contracts"])


def test_earnings_inside_the_horizon_only():
    stamp = int(datetime(2026, 12, 15, 21, 0, tzinfo=timezone.utc).timestamp())
    assert options._earnings({"earningsTimestampStart": stamp, "isEarningsDateEstimate": True}, FRIDAY) == \
        {"date": "2026-12-15", "estimate": True}
    past = int(datetime(2026, 11, 5, 21, 0, tzinfo=timezone.utc).timestamp())
    assert options._earnings({"earningsTimestamp": past}, FRIDAY) is None


# ---------- snapshots and the whole call ----------

def test_snapshot_keeps_the_first_save_of_a_session():
    rows = chain()
    options.save_snapshot("DUOL", FRIDAY, rows, SATURDAY)
    changed = [{**r, "oi": 999} for r in rows]
    options.save_snapshot("DUOL", FRIDAY, changed, SATURDAY)
    snap = options.load_snapshot("DUOL")
    assert snap["session"] == "2026-12-04"
    assert snap["oi"][contract("C", "2026-12-11", 175)] == 19


def test_activity_without_options(monkeypatch):
    monkeypatch.setattr(options, "fetch_chain", lambda s: None)
    monkeypatch.setattr(options, "fetch_occ", lambda s: {})
    monkeypatch.setattr(options, "fetch_short", lambda *a: pytest.fail("FINRA is off"))
    result = options.activity("BTC-USD", now=SATURDAY)
    assert result["available"] is False and result["reason"] == "No listed options"


def test_activity_saves_snapshot_and_survives_a_failed_check(monkeypatch):
    rows = chain()
    monkeypatch.setattr(options, "fetch_chain", lambda s: {"rows": rows, "underlying": UNDERLYING})

    def occ_down(symbol):
        raise ConnectionError("OCC down")
    monkeypatch.setattr(options, "fetch_occ", occ_down)
    result = options.activity("DUOL", now=SATURDAY)
    assert result["available"] and result["oi_check"]["status"] == "unavailable"
    assert "explanation" not in result and "caveats" not in result
    assert options.load_snapshot("DUOL")["session"] == "2026-12-04"


def test_finra_token_is_sent_when_a_credential_is_set(settings, monkeypatch):
    settings.FINRA_CLIENT_ID, settings.FINRA_CLIENT_SECRET = "id", "secret"
    monkeypatch.setattr(options, "_token", {"value": None, "expires": 0.0})
    calls = []

    class Resp:
        def __init__(self, body):
            self.body, self.text = body, "x"

        def raise_for_status(self):
            pass

        def json(self):
            return self.body

    def fake_post(url, **kw):
        calls.append((url, kw))
        return Resp({"access_token": "tok", "expires_in": 1800} if "oauth2" in url else [])
    monkeypatch.setattr(options.requests, "post", fake_post)
    assert options.finra_enabled()
    options._finra("regShoDaily", {})
    options._finra("regShoDaily", {})
    assert [c[0] for c in calls].count(options.FINRA_TOKEN_URL) == 1        # the token is reused
    assert calls[-1][1]["headers"]["Authorization"] == "Bearer tok"


# ---------- API ----------

def test_api_returns_activity(client, monkeypatch):
    monkeypatch.setattr(options, "activity", lambda s: {"symbol": s, "available": False, "spot": float("nan")})
    resp = client.get("/api/stocks/duol/options/")
    assert resp.status_code == 200
    assert resp.json() == {"symbol": "DUOL", "available": False, "spot": None}


def test_api_rejects_non_symbols_and_reports_errors(client, monkeypatch):
    assert client.get("/api/stocks/<script>/options/").status_code == 400

    def broken(symbol):
        raise RuntimeError("Yahoo down")
    monkeypatch.setattr(options, "activity", broken)
    assert client.get("/api/stocks/KO/options/").status_code == 500


# ---------- the snapshot job ----------

def test_expected_session():
    assert options.expected_session(MONDAY_0700_ET) == FRIDAY
    assert options.expected_session(SATURDAY) == FRIDAY
    assert options.expected_session(datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)) == date(2026, 12, 7)


def test_snapshot_due_only_while_yahoo_shows_the_starting_oi():
    assert options.snapshot_due("DUOL", SATURDAY)
    assert not options.snapshot_due("DUOL", MONDAY_0700_ET)         # Yahoo has already moved on
    options.save_snapshot("DUOL", FRIDAY, chain(), SATURDAY)
    assert not options.snapshot_due("DUOL", MONDAY_0600_ET)


def test_remember_keeps_a_week_and_a_limit(monkeypatch):
    monkeypatch.setattr(options, "RECENT_MAX", 2)
    options.remember("OLD", datetime(2026, 11, 20, tzinfo=timezone.utc))
    options.remember("KO", SATURDAY)
    options.remember("DUOL", SATURDAY.replace(hour=16))
    options.remember("SPY", MONDAY_0600_ET)
    assert options.recent_symbols(MONDAY_0600_ET) == ["SPY", "DUOL"]


def test_run_snapshots_saves_recent_stocks_once(monkeypatch):
    monkeypatch.setattr(options, "_waiting", {})
    fetched = []

    def fake_chain(symbol):
        fetched.append(symbol)
        return {"rows": chain(), "underlying": UNDERLYING} if symbol == "DUOL" else None
    monkeypatch.setattr(options, "fetch_chain", fake_chain)
    options.remember("DUOL", SATURDAY)
    options.remember("BTC-USD", SATURDAY)
    assert options.run_snapshots(SATURDAY) == 1
    assert options.load_snapshot("DUOL")["session"] == "2026-12-04"
    assert options.load_snapshot("BTC-USD") is None
    assert options.run_snapshots(SATURDAY) == 0                     # DUOL saved, BTC-USD waits
    assert sorted(fetched) == ["BTC-USD", "DUOL"]


def test_opening_a_card_remembers_the_stock(monkeypatch):
    monkeypatch.setattr(options, "fetch_chain", lambda s: {"rows": chain(), "underlying": UNDERLYING})
    monkeypatch.setattr(options, "fetch_occ", lambda s: {})
    options.activity("DUOL", now=SATURDAY)
    assert options.recent_symbols(SATURDAY) == ["DUOL"]


# ---------- the full page ----------

def test_full_analysis_lists_every_traded_contract_and_each_expiry():
    a = options.analyze(chain(), UNDERLYING, SATURDAY, full=True)
    assert a["all_count"] == 4 and len(a["all_contracts"]) == 4
    assert len(a["contracts"]) == 2                                  # the card keeps only the unusual
    by = {e["expiry"]: e for e in a["expiries"]}
    assert list(by) == ["2026-12-11", "2026-12-18", "2027-01-15"]
    assert by["2026-12-11"] == {"expiry": "2026-12-11", "days": 7, "call_volume": 151, "put_volume": 300,
                                "call_oi": 19, "put_oi": 1000, "unusual": 1, "possibly_unusual": 0,
                                "put_call_volume": round(300 / 151, 2)}
    # 18 Dec: the Thursday-only 170 call adds open interest but no volume.
    assert by["2026-12-18"]["call_volume"] == 40 and by["2026-12-18"]["call_oi"] == 510
    assert by["2027-01-15"]["call_volume"] == 0 and by["2027-01-15"]["put_call_volume"] is None


def test_full_list_is_capped(monkeypatch):
    monkeypatch.setattr(options, "FULL_MAX", 3)
    a = options.analyze(chain(), UNDERLYING, SATURDAY, full=True)
    assert a["all_count"] == 4 and len(a["all_contracts"]) == 3
    assert "all_contracts" not in options.analyze(chain(), UNDERLYING, SATURDAY)


def test_cached_chain_remembers_stocks_without_options(monkeypatch):
    calls = []
    monkeypatch.setattr(options, "fetch_chain", lambda s: calls.append(s))
    assert options.cached_chain("BTC-USD") is None
    assert options.cached_chain("BTC-USD") is None
    assert calls == ["BTC-USD"]


def test_full_activity_skips_short_data(settings, monkeypatch):
    settings.FINRA_SHORT_DATA = True
    monkeypatch.setattr(options, "fetch_chain", lambda s: {"rows": chain(), "underlying": UNDERLYING})
    monkeypatch.setattr(options, "fetch_occ", lambda s: {})
    monkeypatch.setattr(options, "fetch_short", lambda *a: pytest.fail("the full page has no short data"))
    result = options.activity("DUOL", now=SATURDAY, full=True)
    assert result["all_count"] == 4 and result["short"] is None


def test_full_api_is_gzipped(client, monkeypatch):
    monkeypatch.setattr(options, "activity", lambda s, full=False: {"symbol": s, "full": full, "pad": "x" * 2000})
    resp = client.get("/api/stocks/duol/options/all/", HTTP_ACCEPT_ENCODING="gzip")
    assert resp.status_code == 200 and resp["Content-Encoding"] == "gzip"
    plain = client.get("/api/stocks/duol/options/all/")
    assert plain.json()["full"] is True and plain.json()["symbol"] == "DUOL"


def test_options_lookup_redirects_to_the_page(client):
    assert client.get("/options/?symbol=aapl")["Location"] == "/live/options/AAPL"
    assert client.get("/options/?symbol=apple")["Location"] == "/stocks/?q=apple"
    assert client.get("/options/")["Location"] == "/stocks/"


def test_volume_reset_before_the_open_once_yahoo_quotes_the_new_day():
    monday_0918_et = datetime(2026, 12, 7, 14, 18, tzinfo=timezone.utc)
    rows = after_friday_rows()
    assert options.analyze(rows, UNDERLYING, monday_0918_et)["volume_reset"] is False     # no live quotes
    quoted = [{**r, "quoted": True} for r in rows]
    assert options.analyze(quoted, UNDERLYING, monday_0918_et)["volume_reset"] is True
    assert options.analyze(quoted, UNDERLYING, SATURDAY)["volume_reset"] is False         # not a trading day

