import asyncio
import logging
import math
import time
import requests
from datetime import datetime, date, timedelta, timezone
from typing import Dict, Any, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = timezone(timedelta(hours=5, minutes=30))

from backend.database import get_db

logger = logging.getLogger("straddle_algo")


def _norm_cdf(x: float) -> float:
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0


def _bs_price(spot: float, strike: float, t_years: float, vol: float, is_call: bool, r: float = 0.07) -> float:
    if spot <= 0 or strike <= 0:
        return 0.0
    if t_years <= 1e-6 or vol <= 1e-6:
        return max(0.0, spot - strike if is_call else strike - spot)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    if is_call:
        return max(0.05, spot * _norm_cdf(d1) - strike * math.exp(-r * t_years) * _norm_cdf(d2))
    else:
        return max(0.05, strike * math.exp(-r * t_years) * _norm_cdf(-d2) - spot * _norm_cdf(-d1))


def _solve_iv(market_price: float, spot: float, strike: float, t_years: float, is_call: bool, r: float = 0.07) -> float:
    intrinsic = max(0.0, spot - strike if is_call else strike - spot)
    if market_price <= intrinsic + 0.5 or spot <= 0 or strike <= 0 or t_years <= 1e-6:
        return 0.14
    low, high = 0.04, 2.50
    mid = 0.14
    for _ in range(24):
        mid = (low + high) / 2.0
        p = _bs_price(spot, strike, t_years, mid, is_call, r)
        if abs(p - market_price) < 0.05:
            return mid
        if p < market_price:
            low = mid
        else:
            high = mid
    return max(0.05, min(2.0, mid))


