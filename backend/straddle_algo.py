import asyncio
import logging
import math
import threading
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
        # Locks per underlying to make 1m close evaluation + manual trades strictly atomic
        self._algo_locks: Dict[str, threading.Lock] = {
            "NIFTY": threading.Lock(),
            "SENSEX": threading.Lock()
        }
        # Cached VWAP baseline sums prior to the active minute for instant 1s live WS VWAP calculation
        self._vwap_bases: Dict[str, Dict[str, Any]] = {}
        # Frozen past estimated 1m bars so morning/prev-day VWAP never shifts retroactively on live ticks
        self._frozen_est_bars: Dict[Tuple[str, str, float, str, int], Dict[str, Any]] = {}
        # Latest live WebSocket snapshot payload per underlying (read every 0.5s by MarketEngine WS loop)
        self._live_ws_snapshot: Dict[str, Dict[str, Any]] = {}
        self._last_eval_wall: float = 0.0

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
        if (not manager.is_connected and not manager.consumer_key) or not ce_inst or not pe_inst:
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

    def get_live_ws_snapshot(self) -> Dict[str, Any]:
        """Returns lightweight O(1) dictionary snapshot for WebSocket MARKET_TICK broadcasts."""
        return dict(self._live_ws_snapshot)

    def _refresh_ws_meta(self, underlying: str, cur_bar: Optional[Dict[str, Any]] = None, ce_ltp: float = 0.0, pe_ltp: float = 0.0):
        """Updates self._live_ws_snapshot[underlying] with live ticks, VWAPs, and latest trade/log IDs."""
        u = underlying.upper()
        try:
            with get_db() as conn:
                cfg_row = conn.execute("SELECT * FROM straddle_algo_config WHERE underlying = ?", (u,)).fetchone()
                cfg = dict(cfg_row) if cfg_row else {}
                last_log = conn.execute("SELECT MAX(id) FROM straddle_algo_logs WHERE underlying = ?", (u,)).fetchone()
                last_trd = conn.execute("SELECT MAX(id) FROM straddle_algo_trades WHERE underlying = ?", (u,)).fetchone()
                open_trd = conn.execute("SELECT id, side, entry_straddle_price, quantity FROM straddle_algo_trades WHERE underlying = ? AND status = 'OPEN' ORDER BY id DESC LIMIT 1", (u,)).fetchone()
                closed_pnl_row = conn.execute("SELECT COALESCE(SUM(realized_pnl), 0) FROM straddle_algo_trades WHERE underlying = ? AND status = 'CLOSED'", (u,)).fetchone()
        except Exception:
            cfg = {}
            last_log = last_trd = open_trd = closed_pnl_row = None

        last_log_id = int(last_log[0] or 0) if last_log else 0
        last_trade_id = int(last_trd[0] or 0) if last_trd else 0
        realized = round(float(closed_pnl_row[0] or 0.0), 2) if closed_pnl_row else 0.0

        strad_ltp = round(ce_ltp + pe_ltp, 2) if (ce_ltp > 0 and pe_ltp > 0) else (float(cur_bar["straddle_close"]) if cur_bar else 0.0)
        unrealized = 0.0
        if open_trd and strad_ltp > 0:
            en_p = float(open_trd["entry_straddle_price"] or 0.0)
            qty = int(open_trd["quantity"] or 0)
            unrealized = round(((en_p - strad_ltp) if open_trd["side"] == "SELL" else (strad_ltp - en_p)) * qty, 2)

        # Compute instant live curr_day_vwap and prev_day_vwap using cached base sums + active bar
        curr_vwap = None
        prev_vwap = None
        base = self._vwap_bases.get(u)
        if cur_bar and base:
            oc2 = (float(cur_bar["straddle_open"]) + float(cur_bar["straddle_close"])) / 2.0
            vol = max(1.0, float(cur_bar.get("straddle_vol") or 1))
            if base.get("last_ts") == cur_bar["candle_ts"]:
                c_pv = base["curr_pv_before"] + oc2 * vol
                c_v = base["curr_vol_before"] + vol
                p_pv = base["prev_pv_before"] + oc2 * vol
                p_v = base["prev_vol_before"] + vol
            else:
                c_pv = base["curr_pv_total"] + oc2 * vol
                c_v = base["curr_vol_total"] + vol
                p_pv = base["prev_pv_total"] + oc2 * vol
                p_v = base["prev_vol_total"] + vol
            curr_vwap = round(c_pv / c_v, 2) if c_v > 0 else round(oc2, 2)
            prev_vwap = round(p_pv / p_v, 2) if p_v > 0 else round(oc2, 2)

        prev_snap = self._live_ws_snapshot.get(u, {})
        self._live_ws_snapshot[u] = {
            "underlying": u,
            "expiry_code": cur_bar["expiry_code"] if cur_bar else prev_snap.get("expiry_code", ""),
            "atm_strike": int(cur_bar["strike"]) if cur_bar else prev_snap.get("atm_strike", 0),
            "ce_ltp": round(ce_ltp, 2) if ce_ltp > 0 else prev_snap.get("ce_ltp", 0.0),
            "pe_ltp": round(pe_ltp, 2) if pe_ltp > 0 else prev_snap.get("pe_ltp", 0.0),
            "straddle_ltp": strad_ltp or prev_snap.get("straddle_ltp", 0.0),
            "curr_day_vwap": curr_vwap if curr_vwap is not None else prev_snap.get("curr_day_vwap"),
            "prev_day_vwap": prev_vwap if prev_vwap is not None else prev_snap.get("prev_day_vwap"),
            "live_bar": {
                "time": int(cur_bar["candle_ts"]),
                "open": float(cur_bar["straddle_open"]),
                "high": float(cur_bar["straddle_high"]),
                "low": float(cur_bar["straddle_low"]),
                "close": float(cur_bar["straddle_close"]),
                "volume": int(cur_bar["straddle_vol"]),
                "ce_close": float(cur_bar["ce_close"]),
                "pe_close": float(cur_bar["pe_close"]),
                "spot_close": float(cur_bar.get("spot_close") or 0.0)
            } if cur_bar else prev_snap.get("live_bar"),
            "config": cfg,
            "pnl": {
                "realized": realized,
                "unrealized": unrealized,
                "total": round(realized + unrealized, 2)
            },
            "last_log_id": last_log_id,
            "last_trade_id": last_trade_id,
            "updated_at": time.time()
        }

    async def start_recorder_loop(self):
        """
        High-frequency background recorder + autonomous Straddle Algo engine:
        1. During market hours (09:15-15:30 IST Mon-Fri), fetches live Nifty/Sensex + CE/PE quotes
           in ONE batch request every 1 second, pushing live prices into WebSocket snapshot and
           storing 1-minute OHLCV candles into SQLite `straddle_candles`.
        2. Evaluates both NIFTY and SENSEX Straddle Algos independently on every 1-minute candle close.
        """
        from backend.instrument_master import InstrumentMaster
        from backend.kotak_service import KotakNeoManager
        from backend.market_engine import market_engine

        self.is_running = True
        logger.info("Straddle Algo 1-sec live WebSocket streamer & 1-min engine started.")
        while self.is_running:
            is_market_active = False
            try:
                now_ist = datetime.now(IST)
                is_weekday = now_ist.weekday() < 5
                hhmm = now_ist.hour * 100 + now_ist.minute

                if is_weekday and 915 <= hhmm <= 1529:
                    is_market_active = True
                    manager = KotakNeoManager.get_instance(1)
                    if manager.is_connected or manager.consumer_key:
                        master = InstrumentMaster.get_instance()
                        targets = [
                            {"segment": "nse_cm", "token": "Nifty 50", "symbol": "Nifty 50"},
                            {"segment": "bse_cm", "token": "SENSEX", "symbol": "SENSEX"},
                        ]
                        resolved_meta = {}

                        for u in ["NIFTY", "SENSEX"]:
                            is_sensex = (u == "SENSEX")
                            step = 100.0 if is_sensex else 50.0
                            open_915 = market_engine.sensex_open if is_sensex else market_engine.nifty_open
                            spot_live = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
                            anchor_spot = open_915 if (open_915 and open_915 > 0) else spot_live

                            if not anchor_spot or anchor_spot <= 0:
                                y_sess = self._fetch_yahoo_1m_sessions("^BSESN" if is_sensex else "^NSEI")
                                today_str = now_ist.strftime("%Y-%m-%d")
                                if today_str in y_sess and y_sess[today_str]:
                                    anchor_spot = y_sess[today_str][0]["open"]
                                    spot_live = y_sess[today_str][-1]["close"]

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

                        if len(targets) > 2:
                            quotes = await asyncio.to_thread(manager.get_batch_quotes, targets)

                            # Also update MarketEngine live NIFTY/SENSEX spots from single batch call
                            n_q = quotes.get("Nifty 50") or quotes.get("Nifty 50-IN") or {}
                            if n_q.get("ltp") and n_q["ltp"] > 0:
                                market_engine.nifty_spot = float(n_q["ltp"])
                                market_engine.is_live = True
                                market_engine.last_tick_time = time.time()
                                if n_q.get("open"): market_engine.nifty_open = float(n_q["open"])
                                if n_q.get("high"): market_engine.nifty_high = float(n_q["high"])
                                if n_q.get("low"): market_engine.nifty_low = float(n_q["low"])
                                if n_q.get("prev_close"): market_engine.nifty_prev_close = float(n_q["prev_close"])
                                if n_q.get("change") is not None: market_engine.nifty_change = float(n_q["change"])
                                if n_q.get("pct_change") is not None: market_engine.nifty_pct_change = float(n_q["pct_change"])

                            s_q = quotes.get("SENSEX") or quotes.get("SENSEX-IN") or {}
                            if s_q.get("ltp") and s_q["ltp"] > 0:
                                market_engine.sensex_spot = float(s_q["ltp"])
                                market_engine.is_live = True
                                if s_q.get("open"): market_engine.sensex_open = float(s_q["open"])
                                if s_q.get("high"): market_engine.sensex_high = float(s_q["high"])
                                if s_q.get("low"): market_engine.sensex_low = float(s_q["low"])
                                if s_q.get("prev_close"): market_engine.sensex_prev_close = float(s_q["prev_close"])
                                if s_q.get("change") is not None: market_engine.sensex_change = float(s_q["change"])
                                if s_q.get("pct_change") is not None: market_engine.sensex_pct_change = float(s_q["pct_change"])

                            minute_dt = now_ist.replace(second=0, microsecond=0)
                            candle_ts = int(minute_dt.timestamp())
                            date_str = minute_dt.strftime("%Y-%m-%d")

                            for u, (exp_code, atm_strike, ce_inst, pe_inst, spot_live) in resolved_meta.items():
                                fresh_spot = market_engine.sensex_spot if u == "SENSEX" else market_engine.nifty_spot
                                if fresh_spot and fresh_spot > 0:
                                    spot_live = fresh_spot

                                ce_q = quotes.get(str(ce_inst.token)) or quotes.get(ce_inst.trading_symbol) or {}
                                pe_q = quotes.get(str(pe_inst.token)) or quotes.get(pe_inst.trading_symbol) or {}
                                ce_ltp = float(ce_q.get("ltp") or 0.0)
                                pe_ltp = float(pe_q.get("ltp") or 0.0)
                                if ce_ltp <= 0 or pe_ltp <= 0:
                                    continue

                                # Feed real-time option LTPs into MarketEngine WS ltp_cache as well
                                market_engine.symbol_ltp_cache[str(ce_inst.token)] = ce_ltp
                                market_engine.symbol_ltp_cache[ce_inst.trading_symbol] = ce_ltp
                                market_engine.symbol_ltp_cache[str(pe_inst.token)] = pe_ltp
                                market_engine.symbol_ltp_cache[pe_inst.trading_symbol] = pe_ltp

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
                                await asyncio.to_thread(self._refresh_ws_meta, u, dict(cur_bar), ce_ltp, pe_ltp)

                # Evaluate independent NIFTY & SENSEX 1m Straddle Algos periodically (every 3s)
                if (time.time() - self._last_eval_wall) >= 3.0:
                    self._last_eval_wall = time.time()
                    await asyncio.to_thread(self.evaluate_algo_for_all)
                    if not is_market_active:
                        for sym in ("NIFTY", "SENSEX"):
                            await asyncio.to_thread(self._refresh_ws_meta, sym)
            except Exception as e:
                logger.warning(f"Straddle recorder/algo loop error: {e}")

            await asyncio.sleep(1.0 if is_market_active else 5.0)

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

        # 1. Fetch real 1m index candles for recent trading days (shallow copy so live fills never mutate cache)
        raw_sessions = self._fetch_yahoo_1m_sessions(yahoo_sym)
        sessions = {d: [dict(b) for b in bars] for d, bars in raw_sessions.items()}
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

        now_minute_ts = int(now_ist.replace(second=0, microsecond=0).timestamp())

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

                f_key = (u, exp_code, float(atm_strike), d_str, int(ts))
                if ts < now_minute_ts and f_key in self._frozen_est_bars:
                    estimated_count += 1
                    bars_1m.append(dict(self._frozen_est_bars[f_key]))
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

                est_bar = {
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
                }
                if ts < now_minute_ts:
                    self._frozen_est_bars[f_key] = dict(est_bar)
                bars_1m.append(est_bar)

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
        curr_pv_before = 0.0
        curr_vol_before = 0.0
        prev_pv_before = 0.0
        prev_vol_before = 0.0
        last_bar_ts = resampled[-1]["ts"] if resampled else 0

        for idx_bar, bar in enumerate(resampled):
            src_oc2 = (bar["open"] + bar["close"]) / 2.0
            vol = max(1, float(bar["volume"]))

            if idx_bar == len(resampled) - 1:
                prev_pv_before = prev_cum_pv
                prev_vol_before = prev_cum_vol
                curr_pv_before = curr_cum_pv
                curr_vol_before = curr_cum_vol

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

        # Cache cumulative VWAP bases on 1m series so 1s WS ticks calculate exact live VWAP instantly
        if tf_val == 1 and resampled:
            self._vwap_bases[u] = {
                "last_ts": last_bar_ts,
                "curr_pv_before": curr_pv_before,
                "curr_vol_before": curr_vol_before,
                "prev_pv_before": prev_pv_before,
                "prev_vol_before": prev_vol_before,
                "curr_pv_total": curr_cum_pv,
                "curr_vol_total": curr_cum_vol,
                "prev_pv_total": prev_cum_pv,
                "prev_vol_total": prev_cum_vol
            }

        def _fmt_day_label(d_s: Optional[str]) -> Optional[str]:
            if not d_s:
                return None
            try:
                return datetime.strptime(d_s, "%Y-%m-%d").strftime("%a, %d %b %Y")
            except Exception:
                return d_s

        latest_candle = enriched_candles[-1] if enriched_candles else None

        # Fetch recorded algo trades for this underlying & current/prev session for chart annotations
        chart_trades = self._get_trades_for_dates(u, selected_dates)

        return {
            "status": "success",
            "underlying": u,
            "tf": tf_val,
            "expiry_code": exp_code,
            "expiry_display": exp_display,
            "atm_strike": int(atm_strike),
            "lot_size": int(ce_inst.lot_size or (20 if is_sensex else 65)),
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
            "trades": chart_trades,
            "candles": enriched_candles
        }

    # =========================================================================
    # INDEPENDENT AUTONOMOUS 1-MIN STRADDLE ALGO ENGINE (PAPER TRADING ONLY)
    # =========================================================================

    def _get_trades_for_dates(self, underlying: str, dates: List[str]) -> List[Dict[str, Any]]:
        if not dates:
            return []
        try:
            with get_db() as conn:
                rows = conn.execute("""
                    SELECT * FROM straddle_algo_trades
                    WHERE underlying = ?
                    ORDER BY id ASC LIMIT 200
                """, (underlying.upper(),)).fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []

    def _get_config_row(self, underlying: str) -> Dict[str, Any]:
        u = underlying.upper()
        with get_db() as conn:
            row = conn.execute("SELECT * FROM straddle_algo_config WHERE underlying = ?", (u,)).fetchone()
            if not row:
                conn.execute(
                    "INSERT OR IGNORE INTO straddle_algo_config (underlying, is_running, exec_mode, lots, position_status) VALUES (?, 0, 'AUTO', 1, 'FLAT')",
                    (u,)
                )
                conn.commit()
                row = conn.execute("SELECT * FROM straddle_algo_config WHERE underlying = ?", (u,)).fetchone()
            return dict(row)

    def _get_open_trade(self, underlying: str) -> Optional[Dict[str, Any]]:
        with get_db() as conn:
            row = conn.execute("""
                SELECT * FROM straddle_algo_trades
                WHERE underlying = ? AND status = 'OPEN'
                ORDER BY id DESC LIMIT 1
            """, (underlying.upper(),)).fetchone()
            return dict(row) if row else None

    def _insert_algo_log(
        self, underlying: str, candle_ts: int, candle_time_ist: str, candle_date: str,
        strike: float, o: float, h: float, l: float, c: float, vwap: float,
        pos_before: str, pos_after: str, below_streak: int, above_streak: int,
        decision: str, reason: str
    ):
        try:
            with get_db() as conn:
                conn.execute("""
                    INSERT INTO straddle_algo_logs (
                        underlying, candle_ts, candle_time_ist, candle_date, strike,
                        straddle_open, straddle_high, straddle_low, straddle_close, curr_day_vwap,
                        position_before, position_after, below_streak, above_streak,
                        decision, reason, is_paper
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(underlying, candle_ts) DO UPDATE SET
                        position_after = excluded.position_after,
                        below_streak = excluded.below_streak,
                        above_streak = excluded.above_streak,
                        decision = excluded.decision,
                        reason = excluded.reason
                """, (
                    underlying.upper(), int(candle_ts), candle_time_ist, candle_date, float(strike),
                    float(o), float(h), float(l), float(c), float(vwap),
                    pos_before, pos_after, int(below_streak), int(above_streak),
                    decision, reason
                ))
                conn.commit()
        except Exception as e:
            logger.warning(f"Failed to insert straddle_algo_log: {e}")

    def evaluate_algo_for_all(self):
        for u in ("NIFTY", "SENSEX"):
            try:
                self.evaluate_algo_for_underlying(u)
            except Exception as e:
                logger.warning(f"Algo evaluation error for {u}: {e}")

    def evaluate_algo_for_underlying(self, underlying: str):
        """
        Evaluates all newly closed 1-minute candles for the given underlying ('NIFTY' or 'SENSEX').
        Strictly independent of chart timeframe or selected UI tab.
        Rules (1-min TF, Current Day VWAP with source OC2, Paper Trading ONLY):
          - When FLAT & AUTO: Enter SELL Straddle when 2 consecutive 1m candles close BELOW Current-Day VWAP (including 09:15 + 09:16).
          - When SHORT_OPEN & AUTO: Exit SELL Straddle when 2 consecutive 1m candles close ABOVE Current-Day VWAP.
          - When FLAT again & AUTO: Re-enter SELL Straddle when 2 consecutive 1m candles close BELOW Current-Day VWAP.
        """
        u = underlying.upper()
        lock = self._algo_locks.get(u)
        if not lock:
            return

        with lock:
            cfg = self._get_config_row(u)
            if not cfg.get("is_running"):
                return

            chart_res = self.get_straddle_chart_data(
                underlying=u,
                tf=1,
                expiry_code=cfg.get("expiry_code") or None,
                user_id=1
            )
            if chart_res.get("status") != "success" or not chart_res.get("candles"):
                return

            now_ts = int(time.time())
            curr_date = chart_res.get("curr_day_date")
            exp_code = chart_res.get("expiry_code")
            atm_strike = float(chart_res.get("atm_strike") or 0)
            ce_sym = chart_res.get("ce_symbol") or ""
            pe_sym = chart_res.get("pe_symbol") or ""
            lot_size = int(chart_res.get("lot_size") or (20 if u == "SENSEX" else 65))
            lots = max(1, int(cfg.get("lots") or 1))
            quantity = lots * lot_size

            # Only evaluate closed 1-min candles from current session (curr_day_vwap must exist)
            closed_curr_bars = [
                c for c in chart_res["candles"]
                if c.get("session") == "CURR"
                and c.get("curr_day_vwap") is not None
                and (int(c["time"]) + 60) <= now_ts
            ]
            if not closed_curr_bars:
                return

            last_eval_ts = int(cfg.get("last_eval_candle_ts") or 0)
            new_bars = [b for b in closed_curr_bars if int(b["time"]) > last_eval_ts]
            if not new_bars:
                return

            below_streak = int(cfg.get("below_vwap_streak") or 0)
            above_streak = int(cfg.get("above_vwap_streak") or 0)
            exec_mode = str(cfg.get("exec_mode") or "AUTO").upper()

            for b in new_bars:
                b_ts = int(b["time"])
                b_ist = b["ist_time"]
                b_date = b["date"]
                b_open = float(b["open"])
                b_high = float(b["high"])
                b_low = float(b["low"])
                b_close = float(b["close"])
                b_vwap = float(b["curr_day_vwap"])
                b_dt = datetime.fromtimestamp(b_ts, tz=IST)

                # Reset streaks cleanly at the start of a fresh session (09:15 candle)
                if b_dt.hour == 9 and b_dt.minute == 15:
                    below_streak = 0
                    above_streak = 0

                is_below = b_close < b_vwap
                is_above = b_close > b_vwap
                is_red = b_close < b_open
                is_completely_below = b_high < b_vwap

                if is_below:
                    below_streak += 1
                    above_streak = 0
                elif is_above:
                    above_streak += 1
                    below_streak = 0
                else:
                    below_streak = 0
                    above_streak = 0

                open_trade = self._get_open_trade(u)
                pos_before = (
                    "SHORT_OPEN" if (open_trade and open_trade["side"] == "SELL")
                    else ("LONG_OPEN" if (open_trade and open_trade["side"] == "BUY") else "FLAT")
                )
                pos_after = pos_before
                decision = "STAY_FLAT"
                reason = ""

                if pos_before == "FLAT":
                    if exec_mode == "AUTO":
                        if below_streak >= 2:
                            if is_completely_below and is_red:
                                reason = (
                                    f"2nd consecutive 1m RED candle closed COMPLETELY BELOW Current-Day VWAP "
                                    f"(Open ₹{b_open:.2f}, High ₹{b_high:.2f} < VWAP ₹{b_vwap:.2f}, Close ₹{b_close:.2f} < Open). "
                                    f"Entered PAPER Straddle SELL ({lots} Lot / {quantity} Qty) @ ₹{b_close:.2f}."
                                )
                                with get_db() as conn:
                                    conn.execute("""
                                        INSERT INTO straddle_algo_trades (
                                            underlying, expiry_code, strike, ce_symbol, pe_symbol,
                                            side, mode, lots, quantity,
                                            entry_ts, entry_time_ist, entry_ce_price, entry_pe_price,
                                            entry_straddle_price, entry_vwap, entry_reason, status, is_paper
                                        ) VALUES (?, ?, ?, ?, ?, 'SELL', 'AUTO', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 1)
                                    """, (
                                        u, exp_code, atm_strike, ce_sym, pe_sym,
                                        lots, quantity, b_ts, b_ist,
                                        float(b.get("ce_close") or 0.0), float(b.get("pe_close") or 0.0),
                                        b_close, b_vwap, reason
                                    ))
                                    conn.commit()
                                pos_after = "SHORT_OPEN"
                                decision = "ENTER_SELL"
                                below_streak = 0
                                above_streak = 0
                                logger.info(f"⚡ [ALGO {u}] ENTER_SELL @ ₹{b_close:.2f} (High ₹{b_high:.2f} < VWAP ₹{b_vwap:.2f}, RED) at {b_ist}")
                            else:
                                # Keep streak at 1 because this candle closed below VWAP and qualifies as candle 1 for next bar
                                below_streak = 1
                                decision = "WAIT_BELOW"
                                fail_reasons = []
                                if not is_completely_below:
                                    fail_reasons.append(f"High ₹{b_high:.2f} ≥ VWAP ₹{b_vwap:.2f} (not completely below VWAP)")
                                if not is_red:
                                    fail_reasons.append(f"Candle is not RED (Close ₹{b_close:.2f} ≥ Open ₹{b_open:.2f})")
                                reason = (
                                    f"2nd 1m candle closed below VWAP (₹{b_close:.2f} < ₹{b_vwap:.2f}) "
                                    f"but entry skipped: {' & '.join(fail_reasons)}. Holding streak 1/2 for next RED candle completely below VWAP."
                                )
                        elif is_below:
                            decision = "WAIT_BELOW"
                            reason = (
                                f"1m candle closed BELOW VWAP (Close ₹{b_close:.2f} < VWAP ₹{b_vwap:.2f}) "
                                f"[Streak 1/2]. Waiting for 2nd candle to be RED and completely below VWAP to enter."
                            )
                        else:
                            decision = "STAY_FLAT"
                            reason = (
                                f"1m candle closed ABOVE/AT VWAP (Close ₹{b_close:.2f} ≥ VWAP ₹{b_vwap:.2f}). "
                                f"Staying FLAT (Short Straddle never held above VWAP)."
                            )
                    else:
                        decision = "MANUAL_WATCH"
                        reason = (
                            f"MANUAL mode (Flat): 1m Close ₹{b_close:.2f} vs VWAP ₹{b_vwap:.2f} "
                            f"({'Below' if is_below else 'Above'} VWAP). Waiting for manual action."
                        )

                elif pos_before == "SHORT_OPEN" and open_trade:
                    if exec_mode == "AUTO":
                        if above_streak >= 2:
                            entry_p = float(open_trade["entry_straddle_price"])
                            qty = int(open_trade["quantity"])
                            pnl = round((entry_p - b_close) * qty, 2)
                            reason = (
                                f"2 consecutive 1m candles closed ABOVE Current-Day VWAP "
                                f"(Close ₹{b_close:.2f} > VWAP ₹{b_vwap:.2f}). "
                                f"Exited PAPER Straddle SELL @ ₹{b_close:.2f} | Realized P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}."
                            )
                            with get_db() as conn:
                                conn.execute("""
                                    UPDATE straddle_algo_trades
                                    SET exit_ts = ?, exit_time_ist = ?, exit_ce_price = ?, exit_pe_price = ?,
                                        exit_straddle_price = ?, exit_vwap = ?, exit_reason = ?,
                                        realized_pnl = ?, status = 'CLOSED'
                                    WHERE id = ?
                                """, (
                                    b_ts, b_ist,
                                    float(b.get("ce_close") or 0.0), float(b.get("pe_close") or 0.0),
                                    b_close, b_vwap, reason, pnl, open_trade["id"]
                                ))
                                conn.commit()
                            pos_after = "FLAT"
                            decision = "EXIT_SELL"
                            above_streak = 0
                            below_streak = 0
                            logger.info(f"⚡ [ALGO {u}] EXIT_SELL @ ₹{b_close:.2f} (VWAP ₹{b_vwap:.2f}) | PnL: {pnl:.2f}")
                        elif is_above:
                            decision = "WARN_ABOVE"
                            reason = (
                                f"Holding Short Straddle: 1st 1m candle closed ABOVE VWAP "
                                f"(Close ₹{b_close:.2f} > VWAP ₹{b_vwap:.2f}) [1/2]. Will exit if next 1m close stays above VWAP."
                            )
                        else:
                            decision = "HOLD_SHORT"
                            reason = (
                                f"1m candle closed BELOW/AT VWAP (Close ₹{b_close:.2f} ≤ VWAP ₹{b_vwap:.2f}). "
                                f"Holding Paper Straddle SELL (Above-VWAP streak reset 0/2)."
                            )
                    else:
                        decision = "MANUAL_HOLD"
                        reason = (
                            f"MANUAL mode (Holding Short @ ₹{open_trade['entry_straddle_price']:.2f}): "
                            f"1m Close ₹{b_close:.2f} vs VWAP ₹{b_vwap:.2f}."
                        )

                else:
                    # Manual LONG_OPEN position
                    decision = "HOLD_LONG"
                    reason = (
                        f"Holding Manual BUY Straddle @ ₹{open_trade['entry_straddle_price']:.2f}: "
                        f"1m Close ₹{b_close:.2f} vs VWAP ₹{b_vwap:.2f}."
                    )

                self._insert_algo_log(
                    u, b_ts, b_ist, b_date, atm_strike,
                    float(b["open"]), float(b["high"]), float(b["low"]), b_close, b_vwap,
                    pos_before, pos_after, below_streak, above_streak, decision, reason
                )
                last_eval_ts = b_ts

            with get_db() as conn:
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET position_status = ?, below_vwap_streak = ?, above_vwap_streak = ?,
                        last_eval_candle_ts = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (
                    "SHORT_OPEN" if (self._get_open_trade(u) and self._get_open_trade(u)["side"] == "SELL")
                    else ("LONG_OPEN" if self._get_open_trade(u) else "FLAT"),
                    below_streak, above_streak, last_eval_ts, u
                ))
                conn.commit()
            self._refresh_ws_meta(u)

    def start_algo(self, underlying: str, lots: int = 1, expiry_code: Optional[str] = None) -> Dict[str, Any]:
        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"

        lock = self._algo_locks[u]
        with lock:
            cfg = self._get_config_row(u)
            exp_val = expiry_code if expiry_code is not None else (cfg.get("expiry_code") or "")
            lots_val = max(1, int(lots or cfg.get("lots") or 1))

            # Set baseline last_eval_candle_ts to the latest already-closed candle prior to starting,
            # UNLESS it's before 09:16 IST (so 09:15 and 09:16 candles will both be evaluated cleanly!)
            now_ist = datetime.now(IST)
            now_ts = int(time.time())
            hhmm = now_ist.hour * 100 + now_ist.minute
            baseline_ts = int(cfg.get("last_eval_candle_ts") or 0)

            chart_res = self.get_straddle_chart_data(underlying=u, tf=1, expiry_code=exp_val or None, user_id=1)
            closed_curr = [
                c for c in (chart_res.get("candles") or [])
                if c.get("session") == "CURR" and c.get("curr_day_vwap") is not None and (int(c["time"]) + 60) <= now_ts
            ]

            if hhmm >= 917 and closed_curr:
                latest_closed = closed_curr[-1]
                # Only advance baseline if never evaluated today so we don't replay past morning bars
                today_0915_ts = int(now_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
                if baseline_ts < today_0915_ts:
                    baseline_ts = int(latest_closed["time"])
                    self._insert_algo_log(
                        u, baseline_ts, latest_closed["ist_time"], latest_closed["date"],
                        float(chart_res.get("atm_strike") or 0),
                        float(latest_closed["open"]), float(latest_closed["high"]),
                        float(latest_closed["low"]), float(latest_closed["close"]),
                        float(latest_closed["curr_day_vwap"]),
                        cfg.get("position_status", "FLAT"), cfg.get("position_status", "FLAT"),
                        0, 0, "ALGO_STARTED",
                        f"Started {u} Straddle Algo ({cfg.get('exec_mode', 'AUTO')} mode, {lots_val} Lot) anchored at 09:15 ATM {chart_res.get('atm_strike')}. Monitoring next 1m candle close."
                    )

            with get_db() as conn:
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET is_running = 1, lots = ?, expiry_code = ?, below_vwap_streak = 0, above_vwap_streak = 0,
                        last_eval_candle_ts = ?, started_at = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (lots_val, exp_val, baseline_ts, now_ist.isoformat(), u))
                conn.commit()
            self._refresh_ws_meta(u)

        return self.get_algo_state(u)

    def stop_algo(self, underlying: str) -> Dict[str, Any]:
        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"
        lock = self._algo_locks[u]
        with lock:
            with get_db() as conn:
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET is_running = 0, updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (u,))
                conn.commit()
            self._refresh_ws_meta(u)
        return self.get_algo_state(u)

    def set_algo_mode(self, underlying: str, exec_mode: str, lots: Optional[int] = None) -> Dict[str, Any]:
        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"
        mode_norm = "MANUAL" if str(exec_mode).upper() == "MANUAL" else "AUTO"
        lock = self._algo_locks[u]
        with lock:
            cfg = self._get_config_row(u)
            lots_val = max(1, int(lots)) if lots is not None else int(cfg.get("lots") or 1)
            with get_db() as conn:
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET exec_mode = ?, lots = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (mode_norm, lots_val, u))
                conn.commit()
            self._refresh_ws_meta(u)
        return self.get_algo_state(u)

    def place_manual_trade(self, underlying: str, action: str, lots: int = 1, expiry_code: Optional[str] = None) -> Dict[str, Any]:
        """
        Places a 100% Paper manual Straddle SELL or BUY/EXIT order for the selected underlying.
        """
        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"
        act = str(action).upper()
        if act not in ("SELL", "BUY", "EXIT"):
            raise ValueError("Invalid manual straddle action. Expected SELL, BUY, or EXIT.")

        lock = self._algo_locks[u]
        with lock:
            cfg = self._get_config_row(u)
            exp_val = expiry_code or cfg.get("expiry_code") or None
            lots_val = max(1, int(lots or cfg.get("lots") or 1))
            chart_res = self.get_straddle_chart_data(underlying=u, tf=1, expiry_code=exp_val, user_id=1)
            if chart_res.get("status") != "success":
                raise RuntimeError(chart_res.get("message") or "Could not fetch live straddle quote")

            exp_code = chart_res["expiry_code"]
            atm_strike = float(chart_res["atm_strike"])
            ce_sym = chart_res["ce_symbol"]
            pe_sym = chart_res["pe_symbol"]
            ce_ltp = float(chart_res["ce_ltp"])
            pe_ltp = float(chart_res["pe_ltp"])
            strad_ltp = round(ce_ltp + pe_ltp, 2)
            curr_vwap = float(chart_res.get("curr_day_vwap") or strad_ltp)
            lot_size = int(chart_res.get("lot_size") or (20 if u == "SENSEX" else 65))
            quantity = lots_val * lot_size

            now_ist = datetime.now(IST)
            now_ts = int(now_ist.timestamp())
            now_ist_str = now_ist.strftime("%d %b %H:%M:%S")
            now_date = now_ist.strftime("%Y-%m-%d")

            open_trade = self._get_open_trade(u)

            # Determine if closing existing trade or opening new one
            if open_trade and (act == "EXIT" or (act == "BUY" and open_trade["side"] == "SELL") or (act == "SELL" and open_trade["side"] == "BUY")):
                entry_p = float(open_trade["entry_straddle_price"])
                qty = int(open_trade["quantity"])
                is_short = (open_trade["side"] == "SELL")
                pnl = round(((entry_p - strad_ltp) if is_short else (strad_ltp - entry_p)) * qty, 2)
                reason = f"Manual {act} (Paper Square-Off) @ ₹{strad_ltp:.2f} | Realized P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}"
                with get_db() as conn:
                    conn.execute("""
                        UPDATE straddle_algo_trades
                        SET exit_ts = ?, exit_time_ist = ?, exit_ce_price = ?, exit_pe_price = ?,
                            exit_straddle_price = ?, exit_vwap = ?, exit_reason = ?,
                            realized_pnl = ?, status = 'CLOSED'
                        WHERE id = ?
                    """, (now_ts, now_ist_str, ce_ltp, pe_ltp, strad_ltp, curr_vwap, reason, pnl, open_trade["id"]))
                    conn.execute("UPDATE straddle_algo_config SET position_status = 'FLAT', updated_at = CURRENT_TIMESTAMP WHERE underlying = ?", (u,))
                    conn.commit()
                self._insert_algo_log(
                    u, now_ts, now_ist.strftime("%d %b %H:%M"), now_date, atm_strike,
                    strad_ltp, strad_ltp, strad_ltp, strad_ltp, curr_vwap,
                    "SHORT_OPEN" if is_short else "LONG_OPEN", "FLAT",
                    0, 0, "MANUAL_EXIT", reason
                )
                self._refresh_ws_meta(u, ce_ltp=ce_ltp, pe_ltp=pe_ltp)
            elif open_trade:
                raise ValueError(f"An open {u} {open_trade['side']} straddle position already exists. Square off before opening another.")
            else:
                if act == "EXIT":
                    raise ValueError(f"No open {u} straddle position to exit.")
                side = act  # 'SELL' or 'BUY'
                reason = f"Manual Paper Straddle {side} ({lots_val} Lot / {quantity} Qty) @ ₹{strad_ltp:.2f} (CE ₹{ce_ltp:.2f} + PE ₹{pe_ltp:.2f})"
                with get_db() as conn:
                    conn.execute("""
                        INSERT INTO straddle_algo_trades (
                            underlying, expiry_code, strike, ce_symbol, pe_symbol,
                            side, mode, lots, quantity,
                            entry_ts, entry_time_ist, entry_ce_price, entry_pe_price,
                            entry_straddle_price, entry_vwap, entry_reason, status, is_paper
                        ) VALUES (?, ?, ?, ?, ?, ?, 'MANUAL', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 1)
                    """, (
                        u, exp_code, atm_strike, ce_sym, pe_sym, side,
                        lots_val, quantity, now_ts, now_ist_str,
                        ce_ltp, pe_ltp, strad_ltp, curr_vwap, reason
                    ))
                    new_pos = "SHORT_OPEN" if side == "SELL" else "LONG_OPEN"
                    conn.execute("UPDATE straddle_algo_config SET position_status = ?, updated_at = CURRENT_TIMESTAMP WHERE underlying = ?", (new_pos, u))
                    conn.commit()
                self._insert_algo_log(
                    u, now_ts, now_ist.strftime("%d %b %H:%M"), now_date, atm_strike,
                    strad_ltp, strad_ltp, strad_ltp, strad_ltp, curr_vwap,
                    "FLAT", new_pos, 0, 0, f"MANUAL_{side}", reason
                )
            self._refresh_ws_meta(u, ce_ltp=ce_ltp, pe_ltp=pe_ltp)

        return self.get_algo_state(u)

    def square_off_trade(self, trade_id: int) -> Dict[str, Any]:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM straddle_algo_trades WHERE id = ?", (trade_id,)).fetchone()
            if not row:
                raise ValueError("Trade not found")
            trade = dict(row)
        if trade["status"] != "OPEN":
            raise ValueError("Trade is already closed")
        return self.place_manual_trade(trade["underlying"], "EXIT", trade["lots"], trade["expiry_code"])

    def get_algo_state(self, underlying: str = "NIFTY") -> Dict[str, Any]:
        u = (underlying or "NIFTY").upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"

        configs = {
            "NIFTY": self._get_config_row("NIFTY"),
            "SENSEX": self._get_config_row("SENSEX")
        }

        with get_db() as conn:
            all_trades = [dict(r) for r in conn.execute("SELECT * FROM straddle_algo_trades ORDER BY id DESC LIMIT 100").fetchall()]
            u_logs = [dict(r) for r in conn.execute("SELECT * FROM straddle_algo_logs WHERE underlying = ? ORDER BY candle_ts DESC LIMIT 120", (u,)).fetchall()]

        # Compute live unrealized PnL for any OPEN trades using current straddle LTP
        live_ltps: Dict[str, Dict[str, Any]] = {}
        for sym in ("NIFTY", "SENSEX"):
            has_open = any(t["underlying"] == sym and t["status"] == "OPEN" for t in all_trades)
            if has_open or sym == u:
                try:
                    c_data = self.get_straddle_chart_data(sym, tf=1, expiry_code=configs[sym].get("expiry_code") or None, user_id=1)
                    if c_data.get("status") == "success":
                        live_ltps[sym] = {
                            "straddle_ltp": float(c_data.get("straddle_ltp") or 0.0),
                            "ce_ltp": float(c_data.get("ce_ltp") or 0.0),
                            "pe_ltp": float(c_data.get("pe_ltp") or 0.0),
                            "curr_day_vwap": c_data.get("curr_day_vwap"),
                            "atm_strike": c_data.get("atm_strike")
                        }
                except Exception:
                    pass

        pnl_summary = {
            "NIFTY": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0, "open_count": 0},
            "SENSEX": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0, "open_count": 0}
        }

        enriched_trades = []
        for t in all_trades:
            sym = t["underlying"]
            if sym not in pnl_summary:
                continue
            pnl_summary[sym]["trades_count"] += 1
            if t["status"] == "OPEN":
                pnl_summary[sym]["open_count"] += 1
                cur_strad = live_ltps.get(sym, {}).get("straddle_ltp", float(t["entry_straddle_price"]))
                cur_ce = live_ltps.get(sym, {}).get("ce_ltp", float(t["entry_ce_price"]))
                cur_pe = live_ltps.get(sym, {}).get("pe_ltp", float(t["entry_pe_price"]))
                entry_p = float(t["entry_straddle_price"])
                qty = int(t["quantity"])
                is_short = (t["side"] == "SELL")
                unrealized = round(((entry_p - cur_strad) if is_short else (cur_strad - entry_p)) * qty, 2)
                t["current_straddle_price"] = cur_strad
                t["current_ce_price"] = cur_ce
                t["current_pe_price"] = cur_pe
                t["unrealized_pnl"] = unrealized
                pnl_summary[sym]["unrealized"] = round(pnl_summary[sym]["unrealized"] + unrealized, 2)
            else:
                t["unrealized_pnl"] = 0.0
                pnl_summary[sym]["realized"] = round(pnl_summary[sym]["realized"] + float(t.get("realized_pnl") or 0.0), 2)
            if sym == u:
                enriched_trades.append(t)

        for sym in ("NIFTY", "SENSEX"):
            pnl_summary[sym]["total"] = round(pnl_summary[sym]["realized"] + pnl_summary[sym]["unrealized"], 2)

        return {
            "status": "success",
            "selected_underlying": u,
            "configs": configs,
            "live_quotes": live_ltps,
            "pnl_summary": pnl_summary,
            "trades": enriched_trades,
            "logs": u_logs
        }


straddle_algo_service = StraddleAlgoService.get_instance()
