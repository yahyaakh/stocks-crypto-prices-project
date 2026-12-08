"""Options activity for one stock: what traded in the latest session, which contracts traded more
than their open interest, whether the trading opened or closed positions, and short-sale data.

Sources (all free):
  * Yahoo option chains (every expiry, downloaded in parallel). A contract's `volume` is the volume
    of the last day it traded, so only contracts whose last trade fell in the latest session count.
    Open interest (OI) is OCC's figure from the start of a session; Yahoo replaces it the next
    business morning, around 06:30 ET, and shows zeros for a short while before that (seen
    2026-12-07). Yahoo's volume and last price matched Massive's on 15 of 15 DUOL contracts
    (2026-12-04). Its OI matched OCC's on 653 of 667 DUOL, 9,581 of 9,595 SPY and 804 of 811 KO
    contracts (2026-12-07, before the open); the DUOL misses were deep in-the-money puts that had
    not traded for months, which OCC shows as 0 (probably exercised) and Yahoo still shows as open.
  * OCC series search (the options clearing house): the current OI of every series. It is used only
    as a check and to work out the OI change; its figures are not shown, because OCC licenses
    redistribution of its data separately.
  * FINRA (api.finra.org): daily short-sale volume reported to its trade reporting facilities
    (off-exchange trades only) and the twice-monthly short interest. Off unless FINRA_SHORT_DATA=1
    or a FINRA API credential is set, because FINRA's terms ask API users to sign in.

The OI change: a trade between two parties who both open raises OI by one, a trade where both close
lowers it by one, anything else leaves it unchanged. So the change in a contract's OI over a session,
compared with its volume, says whether the trading was mostly new positions or mostly closing ones.
The start-of-session OI comes from Yahoo (before the overnight update) and the end-of-session OI from
OCC once OCC has updated, or from Yahoo after its update when a start-of-session snapshot was saved
earlier (OPTIONS_DATA_DIR). A background job saves that snapshot once per session for every stock
whose card was opened in the last week; for other stocks it exists only if someone opened the card
during the session. Without it, before the open, a contract can only be "possibly unusual".
"""
from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
CHAIN_WORKERS = 6                 # SPY, 33 expiries: 5.0 s one by one, 1.45 s with 6 (2026-12-07)
HTTP_TIMEOUT_S = 15
OI_UPDATE_ET = time(6, 30)        # when Yahoo's OI moves to the next session (seen 2026-12-07)
SESSION_OPEN_ET = time(9, 30)
SESSION_CLOSE_ET = time(16, 0)
RECENT_DAYS = 7                   # the snapshot job covers stocks whose card was opened this recently
RECENT_MAX = 200                  # ...at most this many
SNAPSHOT_EVERY_S = 30 * 60        # how often the job looks for stocks without a snapshot
CHAIN_TTL_S = 15 * 60             # the card, the full page and the strike chart share one download
FULL_MAX = 1500                   # the full page lists at most this many traded contracts
RETRY_AFTER_S = 3 * 3600          # a stock whose chain shows no new session (a holiday) waits this long
MIN_VOLUME = 100                  # an unusual contract trades at least this many contracts...
TOP_N = 10                        # ...and more than its open interest; the card lists this many
EARNINGS_HORIZON_DAYS = 60        # earnings further away than this are left out
MIN_IV, MAX_IV = 0.01, 10.0       # Yahoo reports 0.00001 or huge values when it has no quote
OCC_SERIES_URL = "https://marketdata.theocc.com/series-search"
FINRA_DATA_URL = "https://api.finra.org/data/group/otcMarket/name/"
FINRA_TOKEN_URL = "https://ews.fip.finra.org/fip/rest/ews/oauth2/access_token"
HEADERS = {"User-Agent": "Mozilla/5.0 (marketwatch dashboard)", "Accept": "*/*"}

# ---------- Yahoo option chain ----------

def _num(value, default=0.0) -> float:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(value) or math.isinf(value) else value


def _rows_from_frame(frame, kind: str, expiry: str) -> list[dict]:
    rows = []
    for r in frame.to_dict("records"):
        traded = r.get("lastTradeDate")
        iv = _num(r.get("impliedVolatility"), None)
        quoted = _num(r.get("bid")) > 0 and _num(r.get("ask")) > 0
        rows.append({
            "contract": r.get("contractSymbol"),
            "kind": kind,
            "expiry": expiry,
            "strike": _num(r.get("strike")),
            "last": _num(r.get("lastPrice")),
            "quoted": quoted,
            "volume": int(_num(r.get("volume"))),
            "oi": int(_num(r.get("openInterest"))),
            # Without a live bid and ask Yahoo's IV is a placeholder (0.125, 0.03125 before the open).
            "iv": iv if quoted and iv is not None and MIN_IV <= iv <= MAX_IV else None,
            "last_trade": traded.to_pydatetime() if hasattr(traded, "to_pydatetime") else traded,
        })
    return rows