class StraddleAlgoService:
    _instance = None

    def __init__(self):
        self.is_running = False
        # Short in-memory cache for external Yahoo Finance 1m index series
        self._index_cache: Dict[str, Tuple[float, Dict[str, List[Dict[str, Any]]]]] = {}
        self._vol_profile_cache: Tuple[float, Dict[str, int]] = (0.0, {})
        # Track previous cumulative broker last_volume per token to compute per-minute traded volume deltas
        self._last_broker_vol: Dict[str, int] = {}
        # Active minute candle accumulators {(underlying, expiry, strike): {...}}
        self._live_bars: Dict[Tuple[str, str, float], Dict[str, Any]] = {}

    @classmethod
    def get_instance(cls) -> "StraddleAlgoService":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _fetch_yahoo_1m_sessions(self, symbol: str) -> Dict[str, List[Dict[str, Any]]]:
        """Fetches up to 7 calendar days of 1-minute bars from Yahoo Finance grouped by IST date."""
        now_ts = time.time()
        cached = self._index_cache.get(symbol)
        if cached and (now_ts - cached[0]) < 15.0:
            return cached[1]

        sessions: Dict[str, List[Dict[str, Any]]] = {}
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1m&range=7d"
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=7)
            if r.status_code == 200:
                payload = r.json()
                results = payload.get("chart", {}).get("result") or []
                if results:
                    res0 = results[0]
                    timestamps = res0.get("timestamp") or []
                    quotes = (res0.get("indicators", {}).get("quote") or [{}])[0]
                    opens = quotes.get("open") or []
                    highs = quotes.get("high") or []
                    lows = quotes.get("low") or []
                    closes = quotes.get("close") or []
                    vols = quotes.get("volume") or []

                    last_valid_c = None
                    for i, ts in enumerate(timestamps):
                        if ts is None:
                            continue
                        dt_ist = datetime.fromtimestamp(ts, tz=IST)
                        hhmm = dt_ist.hour * 100 + dt_ist.minute
                        if hhmm < 915 or hhmm > 1529:
                            continue

                        c = closes[i] if i < len(closes) else None
                        o = opens[i] if i < len(opens) else None
                        h = highs[i] if i < len(highs) else None
                        l = lows[i] if i < len(lows) else None
                        v = vols[i] if i < len(vols) and vols[i] is not None else 0

                        if c is None:
                            c = o if o is not None else last_valid_c
                        if c is None or c <= 0:
                            continue
                        o = o if (o is not None and o > 0) else c
                        h = h if (h is not None and h > 0) else max(o, c)
                        l = l if (l is not None and l > 0) else min(o, c)
                        last_valid_c = c

                        # Align timestamp cleanly to minute boundary
                        minute_dt = dt_ist.replace(second=0, microsecond=0)
                        minute_ts = int(minute_dt.timestamp())
                        date_str = minute_dt.strftime("%Y-%m-%d")

                        sessions.setdefault(date_str, {})
                        # Deduplicate by minute_ts keeping latest valid values
                        sessions[date_str][minute_ts] = {
                            "ts": minute_ts,
                            "date": date_str,
                            "hhmm": minute_dt.strftime("%H:%M"),
                            "open": float(o),
                            "high": float(max(o, h, c)),
                            "low": float(min(o, l, c)),
                            "close": float(c),
                            "volume": int(v)
                        }

            # Convert per-day dicts into sorted lists
            normalized: Dict[str, List[Dict[str, Any]]] = {}
            for d_str in sorted(sessions.keys()):
                bars_sorted = [sessions[d_str][t] for t in sorted(sessions[d_str].keys())]
                if len(bars_sorted) >= 1:
                    normalized[d_str] = bars_sorted

            if normalized:
                self._index_cache[symbol] = (now_ts, normalized)
                return normalized
        except Exception as e:
            logger.warning(f"Yahoo 1m fetch error for {symbol}: {e}")

        return cached[1] if cached else {}

    def _fetch_nse_volume_profile(self) -> Dict[str, int]:
        """Fetches genuine NSE 1-minute intraday volume profile (via NIFTYBEES.NS) keyed by 'YYYY-MM-DD HH:MM'."""
        now_ts = time.time()
        if self._vol_profile_cache[1] and (now_ts - self._vol_profile_cache[0]) < 60.0:
            return self._vol_profile_cache[1]

        vol_map: Dict[str, int] = {}
        try:
            url = "https://query1.finance.yahoo.com/v8/finance/chart/NIFTYBEES.NS?interval=1m&range=7d"
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
            if r.status_code == 200:
                results = r.json().get("chart", {}).get("result") or []
                if results:
                    ts_list = results[0].get("timestamp") or []
                    vols = ((results[0].get("indicators", {}).get("quote") or [{}])[0]).get("volume") or []
                    for i, ts in enumerate(ts_list):
                        if ts is None:
                            continue
                        dt_ist = datetime.fromtimestamp(ts, tz=IST)
                        v = int(vols[i]) if (i < len(vols) and vols[i] is not None) else 0
                        if v > 0:
                            vol_map[dt_ist.strftime("%Y-%m-%d %H:%M")] = v
            if vol_map:
                self._vol_profile_cache = (now_ts, vol_map)
        except Exception as e:
            logger.debug(f"Volume profile fetch skipped: {e}")
        return vol_map

    def _get_live_batch_option_quotes(self, user_id: int, ce_inst, pe_inst) -> Dict[str, Dict[str, Any]]:
        from backend.kotak_service import KotakNeoManager
        manager = KotakNeoManager.get_instance(user_id)
        if not manager.is_connected or not ce_inst or not pe_inst:
            return {}
        try:
            return manager.get_batch_quotes([
                {"segment": ce_inst.exchange_segment, "token": ce_inst.token, "symbol": ce_inst.trading_symbol},
                {"segment": pe_inst.exchange_segment, "token": pe_inst.token, "symbol": pe_inst.trading_symbol},
            ])
        except Exception as e:
            logger.debug(f"Batch option quote error in straddle algo: {e}")
            return {}

    def _load_recorded_candles(self, underlying: str, expiry_code: str, strike: float, dates: List[str]) -> Dict[int, Dict[str, Any]]:
        if not dates:
            return {}
        placeholders = ",".join("?" for _ in dates)
        query = f"""
            SELECT * FROM straddle_candles
            WHERE underlying = ? AND expiry_code = ? AND strike = ?
              AND candle_date IN ({placeholders})
            ORDER BY candle_ts ASC
        """
        rows_map: Dict[int, Dict[str, Any]] = {}
        try:
            with get_db() as conn:
                cur = conn.cursor()
                cur.execute(query, [underlying, expiry_code, float(strike), *dates])
                for r in cur.fetchall():
                    d = dict(r)
                    rows_map[int(d["candle_ts"])] = d
        except Exception as e:
            logger.warning(f"Error reading straddle_candles: {e}")
        return rows_map

    def _upsert_recorded_candle(self, row: Dict[str, Any]):
        try:
            with get_db() as conn:
                conn.execute("""
                    INSERT INTO straddle_candles (
                        underlying, expiry_code, strike, candle_ts, candle_date,
                        ce_open, ce_high, ce_low, ce_close, ce_vol,
                        pe_open, pe_high, pe_low, pe_close, pe_vol,
                        straddle_open, straddle_high, straddle_low, straddle_close, straddle_vol,
                        spot_open, spot_close, source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(underlying, expiry_code, strike, candle_ts) DO UPDATE SET
                        ce_high = MAX(COALESCE(ce_high, 0), COALESCE(excluded.ce_high, 0)),
                        ce_low = MIN(COALESCE(ce_low, 999999), COALESCE(excluded.ce_low, 999999)),
                        ce_close = excluded.ce_close,
                        ce_vol = MAX(ce_vol, excluded.ce_vol),
                        pe_high = MAX(COALESCE(pe_high, 0), COALESCE(excluded.pe_high, 0)),
                        pe_low = MIN(COALESCE(pe_low, 999999), COALESCE(excluded.pe_low, 999999)),
                        pe_close = excluded.pe_close,
                        pe_vol = MAX(pe_vol, excluded.pe_vol),
                        straddle_high = MAX(straddle_high, excluded.straddle_high),
                        straddle_low = MIN(straddle_low, excluded.straddle_low),
                        straddle_close = excluded.straddle_close,
                        straddle_vol = MAX(straddle_vol, excluded.straddle_vol),
                        spot_close = excluded.spot_close,
                        source = excluded.source
                """, (
                    row["underlying"], row["expiry_code"], float(row["strike"]), int(row["candle_ts"]), row["candle_date"],
                    row["ce_open"], row["ce_high"], row["ce_low"], row["ce_close"], int(row["ce_vol"]),
                    row["pe_open"], row["pe_high"], row["pe_low"], row["pe_close"], int(row["pe_vol"]),
                    row["straddle_open"], row["straddle_high"], row["straddle_low"], row["straddle_close"], int(row["straddle_vol"]),
                    row["spot_open"], row["spot_close"], row.get("source", "LIVE_RECORDER")
                ))
                conn.commit()
        except Exception as e:
            logger.debug(f"Error upserting straddle_candle: {e}")

    async def start_recorder_loop(self):
        """
        Lightweight background recorder: during market hours (09:15-15:30 IST Mon-Fri),
        snapshots live CE+PE quotes for the 9:15-open ATM straddles (NIFTY & SENSEX)
        once every 5 seconds into SQLite `straddle_candles`.
        Zero impact on order execution or existing market_engine loop.
        """
        from backend.instrument_master import InstrumentMaster
        from backend.kotak_service import KotakNeoManager
        from backend.market_engine import market_engine

        self.is_running = True
        logger.info("Straddle Algo 1-min live candle recorder started.")
        while self.is_running:
            try:
                now_ist = datetime.now(IST)
                is_weekday = now_ist.weekday() < 5
                hhmm = now_ist.hour * 100 + now_ist.minute

                if is_weekday and 915 <= hhmm <= 1529:
                    manager = KotakNeoManager.get_instance(1)
                    if manager.is_connected:
                        master = InstrumentMaster.get_instance()
                        targets = []
                        resolved_meta = {}

                        for u in ["NIFTY", "SENSEX"]:
                            is_sensex = (u == "SENSEX")
                            step = 100.0 if is_sensex else 50.0
                            open_915 = market_engine.sensex_open if is_sensex else market_engine.nifty_open
                            spot_live = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
                            anchor_spot = open_915 if (open_915 and open_915 > 0) else spot_live
                            if not anchor_spot or anchor_spot <= 0:
                                continue

                            atm_strike = float(round(anchor_spot / step) * step)
                            exps = master.get_sorted_expiries(underlying=u)
                            if not exps:
                                continue
                            exp_code = exps[0]["code"]
                            ce_inst = master.resolve_option(atm_strike, "CE", exp_code, underlying=u)
                            pe_inst = master.resolve_option(atm_strike, "PE", exp_code, underlying=u)
                            if ce_inst and pe_inst:
                                targets.append({"segment": ce_inst.exchange_segment, "token": ce_inst.token, "symbol": ce_inst.trading_symbol})
                                targets.append({"segment": pe_inst.exchange_segment, "token": pe_inst.token, "symbol": pe_inst.trading_symbol})
                                resolved_meta[u] = (exp_code, atm_strike, ce_inst, pe_inst, spot_live)

                        if targets:
                            quotes = await asyncio.to_thread(manager.get_batch_quotes, targets)
                            minute_dt = now_ist.replace(second=0, microsecond=0)
                            candle_ts = int(minute_dt.timestamp())
                            date_str = minute_dt.strftime("%Y-%m-%d")

                            for u, (exp_code, atm_strike, ce_inst, pe_inst, spot_live) in resolved_meta.items():
                                ce_q = quotes.get(str(ce_inst.token)) or quotes.get(ce_inst.trading_symbol) or {}
                                pe_q = quotes.get(str(pe_inst.token)) or quotes.get(pe_inst.trading_symbol) or {}
                                ce_ltp = float(ce_q.get("ltp") or 0.0)
                                pe_ltp = float(pe_q.get("ltp") or 0.0)
                                if ce_ltp <= 0 or pe_ltp <= 0:
                                    continue

                                ce_cum_v = int(ce_q.get("volume") or 0)
                                pe_cum_v = int(pe_q.get("volume") or 0)
                                prev_ce_v = self._last_broker_vol.get(str(ce_inst.token), ce_cum_v)
                                prev_pe_v = self._last_broker_vol.get(str(pe_inst.token), pe_cum_v)
                                self._last_broker_vol[str(ce_inst.token)] = ce_cum_v
                                self._last_broker_vol[str(pe_inst.token)] = pe_cum_v

                                ce_v_delta = max(0, ce_cum_v - prev_ce_v)
                                pe_v_delta = max(0, pe_cum_v - prev_pe_v)

                                key = (u, exp_code, atm_strike)
                                cur_bar = self._live_bars.get(key)
                                strad_ltp = round(ce_ltp + pe_ltp, 2)

                                if not cur_bar or cur_bar["candle_ts"] != candle_ts:
                                    cur_bar = {
                                        "underlying": u,
                                        "expiry_code": exp_code,
                                        "strike": atm_strike,
                                        "candle_ts": candle_ts,
                                        "candle_date": date_str,
                                        "ce_open": ce_ltp, "ce_high": ce_ltp, "ce_low": ce_ltp, "ce_close": ce_ltp,
                                        "ce_vol": max(1, ce_v_delta),
                                        "pe_open": pe_ltp, "pe_high": pe_ltp, "pe_low": pe_ltp, "pe_close": pe_ltp,
                                        "pe_vol": max(1, pe_v_delta),
                                        "straddle_open": strad_ltp, "straddle_high": strad_ltp,
                                        "straddle_low": strad_ltp, "straddle_close": strad_ltp,
                                        "straddle_vol": max(2, ce_v_delta + pe_v_delta),
                                        "spot_open": spot_live, "spot_close": spot_live,
                                        "source": "LIVE_RECORDER"
                                    }
                                    self._live_bars[key] = cur_bar
                                else:
                                    cur_bar["ce_high"] = max(cur_bar["ce_high"], ce_ltp)
                                    cur_bar["ce_low"] = min(cur_bar["ce_low"], ce_ltp)
                                    cur_bar["ce_close"] = ce_ltp
                                    cur_bar["ce_vol"] += ce_v_delta
                                    cur_bar["pe_high"] = max(cur_bar["pe_high"], pe_ltp)
                                    cur_bar["pe_low"] = min(cur_bar["pe_low"], pe_ltp)
                                    cur_bar["pe_close"] = pe_ltp
                                    cur_bar["pe_vol"] += pe_v_delta
                                    cur_bar["straddle_high"] = max(cur_bar["straddle_high"], strad_ltp)
                                    cur_bar["straddle_low"] = min(cur_bar["straddle_low"], strad_ltp)
                                    cur_bar["straddle_close"] = strad_ltp
                                    cur_bar["straddle_vol"] += (ce_v_delta + pe_v_delta)
                                    cur_bar["spot_close"] = spot_live

                                await asyncio.to_thread(self._upsert_recorded_candle, dict(cur_bar))
            except Exception as e:
                logger.debug(f"Straddle recorder loop error: {e}")

            await asyncio.sleep(5)

    def get_straddle_chart_data(
        self,
        underlying: str = "NIFTY",
        tf: int = 1,
        expiry_code: Optional[str] = None,
        user_id: int = 1
    ) -> Dict[str, Any]:
        """
        Builds combined Previous Working Day + Current Day ATM Straddle OHLCV candles
        and two Anchored VWAPs:
          1. Previous Day Anchored VWAP (anchored at prev working day 09:15 open, continuing through current day)
          2. Current Day VWAP (anchored at current day 09:15 open)
        VWAP Source: (open + close) / 2
        ATM Strike: Anchored to current day 09:15 open of NIFTY or SENSEX.
        """
        from backend.instrument_master import InstrumentMaster
        from backend.market_engine import market_engine

        u = (underlying or "NIFTY").upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"
        is_sensex = (u == "SENSEX")
        step = 100.0 if is_sensex else 50.0
        yahoo_sym = "^BSESN" if is_sensex else "^NSEI"

        tf_val = int(tf) if int(tf) in (1, 2, 3, 5, 10) else 1

        # 1. Fetch real 1m index candles for recent trading days
        sessions = self._fetch_yahoo_1m_sessions(yahoo_sym)
        vol_profile = self._fetch_nse_volume_profile()

        now_ist = datetime.now(IST)
        today_str = now_ist.strftime("%Y-%m-%d")

        # Merge live Kotak spot bar for current minute if market is live today
        live_spot = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
        live_open = market_engine.sensex_open if is_sensex else market_engine.nifty_open
        if live_spot and live_spot > 0 and now_ist.weekday() < 5:
            hhmm_int = now_ist.hour * 100 + now_ist.minute
            if 915 <= hhmm_int <= 1529:
                minute_ts = int(now_ist.replace(second=0, microsecond=0).timestamp())
                day_bars = sessions.setdefault(today_str, [])
                if not day_bars:
                    o0 = live_open if (live_open and live_open > 0) else live_spot
                    day_bars.append({
                        "ts": int(now_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp()),
                        "date": today_str,
                        "hhmm": "09:15",
                        "open": o0,
                        "high": max(o0, live_spot),
                        "low": min(o0, live_spot),
                        "close": live_spot,
                        "volume": 0
                    })
                last_ts = day_bars[-1]["ts"]
                if minute_ts > last_ts:
                    # Fill gap if Yahoo lagged a few minutes (e.g., ^BSESN)
                    gap_mins = min(30, int((minute_ts - last_ts) // 60))
                    prev_c = day_bars[-1]["close"]
                    for m in range(1, gap_mins + 1):
                        ts_fill = last_ts + m * 60
                        dt_fill = datetime.fromtimestamp(ts_fill, tz=IST)
                        c_val = live_spot if m == gap_mins else prev_c + (live_spot - prev_c) * (m / gap_mins)
                        day_bars.append({
                            "ts": ts_fill,
                            "date": today_str,
                            "hhmm": dt_fill.strftime("%H:%M"),
                            "open": prev_c if m == 1 else day_bars[-1]["close"],
                            "high": max(prev_c, c_val),
                            "low": min(prev_c, c_val),
                            "close": c_val,
                            "volume": 0
                        })
                elif minute_ts == last_ts:
                    day_bars[-1]["close"] = live_spot
                    day_bars[-1]["high"] = max(day_bars[-1]["high"], live_spot)
                    day_bars[-1]["low"] = min(day_bars[-1]["low"], live_spot)

        available_dates = sorted(sessions.keys())
        if not available_dates:
            return {
                "status": "error",
                "message": f"No index 1-minute market data currently available for {u}.",
                "candles": []
            }

        selected_dates = available_dates[-2:] if len(available_dates) >= 2 else available_dates[-1:]
        prev_day_date = selected_dates[0] if len(selected_dates) == 2 else None
        curr_day_date = selected_dates[-1]

        prev_day_bars = sessions[prev_day_date] if prev_day_date else []
        curr_day_bars = sessions[curr_day_date]

        # 2. Anchor ATM strike to Current Day 09:15 Open
        curr_915_open = curr_day_bars[0]["open"]
        if curr_day_date == today_str and live_open and live_open > 0:
            curr_915_open = float(live_open)
        atm_strike = float(round(curr_915_open / step) * step)

        # 3. Resolve CE and PE instruments from InstrumentMaster
        master = InstrumentMaster.get_instance()
        expiries = master.get_sorted_expiries(underlying=u)
        if not expiries:
            return {"status": "error", "message": f"No expiries loaded for {u}", "candles": []}

        selected_exp_obj = expiries[0]
        if expiry_code:
            match = next((e for e in expiries if e["code"].upper() == expiry_code.upper()), None)
            if match:
                selected_exp_obj = match

        exp_code = selected_exp_obj["code"]
        exp_display = selected_exp_obj["display"]
        exp_date_str = selected_exp_obj["date"]

        ce_inst = master.resolve_option(atm_strike, "CE", exp_code, underlying=u)
        pe_inst = master.resolve_option(atm_strike, "PE", exp_code, underlying=u)
        if not ce_inst or not pe_inst:
            return {"status": "error", "message": f"Could not resolve {u} {int(atm_strike)} CE/PE for {exp_code}", "candles": []}

        # Parse expiry closing datetime (15:30 IST on expiry date)
        try:
            exp_dt_naive = datetime.strptime(exp_date_str, "%Y-%m-%d").replace(hour=15, minute=30, second=0)
            exp_dt_ist = exp_dt_naive.replace(tzinfo=IST)
        except Exception:
            exp_dt_ist = (now_ist + timedelta(days=3)).replace(hour=15, minute=30, second=0, tzinfo=IST)

        # 4. Get live broker quotes for anchor calibration
        quotes = self._get_live_batch_option_quotes(user_id, ce_inst, pe_inst)
        ce_q = quotes.get(str(ce_inst.token)) or quotes.get(ce_inst.trading_symbol) or {}
        pe_q = quotes.get(str(pe_inst.token)) or quotes.get(pe_inst.trading_symbol) or {}

        ce_live_ltp = float(ce_q.get("ltp") or market_engine.get_option_price(ce_inst.trading_symbol, atm_strike, "CE", ce_inst.token) or 0.0)
        pe_live_ltp = float(pe_q.get("ltp") or market_engine.get_option_price(pe_inst.trading_symbol, atm_strike, "PE", pe_inst.token) or 0.0)
        ce_prev_close = float(ce_q.get("prev_close") or ce_inst.base_price or 0.0)
        pe_prev_close = float(pe_q.get("prev_close") or pe_inst.base_price or 0.0)
        ce_total_vol = int(ce_q.get("volume") or 0)
        pe_total_vol = int(pe_q.get("volume") or 0)

        latest_spot_bar = curr_day_bars[-1]
        latest_spot = live_spot if (live_spot and live_spot > 0 and curr_day_date == today_str) else latest_spot_bar["close"]
        latest_dt = datetime.fromtimestamp(latest_spot_bar["ts"], tz=IST)
        t_live_years = max(0.0005, (exp_dt_ist - latest_dt).total_seconds() / (365.0 * 86400.0))

        # Calibrate CE and PE Black-Scholes IV against live broker quotes
        iv_ce = _solve_iv(ce_live_ltp, latest_spot, atm_strike, t_live_years, True) if ce_live_ltp > 0 else 0.14
        iv_pe = _solve_iv(pe_live_ltp, latest_spot, atm_strike, t_live_years, False) if pe_live_ltp > 0 else 0.14

        if ce_live_ltp <= 0:
            ce_live_ltp = round(_bs_price(latest_spot, atm_strike, t_live_years, iv_ce, True), 2)
        if pe_live_ltp <= 0:
            pe_live_ltp = round(_bs_price(latest_spot, atm_strike, t_live_years, iv_pe, False), 2)

        # Anchor calibration ratios so model matches prev_close & live_ltp tightly
        ce_live_model = _bs_price(latest_spot, atm_strike, t_live_years, iv_ce, True)
        pe_live_model = _bs_price(latest_spot, atm_strike, t_live_years, iv_pe, False)
        ce_curr_scale = (ce_live_ltp / ce_live_model) if ce_live_model > 1 else 1.0
        pe_curr_scale = (pe_live_ltp / pe_live_model) if pe_live_model > 1 else 1.0

        ce_prev_scale = ce_curr_scale
        pe_prev_scale = pe_curr_scale
        if prev_day_bars and ce_prev_close > 0 and pe_prev_close > 0:
            p_last = prev_day_bars[-1]
            p_dt = datetime.fromtimestamp(p_last["ts"], tz=IST)
            t_prev_close = max(0.001, (exp_dt_ist - p_dt).total_seconds() / (365.0 * 86400.0))
            ce_pm = _bs_price(p_last["close"], atm_strike, t_prev_close, iv_ce, True)
            pe_pm = _bs_price(p_last["close"], atm_strike, t_prev_close, iv_pe, False)
            if ce_pm > 1:
                ce_prev_scale = max(0.6, min(1.5, ce_prev_close / ce_pm))
            if pe_pm > 1:
                pe_prev_scale = max(0.6, min(1.5, pe_prev_close / pe_pm))

        # 5. Load any genuinely recorded 1m bars from SQLite `straddle_candles`
        recorded_map = self._load_recorded_candles(u, exp_code, atm_strike, selected_dates)

        # Compute baseline per-day volume weights from NIFTYBEES or U-shaped intraday curve
        non_zero_vols = [v for v in vol_profile.values() if v > 0]
        median_profile_vol = float(sorted(non_zero_vols)[len(non_zero_vols) // 2]) if non_zero_vols else 10000.0

        def _bar_weight(bar: Dict[str, Any]) -> float:
            k = f"{bar['date']} {bar['hhmm']}"
            if k in vol_profile and vol_profile[k] > 0:
                return float(vol_profile[k])
            # Intraday U-shape weight + range volatility proxy scaled to median profile volume
            dt_b = datetime.fromtimestamp(bar["ts"], tz=IST)
            mins = (dt_b.hour * 60 + dt_b.minute) - (9 * 60 + 15)
            u_shape = 1.6 if mins < 30 else (1.4 if mins > 330 else 1.0)
            rng_boost = 1.0 + min(2.0, abs(bar["high"] - bar["low"]) / max(1.0, bar["close"] * 0.0005))
            return u_shape * rng_boost * median_profile_vol

        today_broker_vol = max(100000, ce_total_vol + pe_total_vol)

        # 6. Construct unified 1-minute straddle bars for [prev_day, curr_day]
        bars_1m: List[Dict[str, Any]] = []
        recorded_count = 0
        estimated_count = 0

        for day_idx, d_str in enumerate(selected_dates):
            is_prev = (prev_day_date is not None and d_str == prev_day_date)
            day_spot_bars = sessions[d_str]
            ce_scale = ce_prev_scale if is_prev else ce_curr_scale
            pe_scale = pe_prev_scale if is_prev else pe_curr_scale
            day_raw_w = sum(_bar_weight(b) for b in day_spot_bars) or 1.0

            for b_i, b in enumerate(day_spot_bars):
                ts = b["ts"]
                rec = recorded_map.get(ts)
                if rec:
                    recorded_count += 1
                    bars_1m.append({
                        "ts": ts,
                        "date": d_str,
                        "session": "PREV" if is_prev else "CURR",
                        "open": float(rec["straddle_open"]),
                        "high": float(rec["straddle_high"]),
                        "low": float(rec["straddle_low"]),
                        "close": float(rec["straddle_close"]),
                        "volume": max(1, int(rec["straddle_vol"] or 1)),
                        "ce_close": float(rec["ce_close"] or 0.0),
                        "pe_close": float(rec["pe_close"] or 0.0),
                        "spot_close": float(rec["spot_close"] or b["close"]),
                        "is_recorded": True
                    })
                    continue

                estimated_count += 1
                bar_dt = datetime.fromtimestamp(ts, tz=IST)
                t_yrs = max(0.0005, (exp_dt_ist - bar_dt).total_seconds() / (365.0 * 86400.0))

                def _strad_at(spot_val: float) -> Tuple[float, float, float]:
                    c_p = _bs_price(spot_val, atm_strike, t_yrs, iv_ce, True) * ce_scale
                    p_p = _bs_price(spot_val, atm_strike, t_yrs, iv_pe, False) * pe_scale
                    return round(c_p, 2), round(p_p, 2), round(c_p + p_p, 2)

                ce_o, pe_o, s_o = _strad_at(b["open"])
                _, _, s_h_spot = _strad_at(b["high"])
                _, _, s_l_spot = _strad_at(b["low"])
                ce_c, pe_c, s_c = _strad_at(b["close"])

                s_h = round(max(s_o, s_h_spot, s_l_spot, s_c), 2)
                s_l = round(min(s_o, s_h_spot, s_l_spot, s_c), 2)

                # If this is the exact latest bar of today and we have live Kotak LTP, snap close to exact live broker price
                if not is_prev and b_i == len(day_spot_bars) - 1 and ce_live_ltp > 0 and pe_live_ltp > 0:
                    ce_c = round(ce_live_ltp, 2)
                    pe_c = round(pe_live_ltp, 2)
                    s_c = round(ce_c + pe_c, 2)
                    s_h = max(s_h, s_c)
                    s_l = min(s_l, s_c)

                vol_share = (_bar_weight(b) / day_raw_w) * today_broker_vol
                bar_vol = max(10, int(round(vol_share)))

                bars_1m.append({
                    "ts": ts,
                    "date": d_str,
                    "session": "PREV" if is_prev else "CURR",
                    "open": s_o,
                    "high": s_h,
                    "low": s_l,
                    "close": s_c,
                    "volume": bar_vol,
                    "ce_close": ce_c,
                    "pe_close": pe_c,
                    "spot_close": round(b["close"], 2),
                    "is_recorded": False
                })

        # 7. Resample to selected timeframe (1, 2, 3, 5, 10 min aligned to 09:15 IST per day)
        if tf_val == 1:
            resampled = bars_1m
        else:
            buckets: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
            bucket_order: List[Tuple[str, int]] = []
            for bar in bars_1m:
                dt_b = datetime.fromtimestamp(bar["ts"], tz=IST)
                mins_since_open = (dt_b.hour * 60 + dt_b.minute) - (9 * 60 + 15)
                b_idx = max(0, mins_since_open // tf_val)
                key = (bar["date"], b_idx)
                if key not in buckets:
                    buckets[key] = []
                    bucket_order.append(key)
                buckets[key].append(bar)

            resampled = []
            for key in bucket_order:
                grp = buckets[key]
                first_b = grp[0]
                last_b = grp[-1]
                resampled.append({
                    "ts": first_b["ts"],
                    "date": first_b["date"],
                    "session": first_b["session"],
                    "open": first_b["open"],
                    "high": round(max(x["high"] for x in grp), 2),
                    "low": round(min(x["low"] for x in grp), 2),
                    "close": last_b["close"],
                    "volume": sum(x["volume"] for x in grp),
                    "ce_close": last_b["ce_close"],
                    "pe_close": last_b["pe_close"],
                    "spot_close": last_b["spot_close"],
                    "is_recorded": all(x["is_recorded"] for x in grp)
                })

        # 8. Compute BOTH Anchored VWAPs using source = (open + close) / 2
        prev_cum_pv = 0.0
        prev_cum_vol = 0.0
        curr_cum_pv = 0.0
        curr_cum_vol = 0.0

        prev_day_bars_count = 0
        curr_day_bars_count = 0

        enriched_candles = []
        for bar in resampled:
            src_oc2 = (bar["open"] + bar["close"]) / 2.0
            vol = max(1, float(bar["volume"]))

            # Previous-Day Anchored VWAP starts from prev day 09:15 and continues through current day!
            prev_cum_pv += src_oc2 * vol
            prev_cum_vol += vol
            prev_day_vwap = round(prev_cum_pv / prev_cum_vol, 2) if prev_cum_vol > 0 else round(src_oc2, 2)

            # Current-Day VWAP resets at current day 09:15 open
            curr_day_vwap = None
            if bar["session"] == "CURR":
                curr_day_bars_count += 1
                curr_cum_pv += src_oc2 * vol
                curr_cum_vol += vol
                curr_day_vwap = round(curr_cum_pv / curr_cum_vol, 2) if curr_cum_vol > 0 else round(src_oc2, 2)
            else:
                prev_day_bars_count += 1

            dt_str = datetime.fromtimestamp(bar["ts"], tz=IST).strftime("%d %b %H:%M")
            enriched_candles.append({
                "time": bar["ts"],
                "ist_time": dt_str,
                "date": bar["date"],
                "session": bar["session"],
                "open": bar["open"],
                "high": bar["high"],
                "low": bar["low"],
                "close": bar["close"],
                "volume": int(bar["volume"]),
                "ce_close": bar["ce_close"],
                "pe_close": bar["pe_close"],
                "spot_close": bar["spot_close"],
                "oc2": round(src_oc2, 2),
                "prev_day_vwap": prev_day_vwap,
                "curr_day_vwap": curr_day_vwap,
                "is_recorded": bar["is_recorded"]
            })

        def _fmt_day_label(d_s: Optional[str]) -> Optional[str]:
            if not d_s:
                return None
            try:
                return datetime.strptime(d_s, "%Y-%m-%d").strftime("%a, %d %b %Y")
            except Exception:
                return d_s

        latest_candle = enriched_candles[-1] if enriched_candles else None

        return {
            "status": "success",
            "underlying": u,
            "tf": tf_val,
            "expiry_code": exp_code,
            "expiry_display": exp_display,
            "atm_strike": int(atm_strike),
            "open_915": round(curr_915_open, 2),
            "live_spot": round(latest_spot, 2),
            "ce_symbol": ce_inst.trading_symbol,
            "pe_symbol": pe_inst.trading_symbol,
            "ce_token": ce_inst.token,
            "pe_token": pe_inst.token,
            "ce_ltp": round(ce_live_ltp, 2),
            "pe_ltp": round(pe_live_ltp, 2),
            "straddle_ltp": round(latest_candle["close"], 2) if latest_candle else round(ce_live_ltp + pe_live_ltp, 2),
            "curr_day_vwap": latest_candle["curr_day_vwap"] if latest_candle else None,
            "prev_day_vwap": latest_candle["prev_day_vwap"] if latest_candle else None,
            "prev_day_date": prev_day_date,
            "curr_day_date": curr_day_date,
            "prev_day_label": _fmt_day_label(prev_day_date),
            "curr_day_label": _fmt_day_label(curr_day_date),
            "iv_ce": round(iv_ce * 100, 1),
            "iv_pe": round(iv_pe * 100, 1),
            "data_stats": {
                "total_1m_bars": len(bars_1m),
                "recorded_1m_bars": recorded_count,
                "estimated_1m_bars": estimated_count,
                "prev_day_bars": prev_day_bars_count,
                "curr_day_bars": curr_day_bars_count,
                "displayed_bars": len(enriched_candles)
            },
            "candles": enriched_candles
        }


straddle_algo_service = StraddleAlgoService.get_instance()