def fetch_chain(symbol: str) -> dict | None:
    """Every contract of every expiry, plus Yahoo's quote of the underlying. None: no options."""
    import yfinance as yf

    ticker = yf.Ticker(symbol)
    expiries = ticker.options
    if not expiries:
        return None
    with ThreadPoolExecutor(CHAIN_WORKERS) as pool:
        chains = list(pool.map(ticker.option_chain, expiries))
    rows = []
    for expiry, chain in zip(expiries, chains):
        rows += _rows_from_frame(chain.calls, "C", expiry)
        rows += _rows_from_frame(chain.puts, "P", expiry)
    return {"rows": rows, "underlying": chains[0].underlying or {}}


def cached_chain(symbol: str) -> dict | None:
    """fetch_chain, kept for CHAIN_TTL_S in this process's cache."""
    from django.core.cache import cache

    key = f"options-chain:{symbol}"
    hit = cache.get(key)
    if hit is not None:
        return hit.get("chain")
    chain = fetch_chain(symbol)
    cache.set(key, {"chain": chain}, CHAIN_TTL_S)
    return chain


# ---------- OCC open interest ----------

def parse_occ_series(text: str) -> dict:
    """OCC series-search text -> {(root, "YYYY-MM-DD", strike, "C"/"P"): open interest}."""
    out = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) < 9 or not (f[1].isdigit() and len(f[1]) == 4):
            continue
        try:
            expiry = date(int(f[1]), int(f[2]), int(f[3])).isoformat()
            strike = float(f"{f[4]}.{f[5]}")
        except ValueError:
            continue
        nums = [int(x) for x in f[6:] if x.isdigit()]
        if len(nums) < 2:
            continue
        out[(f[0], expiry, strike, "C")] = nums[0]
        out[(f[0], expiry, strike, "P")] = nums[1]
    return out


def fetch_occ(symbol: str) -> dict:
    resp = requests.get(OCC_SERIES_URL, params={"symbolType": "U", "symbol": symbol},
                        headers=HEADERS, timeout=HTTP_TIMEOUT_S)
    resp.raise_for_status()
    return parse_occ_series(resp.text)


def _root(contract: str) -> str:
    return contract[:-15]          # OCC symbol: root + YYMMDD + C/P + 8-digit strike


# ---------- FINRA short data ----------

_token = {"value": None, "expires": 0.0}
_token_lock = threading.Lock()


def finra_enabled() -> bool:
    return bool(settings.FINRA_SHORT_DATA or (settings.FINRA_CLIENT_ID and settings.FINRA_CLIENT_SECRET))


def _finra_token() -> str | None:
    if not (settings.FINRA_CLIENT_ID and settings.FINRA_CLIENT_SECRET):
        return None
    with _token_lock:
        if _token["value"] and _time.time() < _token["expires"]:
            return _token["value"]
        resp = requests.post(FINRA_TOKEN_URL, params={"grant_type": "client_credentials"},
                             auth=(settings.FINRA_CLIENT_ID, settings.FINRA_CLIENT_SECRET),
                             timeout=HTTP_TIMEOUT_S)
        resp.raise_for_status()
        body = resp.json()
        _token["value"] = body["access_token"]
        _token["expires"] = _time.time() + int(body.get("expires_in", 1800)) - 60
        return _token["value"]


def _finra(dataset: str, body: dict) -> list[dict]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = _finra_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = requests.post(FINRA_DATA_URL + dataset, json=body, headers=headers, timeout=HTTP_TIMEOUT_S)
    resp.raise_for_status()
    return resp.json() if resp.text.strip() else []


def summarize_short(daily_rows: list[dict], interest_rows: list[dict]) -> dict:
    """FINRA rows (one per reporting facility and day) -> per-day totals and the latest short interest."""
    days: dict[str, list[float]] = {}
    for r in daily_rows:
        d = days.setdefault(r["tradeReportDate"], [0.0, 0.0])
        d[0] += _num(r.get("shortParQuantity"))
        d[1] += _num(r.get("totalParQuantity"))
    daily = [{"date": d, "short": round(s), "total": round(t), "pct": round(s / t * 100, 1)}
             for d, (s, t) in sorted(days.items(), reverse=True) if t > 0]
    interest = [{"date": r["settlementDate"],
                 "shares": int(_num(r.get("currentShortPositionQuantity"))),
                 "previous": int(_num(r.get("previousShortPositionQuantity"))),
                 "change_pct": r.get("changePercent"),
                 "days_to_cover": r.get("daysToCoverQuantity")}
                for r in sorted(interest_rows, key=lambda r: r["settlementDate"], reverse=True)]
    recent, earlier = daily[:5], daily[5:20]
    return {
        "daily": daily[:20],
        "recent_pct": _short_pct(recent),
        "earlier_pct": _short_pct(earlier),
        "interest": interest[:4],
    }


def _short_pct(days: list[dict]) -> float | None:
    total = sum(d["total"] for d in days)
    return round(sum(d["short"] for d in days) / total * 100, 1) if total else None


def fetch_short(symbol: str, today: date) -> dict:
    daily = _finra("regShoDaily", {
        "limit": 200,
        "compareFilters": [{"fieldName": "securitiesInformationProcessorSymbolIdentifier",
                            "compareType": "EQUAL", "fieldValue": symbol}],
        "dateRangeFilters": [{"fieldName": "tradeReportDate",
                              "startDate": (today - timedelta(days=35)).isoformat(),
                              "endDate": today.isoformat()}],
    })
    interest = _finra("consolidatedShortInterest", {
        "limit": 20,
        "compareFilters": [{"fieldName": "symbolCode", "compareType": "EQUAL", "fieldValue": symbol},
                           {"fieldName": "settlementDate", "compareType": "GREATER",
                            "fieldValue": (today - timedelta(days=120)).isoformat()}],
    })
    return summarize_short(daily, interest)


# ---------- start-of-session snapshots ----------

def data_dir() -> Path:
    path = Path(settings.OPTIONS_DATA_DIR or Path(tempfile.gettempdir()) / "marketwatch-options")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _snapshot_path(symbol: str) -> Path:
    return data_dir() / f"{symbol.replace('/', '_')}.json"


def load_snapshot(symbol: str) -> dict | None:
    try:
        return json.loads(_snapshot_path(symbol).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_snapshot(symbol: str, session: date, rows: list[dict], now: datetime) -> None:
    """Keep the start-of-session OI, so the OI change can be worked out after Yahoo's update."""
    old = load_snapshot(symbol)
    if old and old.get("session") == session.isoformat():
        return                                   # OI does not change during a session
    _write_json(_snapshot_path(symbol), {"session": session.isoformat(),
                                         "saved_at": now.isoformat(timespec="seconds"),
                                         "oi": {r["contract"]: r["oi"] for r in rows if r["oi"]}})


# ---------- analysis ----------

def _et_date(moment) -> date | None:
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ET).date()


def _next_weekday(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def session_of(rows: list[dict]) -> date | None:
    """The latest session in which any contract traded."""
    days = [_et_date(r["last_trade"]) for r in rows if r["volume"] > 0 and r["last_trade"] is not None]
    return max(days) if days else None


def oi_basis(rows: list[dict], session: date, now: datetime) -> str:
    """'before': Yahoo's OI is from before the session's trades; 'after': it already includes them;
    'missing': Yahoo shows zeros (it does so for a while before its morning update)."""
    if not any(r["oi"] for r in rows):
        return "missing"
    cutoff = datetime.combine(_next_weekday(session), OI_UPDATE_ET, ET)
    return "before" if now.astimezone(ET) < cutoff else "after"


def occ_is_newer(traded: list[dict], untraded: list[dict], occ: dict) -> bool | None:
    """Has OCC published the OI from after the session while Yahoo still shows the OI from before?
    OI changes only for contracts that traded, so OCC's figures should equal Yahoo's for the rest
    and differ for most of the busy ones. None: too few contracts to tell."""
    def occ_oi(r):
        return occ.get((_root(r["contract"]), r["expiry"], r["strike"], r["kind"]))

    busy = [(r["oi"], occ_oi(r)) for r in traded if r["volume"] >= 10]
    busy = [(y, o) for y, o in busy if o is not None]
    quiet = [(r["oi"], occ_oi(r)) for r in untraded if r["oi"]]
    quiet = [(y, o) for y, o in quiet if o is not None]
    if len(busy) < 3 or len(quiet) < 10:
        return None
    quiet_same = sum(y == o for y, o in quiet) / len(quiet)
    busy_changed = sum(y != o for y, o in busy) / len(busy)
    if quiet_same < 0.9:
        return None                      # the two sources disagree on untouched contracts
    return busy_changed >= 0.5


def _positions(change: int, volume: int) -> str | None:
    if volume <= 0 or abs(change) > volume:
        return None                      # exercises or a data mismatch, not explainable by volume
    share = change / volume
    return "opening" if share >= 0.5 else "closing" if share <= -0.5 else "mixed"


def analyze(rows: list[dict], underlying: dict, now: datetime,
            occ: dict | None = None, snapshot: dict | None = None, full: bool = False) -> dict:
    session = session_of(rows)
    if session is None:
        return {"available": False, "reason": "No option trades found"}
    spot = _num(underlying.get("regularMarketPrice"), None)
    basis = oi_basis(rows, session, now)
    now_et = now.astimezone(ET)
    traded = [r for r in rows if r["volume"] > 0 and _et_date(r["last_trade"]) == session]
    # Before the open, once Yahoo quotes the new day's options, its volumes stop matching the last
    # session while the last-trade dates stay on it. 2026-12-07 09:16 ET: SPY's 7 Dec $730 put showed
    # 65 against the 55,614 that traded on 4 Dec (Massive), and the chain's total fell from 4.09M to 1.10M.
    pre_open = now_et.weekday() < 5 and now_et.date() > session and now_et.time() < SESSION_OPEN_ET
    volume_reset = pre_open and any(r.get("quoted") for r in traded)
    untraded = [r for r in rows if _et_date(r["last_trade"]) != session]

    # Open interest before and after the session, where the data allows.
    start = end = None
    check = {"source": None, "status": "unavailable"}
    if basis == "before":
        start = {r["contract"]: r["oi"] for r in traded}
        newer = occ_is_newer(traded, untraded, occ) if occ else None
        if newer:
            end = {r["contract"]: occ.get((_root(r["contract"]), r["expiry"], r["strike"], r["kind"]))
                   for r in traded}
            check = {"source": "occ", "status": "ok"}
        elif occ:
            check = {"source": "occ", "status": "not_yet"}
    elif basis == "after":
        end = {r["contract"]: r["oi"] for r in traded}
        if snapshot and snapshot.get("session") == session.isoformat():
            start = {r["contract"]: snapshot["oi"].get(r["contract"], 0) for r in traded}
            check = {"source": "snapshot", "status": "ok"}
        if occ:
            pairs = [(r["oi"], occ.get((_root(r["contract"]), r["expiry"], r["strike"], r["kind"])))
                     for r in rows if r["oi"]]
            pairs = [(y, o) for y, o in pairs if o is not None]
            check["occ_compared"] = len(pairs)
            check["occ_matched"] = sum(y == o for y, o in pairs)

    contracts = []
    for r in traded:
        expiry = date.fromisoformat(r["expiry"])
        before = start.get(r["contract"]) if start is not None else None
        after = end.get(r["contract"]) if end is not None else None
        oi = before if before is not None else after           # start of the session when known
        premium = r["volume"] * r["last"] * 100
        otm = None if spot is None else (r["strike"] > spot if r["kind"] == "C" else r["strike"] < spot)
        change = after - before if before is not None and after is not None else None
        busy = r["volume"] >= MIN_VOLUME
        contracts.append({
            "contract": r["contract"], "kind": r["kind"], "expiry": r["expiry"],
            "days": (expiry - session).days, "strike": r["strike"],
            "moneyness_pct": None if not spot else round((r["strike"] / spot - 1) * 100, 1),
            "otm": otm, "last": r["last"], "volume": r["volume"], "oi": oi,
            "vol_oi": round(r["volume"] / oi, 2) if oi else None,
            "premium": round(premium), "iv": None if r["iv"] is None else round(r["iv"] * 100, 1),
            "unusual": busy and before is not None and r["volume"] > before,
            # Only the OI after the session is known. The trades changed it by at most their volume,
            # so the session may have started with less open than traded: volume > after - volume.
            "possibly_unusual": busy and before is None and after is not None and 2 * r["volume"] > after,
            "oi_change": change,
            "positions": None if change is None else _positions(change, r["volume"]),
        })
    contracts.sort(key=lambda c: c["premium"], reverse=True)
    unusual = [c for c in contracts if c["unusual"]]
    possible = [c for c in contracts if c["possibly_unusual"]]

    def total(items, key, kind):
        return sum(c[key] or 0 for c in items if c["kind"] == kind)

    call_vol, put_vol = total(contracts, "volume", "C"), total(contracts, "volume", "P")
    all_oi = [r for r in rows if r["oi"]] if basis != "missing" else []
    call_oi = sum(r["oi"] for r in all_oi if r["kind"] == "C")
    put_oi = sum(r["oi"] for r in all_oi if r["kind"] == "P")
    changed = [c for c in contracts if c["oi_change"] is not None]
    if changed:
        check["net_change"] = sum(c["oi_change"] for c in changed)
        check["volume"] = sum(c["volume"] for c in changed)

    stock_volume = _num(underlying.get("regularMarketVolume"), None)
    stock_avg = _num(underlying.get("averageDailyVolume3Month"), None)
    quote_day = _et_date(datetime.fromtimestamp(underlying["regularMarketTime"], timezone.utc)) \
        if underlying.get("regularMarketTime") else None

    extra = {}
    if full:
        extra = {"all_contracts": contracts[:FULL_MAX], "all_count": len(contracts),
                 "expiries": by_expiry(rows, contracts, session, show_oi=basis != "missing")}
    return {
        **extra,
        "available": True,
        "name": underlying.get("shortName") or underlying.get("longName"),
        "spot": spot,
        "session": session.isoformat(),
        "in_progress": now_et.date() == session and now_et.time() < SESSION_CLOSE_ET,
        "oi_basis": basis,
        "volume_reset": volume_reset,
        # Which open interest the contracts show: from the start of the session, or (when that was
        # not saved) from after it, which already includes the session's trades.
        "oi_shown": "start" if start is not None else "end" if end is not None else None,
        "totals": {
            "contracts_traded": len(contracts),
            "call_volume": call_vol, "put_volume": put_vol,
            "put_call_volume": round(put_vol / call_vol, 2) if call_vol else None,
            "call_premium": total(contracts, "premium", "C"), "put_premium": total(contracts, "premium", "P"),
            "call_oi": call_oi or None, "put_oi": put_oi or None,
            "put_call_oi": round(put_oi / call_oi, 2) if call_oi else None,
            "stock_volume": stock_volume if quote_day == session else None,
            "stock_avg_volume": stock_avg,
        },
        "earnings": _earnings(underlying, session),
        "unusual_count": len(unusual),
        "possibly_unusual_count": len(possible),
        "contracts": (unusual or possible or contracts)[:TOP_N],
        "showing": "unusual" if unusual else "possibly_unusual" if possible else "largest",
        "oi_check": check,
    }


def by_expiry(rows: list[dict], contracts: list[dict], session: date, show_oi: bool = True) -> list[dict]:
    """Per expiry: calls and puts traded in the session, open interest across all its strikes, and
    how many contracts were unusual or possibly unusual."""
    out: dict[str, dict] = {}
    for r in rows:
        e = out.setdefault(r["expiry"], {"expiry": r["expiry"],
                                          "days": (date.fromisoformat(r["expiry"]) - session).days,
                                          "call_volume": 0, "put_volume": 0, "call_oi": 0, "put_oi": 0,
                                          "unusual": 0, "possibly_unusual": 0})
        e["call_oi" if r["kind"] == "C" else "put_oi"] += r["oi"]
    for c in contracts:
        e = out[c["expiry"]]
        e["call_volume" if c["kind"] == "C" else "put_volume"] += c["volume"]
        e["unusual"] += c["unusual"]
        e["possibly_unusual"] += c["possibly_unusual"]
    result = sorted(out.values(), key=lambda e: e["expiry"])
    for e in result:
        e["put_call_volume"] = round(e["put_volume"] / e["call_volume"], 2) if e["call_volume"] else None
        if not show_oi:
            e["call_oi"] = e["put_oi"] = None
    return result


def _earnings(underlying: dict, session: date) -> dict | None:
    for key in ("earningsTimestampStart", "earningsTimestamp"):
        stamp = underlying.get(key)
        if not stamp:
            continue
        day = _et_date(datetime.fromtimestamp(stamp, timezone.utc))
        if session <= day <= session + timedelta(days=EARNINGS_HORIZON_DAYS):
            return {"date": day.isoformat(), "estimate": bool(underlying.get("isEarningsDateEstimate"))}
    return None


# ---------- the snapshot job ----------

def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _read_recent() -> dict:
    try:
        return json.loads((data_dir() / "recent.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def remember(symbol: str, now: datetime) -> None:
    """Note that this stock's card was opened, so the snapshot job covers it for a week."""
    recent = _read_recent()
    recent[symbol] = now.isoformat(timespec="seconds")
    cutoff = now - timedelta(days=RECENT_DAYS)
    keep = sorted(((s, t) for s, t in recent.items() if datetime.fromisoformat(t) >= cutoff),
                  key=lambda st: st[1], reverse=True)[:RECENT_MAX]
    _write_json(data_dir() / "recent.json", dict(keep))


def recent_symbols(now: datetime) -> list[str]:
    cutoff = now - timedelta(days=RECENT_DAYS)
    return [s for s, t in _read_recent().items() if datetime.fromisoformat(t) >= cutoff]


def expected_session(now: datetime) -> date:
    """The latest weekday session that has opened (holidays are caught later, by the chain itself)."""
    et = now.astimezone(ET)
    day = et.date()
    if day.weekday() < 5 and et.time() >= SESSION_OPEN_ET:
        return day
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def snapshot_due(symbol: str, now: datetime) -> bool:
    """No snapshot of the current session yet, and Yahoo still shows that session's starting OI."""
    session = expected_session(now)
    if now >= datetime.combine(_next_weekday(session), OI_UPDATE_ET, ET):
        return False                      # between ~06:30 ET and the open: too late for this session
    snap = load_snapshot(symbol)
    return not snap or snap.get("session") != session.isoformat()


_waiting: dict[str, float] = {}          # symbol -> monotonic time before which it is not retried


def run_snapshots(now: datetime | None = None) -> int:
    """Save the start-of-session OI for recently opened stocks that lack it. Returns how many."""
    from .upside import job_lock

    now = now or datetime.now(timezone.utc)
    due = [s for s in recent_symbols(now)
           if snapshot_due(s, now) and _waiting.get(s, 0.0) <= _time.monotonic()]
    if not due:
        return 0
    saved = 0
    with job_lock(data_dir() / "snapshot.lock") as mine:
        if not mine:
            return 0
        for symbol in due:
            chain = _quietly(fetch_chain, symbol)
            rows = chain["rows"] if chain else []
            session = session_of(rows)
            if session != expected_session(now) or oi_basis(rows, session, now) != "before":
                _waiting[symbol] = _time.monotonic() + RETRY_AFTER_S
                continue
            save_snapshot(symbol, session, rows, now)
            saved += 1
    logger.info("options snapshots: %d saved of %d due", saved, len(due))
    return saved


_started = False
_start_lock = threading.Lock()


def start_background() -> None:
    """Start this process's snapshot thread (once). Off in tests (OPTIONS_BACKGROUND=False)."""
    global _started
    if not settings.OPTIONS_BACKGROUND:
        return
    with _start_lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, daemon=True, name="options-snapshots").start()


def _loop() -> None:
    while True:
        try:
            run_snapshots()
        except Exception:
            logger.exception("options snapshots failed")
        _time.sleep(SNAPSHOT_EVERY_S)


# ---------- everything for one symbol ----------

def _quietly(func, *args):
    try:
        return func(*args)
    except Exception as exc:                     # a check that fails must not sink the whole card
        logger.warning("options: %s(%s) failed: %s", func.__name__, args[0], exc)
        return None


def activity(symbol: str, now: datetime | None = None, full: bool = False) -> dict:
    """The card's data; with full=True, the full page's instead (every traded contract and a
    summary per expiry, no short data)."""
    now = now or datetime.now(timezone.utc)
    with ThreadPoolExecutor(3) as pool:
        chain_f = pool.submit(cached_chain, symbol)
        occ_f = pool.submit(_quietly, fetch_occ, symbol)
        short_f = pool.submit(_quietly, fetch_short, symbol, now.astimezone(ET).date()) \
            if finra_enabled() and not full else None
        chain = chain_f.result()
        occ = occ_f.result()
        short = short_f.result() if short_f else None

    base = {"symbol": symbol, "fetched_at": now.isoformat(timespec="seconds"),
            "short": short}
    if chain is None:
        return {**base, "available": False, "reason": "No listed options"}
    _quietly(remember, symbol, now)
    snapshot = load_snapshot(symbol)
    result = analyze(chain["rows"], chain["underlying"], now, occ=occ or None, snapshot=snapshot, full=full)
    if not result["available"]:
        return {**base, **result}
    if result["oi_basis"] == "before":
        _quietly(save_snapshot, symbol, date.fromisoformat(result["session"]), chain["rows"], now)
    return {**base, **result}
