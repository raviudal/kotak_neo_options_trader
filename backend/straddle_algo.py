import asyncio
import json
import logging
import socket
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = timezone(timedelta(hours=5, minutes=30))

from backend.database import get_db

logger = logging.getLogger("straddle_algo")


class StraddleAlgoService:
    _instance = None

    def __init__(self):
        self.is_running = False
        # Pure in-memory live 1m broker candles: {(underlying, expiry_code, ce_strike, pe_strike): {candle_ts: bar_dict}}
        self._mem_candles: Dict[Tuple[str, str, float, float], Dict[int, Dict[str, Any]]] = {}
        # Cache timestamps of last Kotak historical 1m pull per (underlying, expiry_code, ce_strike, pe_strike)
        self._hist_sync_meta: Dict[Tuple[str, str, float, float], float] = {}
        # Short in-memory index/option quote cache to avoid duplicate broker hits on UI switches
        self._index_quote_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._opt_quote_cache: Dict[Tuple[str, str, float, float], Tuple[float, Dict[str, Any]]] = {}
        # Track previous cumulative broker last_volume per token to compute per-minute traded volume deltas
        self._last_broker_vol: Dict[str, int] = {}
        # Locks per underlying to make 1m close evaluation, 15:15 cutoff & manual trades strictly atomic
        self._algo_locks: Dict[str, threading.Lock] = {
            "NIFTY": threading.Lock(),
            "SENSEX": threading.Lock()
        }
        # Cached VWAP baseline sums prior to the active minute for instant 1s live WS VWAP calculation
        self._vwap_bases: Dict[str, Dict[str, Any]] = {}
        # Latest live WebSocket snapshot payload per underlying (+ COMBINED summary)
        self._live_ws_snapshot: Dict[str, Dict[str, Any]] = {}
        self._last_eval_wall: float = 0.0
        self._last_hist_sync_wall: float = 0.0
        self._static_ip_cache: Optional[str] = None
        self._order_rate_lock = threading.Lock()
        self._order_timestamps: List[float] = []
        self._last_reset_date: Optional[str] = None
        # Ensure zero stale option candles remain stored on disk & clean up stale prior-day logs/state
        self._purge_stored_option_candles()
        self._run_nightly_reset_if_needed()

    def _is_waiting_for_0916(self, now_ist: Optional[datetime] = None) -> bool:
        """
        On trading weekdays (Mon-Fri), stays in WAITING state from 00:00 IST until 09:15:59 IST.
        Before 09:16:00 IST, today's ATM strike is NOT decided, previous day's ATM chart is NOT
        plotted, and algo rules do NOT evaluate. Once >= 09:16:00 IST arrives, today's 09:15 Open
        locks the ATM strike and the chart + autonomous rules activate.
        """
        dt = now_ist or datetime.now(IST)
        if dt.weekday() >= 5:
            return False
        hhmm = dt.hour * 100 + dt.minute
        return hhmm < 916

    def _run_nightly_reset_if_needed(self, now_ist: Optional[datetime] = None) -> bool:
        """
        Nightly Daily Refresh (runs automatically at 00:00 IST every night and on first startup
        of a new calendar date):
        - Closes any stale open trades left over from a previous session via EOD cutoff.
        - Clears all in-memory chart candle caches, VWAP baselines, quote caches & WS snapshots.
        - Purges prior-day `straddle_algo_logs` rows so each day starts with a clean log pane.
        - Resets stale daily streaks, last_eval_candle_ts & previous expiry_code in config.
        - Strictly PRESERVES `straddle_algo_trades` (for Past Performance P&L) and
          `algo_order_audit_log` (for 5-year SEBI audit retention).
        """
        dt = now_ist or datetime.now(IST)
        today_str, today_start_ts, _ = self._today_bounds_ist(dt)
        if self._last_reset_date == today_str:
            return False

        for sym in ("NIFTY", "SENSEX"):
            try:
                self.enforce_intraday_cutoff_for_underlying(sym)
            except Exception:
                pass

        self._mem_candles.clear()
        self._hist_sync_meta.clear()
        self._index_quote_cache.clear()
        self._opt_quote_cache.clear()
        self._last_broker_vol.clear()
        self._vwap_bases.clear()
        self._live_ws_snapshot.clear()

        try:
            with get_db() as conn:
                conn.execute("DELETE FROM straddle_algo_logs WHERE candle_date != ?", (today_str,))
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET position_status = 'FLAT',
                        below_vwap_streak = 0,
                        above_vwap_streak = 0,
                        last_eval_candle_ts = 0,
                        expiry_code = '',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE last_eval_candle_ts < ?
                      AND NOT EXISTS (
                          SELECT 1 FROM straddle_algo_trades t
                          WHERE t.underlying = straddle_algo_config.underlying
                            AND t.status = 'OPEN'
                      )
                """, (today_start_ts,))
                # Close any stale OPEN scalp positions from previous days so the new day starts fresh
                conn.execute("""
                    UPDATE scalp_positions
                    SET status = 'CLOSED',
                        exit_ts = ?,
                        exit_price = avg_entry_price
                    WHERE status = 'OPEN' AND entry_ts < ?
                """, (today_start_ts, today_start_ts))
                # Close any stale OPEN 9:20 straddle trades from previous days & reset 9:20 config
                conn.execute("""
                    UPDATE straddle_920_trades
                    SET status = 'CLOSED',
                        exit_ts = ?,
                        exit_time_ist = 'EOD Cleanup',
                        exit_reason = 'Previous Session Cleanup'
                    WHERE status = 'OPEN' AND entry_ts < ?
                """, (today_start_ts, today_start_ts))
                conn.execute("""
                    UPDATE straddle_920_config
                    SET position_status = 'FLAT', reentry_count = 0, entry_price = 0,
                        sl_price = 0, atm_strike = 0, expiry_code = '', last_date = ?
                    WHERE last_date != ?
                """, (today_str, today_str))
                conn.commit()
        except Exception as e:
            logger.warning(f"Nightly reset DB cleanup error: {e}")

        self._last_reset_date = today_str
        logger.info(f"Straddle Algo nightly reset completed for {today_str} (chart cache & old logs refreshed; trade ledger & SEBI audit preserved).")
        return True

    @staticmethod
    def _normalize_strike_offset(underlying: str, strike_offset: Any) -> int:
        """
        Normalizes OTM distance (0 = ATM Straddle, 50..500 = OTM Strangle) to valid index step multiples.
        NIFTY step = 50 (0, 50, 100, ..., 500); SENSEX step = 100 (0, 100, 200, 300, 400, 500).
        """
        u = (underlying or "NIFTY").upper()
        step = 100 if u == "SENSEX" else 50
        try:
            val = int(round(float(strike_offset or 0)))
        except Exception:
            val = 0
        val = max(0, min(500, val))
        snapped = int(round(val / step) * step)
        return max(0, min(500, snapped))

    @staticmethod
    def _resolve_ce_pe_strikes(atm_strike: float, strike_offset: int) -> Tuple[float, float]:
        """Computes CE strike (ATM + offset) and PE strike (ATM - offset)."""
        off = max(0, int(strike_offset or 0))
        return float(atm_strike + off), float(atm_strike - off)

    def is_strike_or_expiry_locked(self, underlying: str, now_ist: Optional[datetime] = None) -> Tuple[bool, str]:
        """
        Enforces when Strike Offset and Expiry may be edited:
        - Allowed freely before 09:15 IST (pre-market) whenever FLAT.
        - Locked whenever a trade is OPEN, OR when market has opened (>= 09:15 IST on Mon-Fri)
          and the algo is running/active.
        """
        u = (underlying or "NIFTY").upper()
        dt = now_ist or datetime.now(IST)
        open_tr = self._get_open_trade(u)
        if open_tr:
            return True, f"Locked: An active {u} position is currently OPEN. Square off first before changing strikes or expiry."

        cfg = self._get_config_row(u)
        is_weekday = dt.weekday() < 5
        hhmm = dt.hour * 100 + dt.minute
        if is_weekday and hhmm >= 915 and cfg.get("is_running"):
            return True, f"Locked after 09:15 IST while {u} Algo is running. Stop {u} Algo (while FLAT) to modify strike distance or expiry."

        return False, ""

    @classmethod
    def get_instance(cls) -> "StraddleAlgoService":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _purge_stored_option_candles(self):
        """Ensures no stale option OHLCV candles remain stored in SQLite (pure live broker RAM mode)."""
        try:
            with get_db() as conn:
                conn.execute("DELETE FROM straddle_candles")
                conn.commit()
        except Exception:
            pass

    @staticmethod
    def _today_bounds_ist(now_ist: Optional[datetime] = None) -> Tuple[str, int, int]:
        dt = now_ist or datetime.now(IST)
        today_str = dt.strftime("%Y-%m-%d")
        day_start_ts = int(dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        cutoff_1515_ts = int(dt.replace(hour=15, minute=15, second=0, microsecond=0).timestamp())
        return today_str, day_start_ts, cutoff_1515_ts

    def _get_live_index_quote(self, underlying: str, user_id: int = 1) -> Dict[str, Any]:
        """Fetches live index spot & 09:15 Open directly from Kotak Neo Quotes API (cached 3s)."""
        from backend.kotak_service import KotakNeoManager
        from backend.market_engine import market_engine

        u = underlying.upper()
        is_sensex = (u == "SENSEX")
        now_t = time.time()

        cached = self._index_quote_cache.get(u)
        if cached and (now_t - cached[0]) < 3.0:
            return cached[1]

        sym_key = "SENSEX" if is_sensex else "Nifty 50"
        seg = "bse_cm" if is_sensex else "nse_cm"

        spot_val = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
        open_val = market_engine.sensex_open if is_sensex else market_engine.nifty_open
        prev_val = market_engine.sensex_prev_close if is_sensex else market_engine.nifty_prev_close

        mgr = KotakNeoManager.get_instance(user_id)
        if mgr.is_connected or mgr.consumer_key:
            try:
                quotes = mgr.get_batch_quotes([{"segment": seg, "token": sym_key, "symbol": sym_key}])
                q = quotes.get(sym_key) or quotes.get(f"{sym_key}-IN") or {}
                if q.get("ltp") and float(q["ltp"]) > 0:
                    spot_val = float(q["ltp"])
                    if q.get("open") and float(q["open"]) > 0:
                        open_val = float(q["open"])
                    if q.get("prev_close") and float(q["prev_close"]) > 0:
                        prev_val = float(q["prev_close"])
                    if is_sensex:
                        market_engine.sensex_spot = spot_val
                        if open_val:
                            market_engine.sensex_open = open_val
                        if prev_val:
                            market_engine.sensex_prev_close = prev_val
                    else:
                        market_engine.nifty_spot = spot_val
                        if open_val:
                            market_engine.nifty_open = open_val
                        if prev_val:
                            market_engine.nifty_prev_close = prev_val
            except Exception as e:
                logger.warning(f"Live Kotak index quote error for {u}: {e}")

        res = {
            "spot": float(spot_val or 0.0),
            "open_915": float(open_val or spot_val or 0.0),
            "prev_close": float(prev_val or 0.0)
        }
        if res["open_915"] <= 0 and (mgr.is_connected or mgr.consumer_key):
            try:
                now_ist = datetime.now(IST)
                from_d = (now_ist - timedelta(days=7)).strftime("%Y-%m-%d")
                to_d = now_ist.strftime("%Y-%m-%d")
                idx_rows = mgr.get_historical_candles(seg, sym_key, interval="1min", from_date=from_d, to_date=to_d)
                if idx_rows:
                    by_date: Dict[str, List[List[Any]]] = {}
                    for r in idx_rows:
                        dt_r = datetime.fromisoformat(str(r[0])).astimezone(IST)
                        if 915 <= (dt_r.hour * 100 + dt_r.minute) <= 1529:
                            by_date.setdefault(dt_r.strftime("%Y-%m-%d"), []).append(r)
                    if by_date:
                        latest_d = sorted(by_date.keys())[-1]
                        d_bars = by_date[latest_d]
                        res["open_915"] = float(d_bars[0][1])
                        res["spot"] = float(d_bars[-1][4])
            except Exception as e:
                logger.warning(f"Fallback index history error for {u}: {e}")

        if res["spot"] > 0 or res["open_915"] > 0:
            self._index_quote_cache[u] = (now_t, res)
        return res

    def _sync_kotak_historical_straddle(
        self,
        u: str,
        exp_code: str,
        ce_strike: float,
        pe_strike: float,
        ce_inst,
        pe_inst,
        latest_spot: float = 0.0,
        user_id: int = 1,
        force_refresh: bool = False,
        atm_strike: Optional[float] = None
    ):
        """
        Fetches official 1-minute CE & PE historical candles from Kotak Neo
        (`market-data/1.0/historical/details`) for up to the last 2 working trading days
        and stores them strictly in RAM (`self._mem_candles`), refreshing every 1 minute
        during market hours (or 5 mins off-market). Zero SQLite option candle storage.
        """
        from backend.kotak_service import KotakNeoManager

        key = (u, exp_code, float(ce_strike), float(pe_strike))
        anchor_strike = float(atm_strike if atm_strike is not None else ((ce_strike + pe_strike) / 2.0))
        now_t = time.time()
        now_ist = datetime.now(IST)
        hhmm = now_ist.hour * 100 + now_ist.minute
        is_mkt = (now_ist.weekday() < 5) and (915 <= hhmm <= 1529)
        ttl = 55.0 if is_mkt else 300.0

        last_sync = self._hist_sync_meta.get(key, 0.0)
        series = self._mem_candles.get(key, {})
        # If we already synced recently AND have multi-bar history in RAM, skip refetch
        if not force_refresh and (now_t - last_sync) < ttl and len(series) > 5:
            return

        mgr = KotakNeoManager.get_instance(user_id)
        if not mgr.consumer_key and not (mgr.is_connected and mgr.trade_token):
            return

        from_d = (now_ist - timedelta(days=7)).strftime("%Y-%m-%d")
        to_d = now_ist.strftime("%Y-%m-%d")

        ce_rows = mgr.get_historical_candles(ce_inst.exchange_segment, ce_inst.token, interval="1min", from_date=from_d, to_date=to_d)
        pe_rows = mgr.get_historical_candles(pe_inst.exchange_segment, pe_inst.token, interval="1min", from_date=from_d, to_date=to_d)
        if not ce_rows or not pe_rows:
            return

        ce_map: Dict[int, Tuple[datetime, List[Any]]] = {}
        for r in ce_rows:
            try:
                dt_r = datetime.fromisoformat(str(r[0])).astimezone(IST)
                if 915 <= (dt_r.hour * 100 + dt_r.minute) <= 1529:
                    ts = int(dt_r.replace(second=0, microsecond=0).timestamp())
                    ce_map[ts] = (dt_r, r)
            except Exception:
                continue

        matched: Dict[int, Dict[str, Any]] = {}
        dates_set = set()
        now_min_ts = int(now_ist.replace(second=0, microsecond=0).timestamp())

        for pr in pe_rows:
            try:
                dt_p = datetime.fromisoformat(str(pr[0])).astimezone(IST)
                if not (915 <= (dt_p.hour * 100 + dt_p.minute) <= 1529):
                    continue
                ts = int(dt_p.replace(second=0, microsecond=0).timestamp())
                if ts not in ce_map:
                    continue
                _, cr = ce_map[ts]
                ce_o, ce_h, ce_l, ce_c = float(cr[1]), float(cr[2]), float(cr[3]), float(cr[4])
                pe_o, pe_h, pe_l, pe_c = float(pr[1]), float(pr[2]), float(pr[3]), float(pr[4])
                ce_v = max(0, int(float(cr[5] or 0)))
                pe_v = max(0, int(float(pr[5] or 0)))

                o = round(ce_o + pe_o, 2)
                c = round(ce_c + pe_c, 2)
                # TradingView synthetic spread high/low bounds (ce_h+pe_l, ce_l+pe_h)
                h = round(max(o, c, ce_h + pe_l, ce_l + pe_h), 2)
                l = round(min(o, c, ce_h + pe_l, ce_l + pe_h), 2)
                d_str = dt_p.strftime("%Y-%m-%d")
                dates_set.add(d_str)

                matched[ts] = {
                    "underlying": u,
                    "expiry_code": exp_code,
                    "strike": anchor_strike,
                    "ce_strike": float(ce_strike),
                    "pe_strike": float(pe_strike),
                    "candle_ts": ts,
                    "candle_date": d_str,
                    "ce_open": ce_o, "ce_high": ce_h, "ce_low": ce_l, "ce_close": ce_c, "ce_vol": max(1, ce_v),
                    "pe_open": pe_o, "pe_high": pe_h, "pe_low": pe_l, "pe_close": pe_c, "pe_vol": max(1, pe_v),
                    "straddle_open": o, "straddle_high": h, "straddle_low": l, "straddle_close": c,
                    "straddle_vol": max(2, ce_v + pe_v),
                    "spot_open": latest_spot,
                    "spot_close": latest_spot,
                    "source": "KOTAK_HISTORICAL"
                }
            except Exception:
                continue

        if not matched:
            return

        # Keep only the latest 2 working trading days (e.g. Friday + Monday on Mondays, Prev Working Day + Today otherwise)
        keep_dates = set(sorted(dates_set)[-2:])
        existing = self._mem_candles.get(key, {})
        active_live_bar = existing.get(now_min_ts) if is_mkt else None

        new_series = {ts: bar for ts, bar in matched.items() if bar["candle_date"] in keep_dates}
        # Preserve the exact simultaneous tick-by-tick active 1m candle in progress during market hours
        if active_live_bar and now_min_ts in existing:
            new_series[now_min_ts] = existing[now_min_ts]

        self._mem_candles[key] = new_series
        self._hist_sync_meta[key] = now_t

    def _get_live_batch_option_quotes(self, user_id: int, ce_inst, pe_inst, cache_key: Optional[Tuple[Any, ...]] = None) -> Dict[str, Dict[str, Any]]:
        from backend.kotak_service import KotakNeoManager

        now_t = time.time()
        if cache_key:
            c = self._opt_quote_cache.get(cache_key)
            if c and (now_t - c[0]) < 2.0:
                return c[1]

        manager = KotakNeoManager.get_instance(user_id)
        if (not manager.is_connected and not manager.consumer_key) or not ce_inst or not pe_inst:
            return {}
        try:
            q = manager.get_batch_quotes([
                {"segment": ce_inst.exchange_segment, "token": ce_inst.token, "symbol": ce_inst.trading_symbol},
                {"segment": pe_inst.exchange_segment, "token": pe_inst.token, "symbol": pe_inst.trading_symbol},
            ])
            if cache_key and q:
                self._opt_quote_cache[cache_key] = (now_t, q)
            return q
        except Exception as e:
            logger.warning(f"Batch option quote error in straddle algo: {e}")
            return {}

    def _record_tick_in_memory(
        self,
        u: str,
        exp_code: str,
        atm_strike: float,
        ce_strike: float,
        pe_strike: float,
        candle_ts: int,
        date_str: str,
        ce_q: Dict[str, Any],
        pe_q: Dict[str, Any],
        ce_token: str,
        pe_token: str,
        spot_live: float
    ) -> Optional[Dict[str, Any]]:
        """Updates the pure in-memory 1-minute OHLCV bar from a live Kotak quote snapshot."""
        ce_ltp = float(ce_q.get("ltp") or 0.0)
        pe_ltp = float(pe_q.get("ltp") or 0.0)
        if ce_ltp <= 0 or pe_ltp <= 0:
            return None

        ce_cum_v = int(ce_q.get("volume") or 0)
        pe_cum_v = int(pe_q.get("volume") or 0)
        prev_ce_v = self._last_broker_vol.get(str(ce_token), ce_cum_v)
        prev_pe_v = self._last_broker_vol.get(str(pe_token), pe_cum_v)
        self._last_broker_vol[str(ce_token)] = ce_cum_v
        self._last_broker_vol[str(pe_token)] = pe_cum_v

        ce_v_delta = max(0, ce_cum_v - prev_ce_v)
        pe_v_delta = max(0, pe_cum_v - prev_pe_v)
        ce_atp = float(ce_q.get("avg_cost") or 0.0)
        pe_atp = float(pe_q.get("avg_cost") or 0.0)
        broker_atp = round(ce_atp + pe_atp, 2) if (ce_atp > 0 and pe_atp > 0) else 0.0

        key = (u, exp_code, float(ce_strike), float(pe_strike))
        series = self._mem_candles.setdefault(key, {})

        # Keep at most last 2 trading sessions (760 1m bars) in RAM to bound memory cleanly
        if len(series) > 800:
            oldest_keys = sorted(series.keys())[:len(series) - 760]
            for ok in oldest_keys:
                series.pop(ok, None)

        strad_ltp = round(ce_ltp + pe_ltp, 2)
        cur_bar = series.get(candle_ts)

        if cur_bar is None:
            cur_bar = {
                "underlying": u,
                "expiry_code": exp_code,
                "strike": float(atm_strike),
                "ce_strike": float(ce_strike),
                "pe_strike": float(pe_strike),
                "candle_ts": int(candle_ts),
                "candle_date": date_str,
                "ce_open": ce_ltp, "ce_high": ce_ltp, "ce_low": ce_ltp, "ce_close": ce_ltp,
                "ce_vol": max(1, ce_v_delta),
                "pe_open": pe_ltp, "pe_high": pe_ltp, "pe_low": pe_ltp, "pe_close": pe_ltp,
                "pe_vol": max(1, pe_v_delta),
                "straddle_open": strad_ltp, "straddle_high": strad_ltp,
                "straddle_low": strad_ltp, "straddle_close": strad_ltp,
                "straddle_vol": max(2, ce_v_delta + pe_v_delta),
                "ce_atp": ce_atp,
                "pe_atp": pe_atp,
                "broker_atp": broker_atp,
                "spot_open": spot_live,
                "spot_close": spot_live,
                "source": "KOTAK_LIVE"
            }
            series[candle_ts] = cur_bar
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
            cur_bar["ce_atp"] = ce_atp or cur_bar.get("ce_atp", 0.0)
            cur_bar["pe_atp"] = pe_atp or cur_bar.get("pe_atp", 0.0)
            if broker_atp > 0:
                cur_bar["broker_atp"] = broker_atp
            cur_bar["spot_close"] = spot_live

        return cur_bar

    def get_live_ws_snapshot(self) -> Dict[str, Any]:
        """Returns lightweight O(1) dictionary snapshot for WebSocket MARKET_TICK broadcasts."""
        return dict(self._live_ws_snapshot)

    def _compute_today_pnl_and_trades(
        self,
        now_ist: Optional[datetime] = None,
        live_ltp_map: Optional[Dict[str, Tuple[float, float, float]]] = None
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
        """
        Computes today's Realized, Unrealized, and Total Day P&L for NIFTY, SENSEX, and COMBINED (NIFTY + SENSEX).
        """
        _, today_start_ts, _ = self._today_bounds_ist(now_ist)
        with get_db() as conn:
            rows = conn.execute("""
                SELECT * FROM straddle_algo_trades
                WHERE entry_ts >= ? OR status = 'OPEN'
                ORDER BY id DESC LIMIT 200
            """, (today_start_ts,)).fetchall()
            all_today = [dict(r) for r in rows]

        summary: Dict[str, Dict[str, Any]] = {
            "NIFTY": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0, "open_count": 0},
            "SENSEX": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0, "open_count": 0},
            "COMBINED": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0, "open_count": 0}
        }
        by_sym: Dict[str, List[Dict[str, Any]]] = {"NIFTY": [], "SENSEX": []}

        for t in all_today:
            sym = (t.get("underlying") or "").upper()
            if sym not in summary:
                continue
            summary[sym]["trades_count"] += 1
            summary["COMBINED"]["trades_count"] += 1

            if t["status"] == "OPEN":
                summary[sym]["open_count"] += 1
                summary["COMBINED"]["open_count"] += 1

                cur_triple = (live_ltp_map or {}).get(sym)
                if cur_triple and cur_triple[2] > 0:
                    cur_ce, cur_pe, cur_strad = cur_triple
                else:
                    snap = self._live_ws_snapshot.get(sym, {})
                    cur_strad = float(snap.get("straddle_ltp") or t["entry_straddle_price"] or 0.0)
                    cur_ce = float(snap.get("ce_ltp") or t["entry_ce_price"] or 0.0)
                    cur_pe = float(snap.get("pe_ltp") or t["entry_pe_price"] or 0.0)

                en_p = float(t["entry_straddle_price"] or 0.0)
                qty = int(t["quantity"] or 0)
                is_short = (t["side"] == "SELL")
                unr = round(((en_p - cur_strad) if is_short else (cur_strad - en_p)) * qty, 2)
                t["current_straddle_price"] = round(cur_strad, 2)
                t["current_ce_price"] = round(cur_ce, 2)
                t["current_pe_price"] = round(cur_pe, 2)
                t["unrealized_pnl"] = unr
                summary[sym]["unrealized"] = round(summary[sym]["unrealized"] + unr, 2)
                summary["COMBINED"]["unrealized"] = round(summary["COMBINED"]["unrealized"] + unr, 2)
            else:
                rp = float(t.get("realized_pnl") or 0.0)
                t["unrealized_pnl"] = 0.0
                summary[sym]["realized"] = round(summary[sym]["realized"] + rp, 2)
                summary["COMBINED"]["realized"] = round(summary["COMBINED"]["realized"] + rp, 2)

            by_sym[sym].append(t)

        for key in ("NIFTY", "SENSEX", "COMBINED"):
            summary[key]["total"] = round(summary[key]["realized"] + summary[key]["unrealized"], 2)

        return summary, by_sym, all_today

    def _refresh_ws_meta(
        self,
        underlying: str,
        cur_bar: Optional[Dict[str, Any]] = None,
        ce_ltp: float = 0.0,
        pe_ltp: float = 0.0
    ):
        """Updates self._live_ws_snapshot[underlying] and COMBINED day P&L snapshot."""
        u = underlying.upper()
        _, today_start_ts, _ = self._today_bounds_ist()
        try:
            with get_db() as conn:
                cfg_row = conn.execute("SELECT * FROM straddle_algo_config WHERE underlying = ?", (u,)).fetchone()
                cfg = dict(cfg_row) if cfg_row else {}
                last_log = conn.execute("SELECT MAX(id) FROM straddle_algo_logs WHERE underlying = ?", (u,)).fetchone()
                last_trd = conn.execute("SELECT MAX(id) FROM straddle_algo_trades WHERE underlying = ?", (u,)).fetchone()
        except Exception:
            cfg = {}
            last_log = last_trd = None

        last_log_id = int(last_log[0] or 0) if last_log else 0
        last_trade_id = int(last_trd[0] or 0) if last_trd else 0

        strad_ltp = round(ce_ltp + pe_ltp, 2) if (ce_ltp > 0 and pe_ltp > 0) else (float(cur_bar["straddle_close"]) if cur_bar else 0.0)

        prev_snap = self._live_ws_snapshot.get(u, {})
        eff_ce = round(ce_ltp, 2) if ce_ltp > 0 else float(prev_snap.get("ce_ltp") or 0.0)
        eff_pe = round(pe_ltp, 2) if pe_ltp > 0 else float(prev_snap.get("pe_ltp") or 0.0)
        eff_strad = strad_ltp or float(prev_snap.get("straddle_ltp") or 0.0)

        summary, _, _ = self._compute_today_pnl_and_trades(
            live_ltp_map={u: (eff_ce, eff_pe, eff_strad)} if eff_strad > 0 else None
        )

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
            if base.get("has_prev_bars"):
                prev_vwap = round(p_pv / p_v, 2) if p_v > 0 else round(oc2, 2)

        broker_atp = float(cur_bar.get("broker_atp") or 0.0) if cur_bar else float(prev_snap.get("broker_atp") or 0.0)

        now_ist = datetime.now(IST)
        is_waiting = self._is_waiting_for_0916(now_ist)
        self._live_ws_snapshot[u] = {
            "underlying": u,
            "waiting_for_0916": is_waiting,
            "expiry_code": "" if is_waiting else (cur_bar["expiry_code"] if cur_bar else prev_snap.get("expiry_code", "")),
            "atm_strike": None if is_waiting else (int(cur_bar["strike"]) if cur_bar else prev_snap.get("atm_strike", 0)),
            "ce_strike": None if is_waiting else (int(cur_bar.get("ce_strike") or cur_bar["strike"]) if cur_bar else prev_snap.get("ce_strike", 0)),
            "pe_strike": None if is_waiting else (int(cur_bar.get("pe_strike") or cur_bar["strike"]) if cur_bar else prev_snap.get("pe_strike", 0)),
            "ce_ltp": 0.0 if is_waiting else eff_ce,
            "pe_ltp": 0.0 if is_waiting else eff_pe,
            "straddle_ltp": 0.0 if is_waiting else eff_strad,
            "broker_atp": 0.0 if is_waiting else broker_atp,
            "curr_day_vwap": None if is_waiting else (curr_vwap if curr_vwap is not None else prev_snap.get("curr_day_vwap")),
            "prev_day_vwap": None if is_waiting else (prev_vwap if prev_vwap is not None else prev_snap.get("prev_day_vwap")),
            "live_bar": None if is_waiting else ({
                "time": int(cur_bar["candle_ts"]),
                "open": float(cur_bar["straddle_open"]),
                "high": float(cur_bar["straddle_high"]),
                "low": float(cur_bar["straddle_low"]),
                "close": float(cur_bar["straddle_close"]),
                "volume": int(cur_bar["straddle_vol"]),
                "ce_close": float(cur_bar["ce_close"]),
                "pe_close": float(cur_bar["pe_close"]),
                "spot_close": float(cur_bar.get("spot_close") or 0.0)
            } if cur_bar else prev_snap.get("live_bar")),
            "config": cfg,
            "pnl": summary[u],
            "last_log_id": last_log_id,
            "last_trade_id": last_trade_id,
            "updated_at": time.time()
        }
        self._live_ws_snapshot["COMBINED"] = summary["COMBINED"]

    def enforce_intraday_cutoff_for_underlying(self, underlying: str, live_ce: float = 0.0, live_pe: float = 0.0):
        """
        Enforces strict intraday rules:
        - Auto-closes ANY open trade (AUTO or MANUAL) from today at/after 15:15 IST,
          or any stale open trade from a previous calendar day.
        """
        u = underlying.upper()
        now_ist = datetime.now(IST)
        hhmm = now_ist.hour * 100 + now_ist.minute
        is_weekday = now_ist.weekday() < 5
        today_str, today_start_ts, _ = self._today_bounds_ist(now_ist)

        lock = self._algo_locks.get(u)
        if not lock:
            return

        with lock:
            open_trade = self._get_open_trade(u)
            if not open_trade:
                return

            entry_ts = int(open_trade.get("entry_ts") or 0)
            is_stale_prev_day = entry_ts < today_start_ts
            is_today_eod = is_weekday and hhmm >= 1515

            if not (is_stale_prev_day or is_today_eod):
                return

            # Resolve exit price from live Kotak quotes if not supplied
            ex_ce_strike = float(open_trade.get("ce_strike") or open_trade["strike"])
            ex_pe_strike = float(open_trade.get("pe_strike") or open_trade["strike"])
            ce_px, pe_px = live_ce, live_pe
            if ce_px <= 0 or pe_px <= 0:
                try:
                    from backend.instrument_master import InstrumentMaster
                    master = InstrumentMaster.get_instance()
                    exp_code = open_trade["expiry_code"]
                    ce_inst = master.resolve_option(ex_ce_strike, "CE", exp_code, underlying=u)
                    pe_inst = master.resolve_option(ex_pe_strike, "PE", exp_code, underlying=u)
                    if ce_inst and pe_inst:
                        q = self._get_live_batch_option_quotes(1, ce_inst, pe_inst, cache_key=(u, exp_code, ex_ce_strike, ex_pe_strike))
                        ce_q = q.get(str(ce_inst.token)) or q.get(ce_inst.trading_symbol) or {}
                        pe_q = q.get(str(pe_inst.token)) or q.get(pe_inst.trading_symbol) or {}
                        ce_px = float(ce_q.get("ltp") or ce_px)
                        pe_px = float(pe_q.get("ltp") or pe_px)
                except Exception:
                    pass

            if ce_px <= 0:
                ce_px = float(open_trade.get("entry_ce_price") or 0.0)
            if pe_px <= 0:
                pe_px = float(open_trade.get("entry_pe_price") or 0.0)

            exit_strad = round(ce_px + pe_px, 2)
            t_mode = str(open_trade.get("trade_mode") or ("PAPER" if open_trade.get("is_paper", 1) else "REAL")).upper()
            algo_id = str(open_trade.get("algo_id") or f"SEBI_STRADDLE_{u}_V1")
            side_to_close = "BUY" if open_trade["side"] == "SELL" else "SELL"
            now_ts = int(now_ist.timestamp())
            now_ist_str = now_ist.strftime("%d %b %H:%M:%S")
            prefix = "Previous Session Intraday Cleanup" if is_stale_prev_day else "3:15 PM Intraday Auto Square-Off (15:15 IST)"
            exec_res = self._execute_straddle_legs(
                u=u, exp_code=open_trade["expiry_code"], atm_strike=float(open_trade["strike"]),
                ce_strike=ex_ce_strike, pe_strike=ex_pe_strike,
                side=side_to_close, lots=int(open_trade["lots"]), quantity=int(open_trade["quantity"]),
                trade_mode=t_mode, trigger_type="EOD_SQOFF", algo_id=algo_id,
                signal_reason=f"{prefix}: Mandatory EOD Square-Off at {now_ist_str}",
                strategy_params={"trade_id": open_trade["id"], "rule": "15:15 IST Intraday Cutoff", "ce_strike": ex_ce_strike, "pe_strike": ex_pe_strike},
                is_exit=True, ref_ce_price=ce_px, ref_pe_price=pe_px
            )
            if not exec_res.get("ok"):
                logger.error(f"CRITICAL: Failed 15:15 {t_mode} square-off for {u}: {exec_res.get('error')}")
                return

            ce_px = float(exec_res.get("ce_price") or ce_px)
            pe_px = float(exec_res.get("pe_price") or pe_px)
            exit_strad = round(ce_px + pe_px, 2)
            entry_p = float(open_trade["entry_straddle_price"])
            qty = int(open_trade["quantity"])
            is_short = (open_trade["side"] == "SELL")
            pnl = round(((entry_p - exit_strad) if is_short else (exit_strad - entry_p)) * qty, 2)
            reason = f"{prefix} [{t_mode}]: Closed {open_trade['side']} Straddle @ ₹{exit_strad:.2f} | Realized P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}."

            with get_db() as conn:
                conn.execute("""
                    UPDATE straddle_algo_trades
                    SET exit_ts = ?, exit_time_ist = ?, exit_ce_price = ?, exit_pe_price = ?,
                        exit_straddle_price = ?, exit_vwap = ?, exit_reason = ?,
                        ce_exit_order_id = ?, pe_exit_order_id = ?,
                        realized_pnl = ?, status = 'CLOSED'
                    WHERE id = ?
                """, (
                    now_ts, now_ist_str, ce_px, pe_px,
                    exit_strad, exit_strad, reason,
                    exec_res.get("ce_order_id"), exec_res.get("pe_order_id"),
                    pnl, open_trade["id"]
                ))
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET position_status = 'FLAT', below_vwap_streak = 0, above_vwap_streak = 0,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (u,))
                conn.commit()

            self._insert_algo_log(
                u, now_ts, now_ist.strftime("%d %b %H:%M"), today_str,
                float(open_trade["strike"]),
                exit_strad, exit_strad, exit_strad, exit_strad, exit_strad,
                "SHORT_OPEN" if is_short else "LONG_OPEN", "FLAT",
                0, 0, "INTRA_SQOFF", reason
            )
            logger.info(f"⚡ [ALGO {u}] {prefix} @ ₹{exit_strad:.2f} | PnL: {pnl:.2f}")

    async def start_recorder_loop(self):
        """
        Live Kotak Neo 1-minute in-memory option candle builder & autonomous Straddle Algo engine:
        - Strictly NO DB storage of option candles (`_mem_candles` in RAM only).
        - During market hours (09:15–15:30 IST Mon-Fri), fetches live broker quotes in ONE batch call,
          constructing exact 1-minute OHLCV candles in memory, updating live WS ticks, and enforcing
          the 15:15 IST intraday auto square-off & cutoff rule.
        """
        from backend.instrument_master import InstrumentMaster
        from backend.kotak_service import KotakNeoManager
        from backend.market_engine import market_engine

        self.is_running = True
        logger.info("Straddle Algo pure-live Kotak 1-min in-memory engine started (zero DB candle storage).")
        while self.is_running:
            is_market_active = False
            try:
                now_ist = datetime.now(IST)
                # Nightly refresh at 00:00 IST (clears stale chart candles & old logs cleanly)
                await asyncio.to_thread(self._run_nightly_reset_if_needed, now_ist)

                is_weekday = now_ist.weekday() < 5
                hhmm = now_ist.hour * 100 + now_ist.minute

                # Wait until 09:16 IST on weekdays before locking ATM strike, plotting chart, or fetching options
                if is_weekday and 916 <= hhmm <= 1529:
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
                                idx_q = await asyncio.to_thread(self._get_live_index_quote, u, 1)
                                anchor_spot = idx_q.get("open_915") or idx_q.get("spot") or 0.0
                                spot_live = idx_q.get("spot") or anchor_spot

                            if not anchor_spot or anchor_spot <= 0:
                                continue

                            atm_strike = float(round(anchor_spot / step) * step)
                            exps = master.get_sorted_expiries(underlying=u)
                            if not exps:
                                continue
                            cfg_u = self._get_config_row(u)
                            cfg_exp = (cfg_u.get("expiry_code") or "").strip()
                            exp_match = next((e["code"] for e in exps if e["code"].upper() == cfg_exp.upper()), None) if cfg_exp else None
                            exp_code = exp_match or exps[0]["code"]
                            off_val = self._normalize_strike_offset(u, cfg_u.get("strike_offset") or 0)
                            ce_strike, pe_strike = self._resolve_ce_pe_strikes(atm_strike, off_val)
                            ce_inst = master.resolve_option(ce_strike, "CE", exp_code, underlying=u)
                            pe_inst = master.resolve_option(pe_strike, "PE", exp_code, underlying=u)
                            if ce_inst and pe_inst:
                                targets.append({"segment": ce_inst.exchange_segment, "token": ce_inst.token, "symbol": ce_inst.trading_symbol})
                                targets.append({"segment": pe_inst.exchange_segment, "token": pe_inst.token, "symbol": pe_inst.trading_symbol})
                                resolved_meta[u] = (exp_code, atm_strike, ce_strike, pe_strike, ce_inst, pe_inst, spot_live)

                        if len(targets) > 2:
                            quotes = await asyncio.to_thread(manager.get_batch_quotes, targets)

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

                            for u, (exp_code, atm_strike, ce_strike, pe_strike, ce_inst, pe_inst, spot_live) in resolved_meta.items():
                                fresh_spot = market_engine.sensex_spot if u == "SENSEX" else market_engine.nifty_spot
                                if fresh_spot and fresh_spot > 0:
                                    spot_live = fresh_spot

                                ce_q = quotes.get(str(ce_inst.token)) or quotes.get(ce_inst.trading_symbol) or {}
                                pe_q = quotes.get(str(pe_inst.token)) or quotes.get(pe_inst.trading_symbol) or {}
                                ce_ltp = float(ce_q.get("ltp") or 0.0)
                                pe_ltp = float(pe_q.get("ltp") or 0.0)
                                if ce_ltp <= 0 or pe_ltp <= 0:
                                    continue

                                market_engine.symbol_ltp_cache[str(ce_inst.token)] = ce_ltp
                                market_engine.symbol_ltp_cache[ce_inst.trading_symbol] = ce_ltp
                                market_engine.symbol_ltp_cache[str(pe_inst.token)] = pe_ltp
                                market_engine.symbol_ltp_cache[pe_inst.trading_symbol] = pe_ltp

                                cur_bar = self._record_tick_in_memory(
                                    u, exp_code, atm_strike, ce_strike, pe_strike, candle_ts, date_str,
                                    ce_q, pe_q, ce_inst.token, pe_inst.token, spot_live
                                )

                                # Strict 3:15 PM Intraday Auto Square-Off even if algo is paused/manual
                                if hhmm >= 1515:
                                    await asyncio.to_thread(self.enforce_intraday_cutoff_for_underlying, u, ce_ltp, pe_ltp)

                                if cur_bar:
                                    await asyncio.to_thread(self._refresh_ws_meta, u, dict(cur_bar), ce_ltp, pe_ltp)

                            # Fetch updated 1-minute historical bars from Kotak every 60s
                            if (time.time() - self._last_hist_sync_wall) >= 60.0:
                                self._last_hist_sync_wall = time.time()
                                for u, (exp_code, atm_strike, ce_strike, pe_strike, ce_inst, pe_inst, spot_live) in resolved_meta.items():
                                    await asyncio.to_thread(
                                        self._sync_kotak_historical_straddle,
                                        u, exp_code, ce_strike, pe_strike, ce_inst, pe_inst, spot_live, 1, True, atm_strike
                                    )

                # Evaluate independent NIFTY & SENSEX 1m Straddle Algos + 15:15 cutoff periodically (every 3s)
                if (time.time() - self._last_eval_wall) >= 3.0:
                    self._last_eval_wall = time.time()
                    await asyncio.to_thread(self.evaluate_algo_for_all)
                    if not is_market_active:
                        for sym in ("NIFTY", "SENSEX"):
                            await asyncio.to_thread(self.enforce_intraday_cutoff_for_underlying, sym)
                            await asyncio.to_thread(self._refresh_ws_meta, sym)
            except Exception as e:
                logger.warning(f"Straddle recorder/algo loop error: {e}")

            await asyncio.sleep(1.0 if is_market_active else 5.0)

    def get_straddle_chart_data(
        self,
        underlying: str = "NIFTY",
        tf: int = 1,
        expiry_code: Optional[str] = None,
        strike_offset: Optional[int] = None,
        user_id: int = 1
    ) -> Dict[str, Any]:
        """
        Builds ATM Straddle / OTM Strangle OHLCV chart strictly from live broker (Kotak Neo) 1-minute candles
        held in RAM (zero SQLite option candle storage, zero Black-Scholes fake estimates).
        - ATM Strike: Anchored to today's 09:15 Open from Kotak Quotes.
        - CE Strike = ATM + strike_offset; PE Strike = ATM - strike_offset (0 = Straddle, 50..500 = Strangle).
        - VWAP Source: (open + close) / 2.
        """
        from backend.instrument_master import InstrumentMaster
        from backend.market_engine import market_engine

        u = (underlying or "NIFTY").upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"
        is_sensex = (u == "SENSEX")
        step = 100.0 if is_sensex else 50.0
        tf_val = int(tf) if int(tf) in (1, 2, 3, 5, 10) else 1

        now_ist = datetime.now(IST)
        today_str = now_ist.strftime("%Y-%m-%d")
        self._run_nightly_reset_if_needed(now_ist)

        cfg = self._get_config_row(u)
        off_val = self._normalize_strike_offset(u, strike_offset if strike_offset is not None else (cfg.get("strike_offset") or 0))
        eff_exp_input = expiry_code if (expiry_code is not None and str(expiry_code).strip() != "") else ((cfg.get("expiry_code") or "").strip() or None)
        config_locked, lock_reason = self.is_strike_or_expiry_locked(u, now_ist)

        # Hold in WAITING state before 09:16 IST on trading days: do NOT calculate ATM or plot yesterday's ATM chart
        if self._is_waiting_for_0916(now_ist):
            master = InstrumentMaster.get_instance()
            exps = master.get_sorted_expiries(underlying=u)
            exp_code = eff_exp_input or (exps[0]["code"] if exps else "")
            exp_display = exp_code
            for e in exps:
                if e["code"].upper() == exp_code.upper():
                    exp_code = e["code"]
                    exp_display = e.get("display") or exp_code
                    break
            return {
                "status": "waiting",
                "waiting_for_0916": True,
                "underlying": u,
                "tf": tf_val,
                "expiry_code": exp_code,
                "expiry_display": exp_display,
                "strike_offset": off_val,
                "strategy_type": "ATM Straddle" if off_val == 0 else f"OTM Strangle (±{off_val})",
                "config_locked": config_locked,
                "lock_reason": lock_reason,
                "atm_strike": None,
                "ce_strike": None,
                "pe_strike": None,
                "lot_size": 20 if is_sensex else 65,
                "message": "Waiting for 09:16 IST to lock today's 09:15 ATM strike. Previous day ATM chart is hidden until 09:16 IST.",
                "trades": self._get_trades_for_dates(u, [today_str]),
                "pnl_history": [],
                "candles": [],
                "data_stats": {
                    "total_1m_bars": 0,
                    "recorded_1m_bars": 0,
                    "estimated_1m_bars": 0,
                    "prev_day_bars": 0,
                    "curr_day_bars": 0,
                    "displayed_bars": 0
                }
            }

        # 1. Resolve live Spot & 09:15 Open directly from Kotak Neo Quotes
        idx_q = self._get_live_index_quote(u, user_id=user_id)
        curr_915_open = float(idx_q.get("open_915") or 0.0)
        latest_spot = float(idx_q.get("spot") or curr_915_open or 0.0)

        if curr_915_open <= 0:
            return {
                "status": "error",
                "message": f"Waiting for live Kotak {u} index quote to anchor 09:15 ATM strike.",
                "candles": []
            }

        atm_strike = float(round(curr_915_open / step) * step)
        ce_strike, pe_strike = self._resolve_ce_pe_strikes(atm_strike, off_val)

        # 2. Resolve CE and PE instruments from InstrumentMaster
        master = InstrumentMaster.get_instance()
        expiries = master.get_sorted_expiries(underlying=u)
        if not expiries:
            return {"status": "error", "message": f"No expiries loaded for {u}", "candles": []}

        selected_exp_obj = expiries[0]
        if eff_exp_input:
            match = next((e for e in expiries if e["code"].upper() == eff_exp_input.upper()), None)
            if match:
                selected_exp_obj = match

        exp_code = selected_exp_obj["code"]
        exp_display = selected_exp_obj["display"]

        ce_inst = master.resolve_option(ce_strike, "CE", exp_code, underlying=u)
        pe_inst = master.resolve_option(pe_strike, "PE", exp_code, underlying=u)
        if not ce_inst or not pe_inst:
            return {
                "status": "error",
                "message": f"Could not resolve {u} {int(ce_strike)} CE / {int(pe_strike)} PE for {exp_code}",
                "candles": []
            }

        # 3. Sync 2-day 1m historical CE+PE candles from Kotak Neo in RAM (cached 55s market / 300s off-market)
        key = (u, exp_code, float(ce_strike), float(pe_strike))
        self._sync_kotak_historical_straddle(
            u, exp_code, ce_strike, pe_strike, ce_inst, pe_inst,
            latest_spot=latest_spot, user_id=user_id, atm_strike=atm_strike
        )

        # 4. Fetch live batch option quotes from Kotak Neo for current tick & ATP
        quotes = self._get_live_batch_option_quotes(user_id, ce_inst, pe_inst, cache_key=key)
        ce_q = quotes.get(str(ce_inst.token)) or quotes.get(ce_inst.trading_symbol) or {}
        pe_q = quotes.get(str(pe_inst.token)) or quotes.get(pe_inst.trading_symbol) or {}

        ce_live_ltp = float(ce_q.get("ltp") or market_engine.get_option_price(ce_inst.trading_symbol, ce_strike, "CE", ce_inst.token) or 0.0)
        pe_live_ltp = float(pe_q.get("ltp") or market_engine.get_option_price(pe_inst.trading_symbol, pe_strike, "PE", pe_inst.token) or 0.0)
        ce_atp = float(ce_q.get("avg_cost") or 0.0)
        pe_atp = float(pe_q.get("avg_cost") or 0.0)
        broker_atp = round(ce_atp + pe_atp, 2) if (ce_atp > 0 and pe_atp > 0) else None
        ce_open_day = float(ce_q.get("open") or 0.0)
        pe_open_day = float(pe_q.get("open") or 0.0)
        broker_day_open = round(ce_open_day + pe_open_day, 2) if (ce_open_day > 0 and pe_open_day > 0) else None
        ce_prev_close = float(ce_q.get("prev_close") or 0.0)
        pe_prev_close = float(pe_q.get("prev_close") or 0.0)
        broker_prev_close = round(ce_prev_close + pe_prev_close, 2) if (ce_prev_close > 0 and pe_prev_close > 0) else None

        # 4. Seed current live 1m snapshot bar in RAM if buffer doesn't have an active tick yet
        series_map = self._mem_candles.get(key, {})
        if ce_live_ltp > 0 and pe_live_ltp > 0:
            is_mkt = (now_ist.weekday() < 5) and (915 <= (now_ist.hour * 100 + now_ist.minute) <= 1529)
            if is_mkt:
                snap_dt = now_ist.replace(second=0, microsecond=0)
                snap_ts = int(snap_dt.timestamp())
                self._record_tick_in_memory(
                    u, exp_code, atm_strike, ce_strike, pe_strike, snap_ts, today_str,
                    ce_q, pe_q, ce_inst.token, pe_inst.token, latest_spot
                )
            elif not series_map:
                # Market closed & freshly restarted: create a single authentic broker close snapshot bar
                snap_dt = now_ist.replace(hour=15, minute=29, second=0, microsecond=0)
                if now_ist.hour < 9 or (now_ist.hour == 9 and now_ist.minute < 15) or now_ist.weekday() >= 5:
                    snap_dt = now_ist.replace(second=0, microsecond=0)
                snap_ts = int(snap_dt.timestamp())
                strad_ltp = round(ce_live_ltp + pe_live_ltp, 2)
                self._mem_candles.setdefault(key, {})[snap_ts] = {
                    "underlying": u,
                    "expiry_code": exp_code,
                    "strike": float(atm_strike),
                    "ce_strike": float(ce_strike),
                    "pe_strike": float(pe_strike),
                    "candle_ts": snap_ts,
                    "candle_date": snap_dt.strftime("%Y-%m-%d"),
                    "ce_open": ce_live_ltp, "ce_high": ce_live_ltp, "ce_low": ce_live_ltp, "ce_close": ce_live_ltp,
                    "ce_vol": int(ce_q.get("volume") or 1),
                    "pe_open": pe_live_ltp, "pe_high": pe_live_ltp, "pe_low": pe_live_ltp, "pe_close": pe_live_ltp,
                    "pe_vol": int(pe_q.get("volume") or 1),
                    "straddle_open": strad_ltp, "straddle_high": strad_ltp,
                    "straddle_low": strad_ltp, "straddle_close": strad_ltp,
                    "straddle_vol": max(2, int(ce_q.get("volume") or 0) + int(pe_q.get("volume") or 0)),
                    "ce_atp": ce_atp, "pe_atp": pe_atp,
                    "broker_atp": broker_atp or 0.0,
                    "spot_open": latest_spot, "spot_close": latest_spot,
                    "source": "KOTAK_LIVE_SNAPSHOT"
                }

        series_map = self._mem_candles.get(key, {})
        raw_bars = [dict(series_map[ts]) for ts in sorted(series_map.keys())]

        dates_present = sorted({b["candle_date"] for b in raw_bars})
        selected_dates = dates_present[-2:] if len(dates_present) >= 2 else (dates_present[-1:] if dates_present else [today_str])
        prev_day_date = selected_dates[0] if len(selected_dates) == 2 else None
        curr_day_date = selected_dates[-1]

        bars_1m: List[Dict[str, Any]] = []
        for b in raw_bars:
            if b["candle_date"] not in selected_dates:
                continue
            is_prev = (prev_day_date is not None and b["candle_date"] == prev_day_date)
            bars_1m.append({
                "ts": int(b["candle_ts"]),
                "date": b["candle_date"],
                "session": "PREV" if is_prev else "CURR",
                "open": float(b["straddle_open"]),
                "high": float(b["straddle_high"]),
                "low": float(b["straddle_low"]),
                "close": float(b["straddle_close"]),
                "volume": max(1, int(b["straddle_vol"] or 1)),
                "ce_close": float(b["ce_close"]),
                "pe_close": float(b["pe_close"]),
                "spot_close": float(b.get("spot_close") or latest_spot),
                "is_recorded": True
            })

        # 5. Resample to selected timeframe (1, 2, 3, 5, 10 min aligned to 09:15 IST per day)
        if tf_val == 1:
            resampled = bars_1m
        else:
            buckets: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
            bucket_order: List[Tuple[str, int]] = []
            for bar in bars_1m:
                dt_b = datetime.fromtimestamp(bar["ts"], tz=IST)
                mins_since_open = (dt_b.hour * 60 + dt_b.minute) - (9 * 60 + 15)
                b_idx = max(0, mins_since_open // tf_val)
                bkey = (bar["date"], b_idx)
                if bkey not in buckets:
                    buckets[bkey] = []
                    bucket_order.append(bkey)
                buckets[bkey].append(bar)

            resampled = []
            for bkey in bucket_order:
                grp = buckets[bkey]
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
                    "is_recorded": True
                })

        # 6. Compute VWAPs strictly over genuine fetched live broker bars (source = (O + C) / 2)
        prev_cum_pv = 0.0
        prev_cum_vol = 0.0
        curr_cum_pv = 0.0
        curr_cum_vol = 0.0

        prev_day_bars_count = 0
        curr_day_bars_count = 0
        has_prev_bars = prev_day_date is not None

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

            prev_day_vwap = None
            if has_prev_bars:
                prev_cum_pv += src_oc2 * vol
                prev_cum_vol += vol
                prev_day_vwap = round(prev_cum_pv / prev_cum_vol, 2) if prev_cum_vol > 0 else round(src_oc2, 2)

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
                "is_recorded": True
            })

        if tf_val == 1 and resampled:
            self._vwap_bases[u] = {
                "last_ts": last_bar_ts,
                "has_prev_bars": has_prev_bars,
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
        if raw_bars and ce_live_ltp > 0 and pe_live_ltp > 0:
            self._refresh_ws_meta(u, dict(raw_bars[-1]), ce_live_ltp, pe_live_ltp)
        chart_trades = self._get_trades_for_dates(u, selected_dates)
        curr_bars_1m = [b for b in bars_1m if b.get("session") == "CURR"]
        pnl_history, pnl_stats = self._build_intraday_pnl_history(curr_bars_1m, chart_trades)
        trades_920_today = []
        if curr_bars_1m:
            day_min_ts = int(curr_bars_1m[0]["ts"])
            with get_db() as conn:
                trades_920_today = [
                    dict(r) for r in conn.execute(
                        "SELECT * FROM straddle_920_trades WHERE underlying = ? AND entry_ts >= ? ORDER BY id ASC",
                        (u, day_min_ts)
                    ).fetchall()
                ]
        pnl_920_history, pnl_920_stats = self._build_intraday_pnl_history(curr_bars_1m, trades_920_today)
        ce_candles = self._build_leg_candles_with_vwap(raw_bars, selected_dates, prev_day_date, tf_val, "ce")
        pe_candles = self._build_leg_candles_with_vwap(raw_bars, selected_dates, prev_day_date, tf_val, "pe")

        return {
            "status": "success",
            "underlying": u,
            "tf": tf_val,
            "expiry_code": exp_code,
            "expiry_display": exp_display,
            "strike_offset": off_val,
            "strategy_type": "ATM Straddle" if off_val == 0 else f"OTM Strangle (±{off_val})",
            "config_locked": config_locked,
            "lock_reason": lock_reason,
            "atm_strike": int(atm_strike),
            "ce_strike": int(ce_strike),
            "pe_strike": int(pe_strike),
            "lot_size": int(ce_inst.lot_size or (20 if is_sensex else 65)),
            "open_915": round(curr_915_open, 2),
            "live_spot": round(latest_spot, 2),
            "ce_symbol": ce_inst.trading_symbol,
            "pe_symbol": pe_inst.trading_symbol,
            "ce_token": ce_inst.token,
            "pe_token": pe_inst.token,
            "ce_ltp": round(ce_live_ltp, 2),
            "pe_ltp": round(pe_live_ltp, 2),
            "straddle_ltp": round(ce_live_ltp + pe_live_ltp, 2) if (ce_live_ltp > 0 and pe_live_ltp > 0) else (round(latest_candle["close"], 2) if latest_candle else 0.0),
            "broker_atp": broker_atp,
            "broker_day_open": broker_day_open,
            "broker_prev_close": broker_prev_close,
            "curr_day_vwap": latest_candle["curr_day_vwap"] if latest_candle else None,
            "prev_day_vwap": latest_candle["prev_day_vwap"] if latest_candle else None,
            "prev_day_date": prev_day_date,
            "curr_day_date": curr_day_date,
            "prev_day_label": _fmt_day_label(prev_day_date),
            "curr_day_label": _fmt_day_label(curr_day_date),
            "data_stats": {
                "total_1m_bars": len(bars_1m),
                "recorded_1m_bars": len(bars_1m),
                "estimated_1m_bars": 0,
                "prev_day_bars": prev_day_bars_count,
                "curr_day_bars": curr_day_bars_count,
                "displayed_bars": len(enriched_candles)
            },
            "trades": chart_trades,
            "pnl_history": pnl_history,
            "pnl_stats": pnl_stats,
            "pnl_920_history": pnl_920_history,
            "pnl_920_stats": pnl_920_stats,
            "ce_candles": ce_candles,
            "pe_candles": pe_candles,
            "candles": enriched_candles
        }

    def _build_leg_candles_with_vwap(
        self,
        raw_bars: List[Dict[str, Any]],
        selected_dates: List[str],
        prev_day_date: Optional[str],
        tf_val: int,
        prefix: str
    ) -> List[Dict[str, Any]]:
        """Builds resampled CE or PE OHLCV candles with Prev-Day and Current-Day VWAPs ((O+C)/2)."""
        bars_1m: List[Dict[str, Any]] = []
        for b in raw_bars:
            if b["candle_date"] not in selected_dates:
                continue
            is_prev = (prev_day_date is not None and b["candle_date"] == prev_day_date)
            bars_1m.append({
                "ts": int(b["candle_ts"]),
                "date": b["candle_date"],
                "session": "PREV" if is_prev else "CURR",
                "open": float(b.get(f"{prefix}_open") or 0.0),
                "high": float(b.get(f"{prefix}_high") or 0.0),
                "low": float(b.get(f"{prefix}_low") or 0.0),
                "close": float(b.get(f"{prefix}_close") or 0.0),
                "volume": max(1, int(b.get(f"{prefix}_vol") or 1)),
            })
        if tf_val == 1:
            resampled = bars_1m
        else:
            buckets: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
            order: List[Tuple[str, int]] = []
            for bar in bars_1m:
                dt_b = datetime.fromtimestamp(bar["ts"], tz=IST)
                b_idx = max(0, ((dt_b.hour * 60 + dt_b.minute) - (9 * 60 + 15)) // tf_val)
                bkey = (bar["date"], b_idx)
                if bkey not in buckets:
                    buckets[bkey] = []
                    order.append(bkey)
                buckets[bkey].append(bar)
            resampled = [{
                "ts": buckets[k][0]["ts"],
                "date": buckets[k][0]["date"],
                "session": buckets[k][0]["session"],
                "open": buckets[k][0]["open"],
                "high": round(max(x["high"] for x in buckets[k]), 2),
                "low": round(min(x["low"] for x in buckets[k]), 2),
                "close": buckets[k][-1]["close"],
                "volume": sum(x["volume"] for x in buckets[k]),
            } for k in order]

        prev_pv = prev_v = curr_pv = curr_v = 0.0
        has_prev = prev_day_date is not None
        out: List[Dict[str, Any]] = []
        for bar in resampled:
            oc2 = (bar["open"] + bar["close"]) / 2.0
            vol = max(1.0, float(bar["volume"]))
            p_vwap = None
            if has_prev:
                prev_pv += oc2 * vol
                prev_v += vol
                p_vwap = round(prev_pv / prev_v, 2) if prev_v > 0 else round(oc2, 2)
            c_vwap = None
            if bar["session"] == "CURR":
                curr_pv += oc2 * vol
                curr_v += vol
                c_vwap = round(curr_pv / curr_v, 2) if curr_v > 0 else round(oc2, 2)
            out.append({
                "time": bar["ts"],
                "ist_time": datetime.fromtimestamp(bar["ts"], tz=IST).strftime("%d %b %H:%M"),
                "session": bar["session"],
                "open": bar["open"],
                "high": bar["high"],
                "low": bar["low"],
                "close": bar["close"],
                "volume": int(bar["volume"]),
                "prev_day_vwap": p_vwap,
                "curr_day_vwap": c_vwap,
            })
        return out

    # =========================================================================
    # INDEPENDENT AUTONOMOUS 1-MIN STRADDLE ALGO ENGINE (PAPER TRADING ONLY)
    # =========================================================================

    def _build_intraday_pnl_history(
        self,
        curr_bars_1m: List[Dict[str, Any]],
        trades: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Reconstructs today's minute-by-minute P&L equity curve (Realized + Unrealized MTM)
        starting from 09:15 IST morning open, capturing exact intraday Peak & Bottom P&L.
        """
        if not curr_bars_1m:
            return [], {
                "current_pnl": 0.0,
                "peak_pnl": 0.0,
                "peak_time_ist": None,
                "bottom_pnl": 0.0,
                "bottom_time_ist": None,
                "trades_count": len(trades or [])
            }

        prepared_trades = []
        for t in (trades or []):
            en_ts = int(t.get("entry_ts") or 0)
            ex_ts = int(t.get("exit_ts") or 0) if t.get("status") == "CLOSED" and t.get("exit_ts") else None
            prepared_trades.append({
                "entry_min_ts": (en_ts // 60) * 60,
                "exit_min_ts": ((ex_ts // 60) * 60) if ex_ts is not None else None,
                "is_closed": (t.get("status") == "CLOSED" and ex_ts is not None),
                "is_short": (str(t.get("side") or "SELL").upper() == "SELL"),
                "entry_p": float(t.get("entry_straddle_price") or 0.0),
                "qty": int(t.get("quantity") or 0),
                "realized_pnl": float(t.get("realized_pnl") or 0.0),
            })

        points: List[Dict[str, Any]] = []
        peak_pnl = 0.0
        peak_time_ist: Optional[str] = None
        bottom_pnl = 0.0
        bottom_time_ist: Optional[str] = None

        for bar in curr_bars_1m:
            b_ts = int(bar["ts"])
            b_high = float(bar["high"])
            b_low = float(bar["low"])
            b_close = float(bar["close"])
            ist_label = datetime.fromtimestamp(b_ts, tz=IST).strftime("%d %b %H:%M")

            realized_before = 0.0
            realized_at_close = 0.0
            unr_close = 0.0
            intra_best_delta = 0.0
            intra_worst_delta = 0.0

            for tr in prepared_trades:
                en_m = tr["entry_min_ts"]
                ex_m = tr["exit_min_ts"]
                qty = tr["qty"]
                en_p = tr["entry_p"]
                is_short = tr["is_short"]

                if tr["is_closed"] and ex_m is not None:
                    if ex_m < b_ts:
                        realized_before += tr["realized_pnl"]
                    if ex_m <= b_ts:
                        realized_at_close += tr["realized_pnl"]

                # Active at the close of bar b_ts
                if en_m <= b_ts and (not tr["is_closed"] or (ex_m is not None and ex_m > b_ts)):
                    unr_close += ((en_p - b_close) if is_short else (b_close - en_p)) * qty

                # Intra-bar excursion for trades already open entering bar b_ts
                if en_m < b_ts and (not tr["is_closed"] or (ex_m is not None and ex_m >= b_ts)):
                    best_px = b_low if is_short else b_high
                    worst_px = b_high if is_short else b_low
                    intra_best_delta += ((en_p - best_px) if is_short else (best_px - en_p)) * qty
                    intra_worst_delta += ((en_p - worst_px) if is_short else (worst_px - en_p)) * qty

            close_pnl = round(realized_at_close + unr_close, 2)
            intra_high = round(max(close_pnl, realized_before + intra_best_delta), 2)
            intra_low = round(min(close_pnl, realized_before + intra_worst_delta), 2)

            if peak_time_ist is None or intra_high > peak_pnl:
                peak_pnl = intra_high
                peak_time_ist = ist_label
            if bottom_time_ist is None or intra_low < bottom_pnl:
                bottom_pnl = intra_low
                bottom_time_ist = ist_label

            points.append({
                "time": b_ts,
                "ist_time": ist_label,
                "pnl": close_pnl,
                "high_pnl": intra_high,
                "low_pnl": intra_low,
                "realized": round(realized_at_close, 2),
                "unrealized": round(unr_close, 2),
            })

        return points, {
            "current_pnl": points[-1]["pnl"] if points else 0.0,
            "peak_pnl": round(peak_pnl, 2),
            "peak_time_ist": peak_time_ist,
            "bottom_pnl": round(bottom_pnl, 2),
            "bottom_time_ist": bottom_time_ist,
            "trades_count": len(prepared_trades),
        }

    def _get_trades_for_dates(self, underlying: str, dates: List[str]) -> List[Dict[str, Any]]:
        try:
            _, today_start_ts, _ = self._today_bounds_ist()
            with get_db() as conn:
                rows = conn.execute("""
                    SELECT * FROM straddle_algo_trades
                    WHERE underlying = ? AND (entry_ts >= ? OR status = 'OPEN')
                    ORDER BY id ASC LIMIT 200
                """, (underlying.upper(), today_start_ts)).fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []

    def _get_static_egress_ip(self) -> str:
        """Resolves and caches server public static IP for SEBI Algo Audit Trail."""
        if self._static_ip_cache:
            return self._static_ip_cache
        try:
            with urllib.request.urlopen("https://api.ipify.org", timeout=2.0) as r:
                ip = r.read().decode("utf-8").strip()
                if ip:
                    self._static_ip_cache = ip
                    return ip
        except Exception:
            pass
        try:
            self._static_ip_cache = socket.gethostbyname(socket.gethostname())
        except Exception:
            self._static_ip_cache = "127.0.0.1"
        return self._static_ip_cache

    def _check_sebi_ops_throttle(self, leg_count: int = 2) -> bool:
        """
        Enforces SEBI OPS safety ceiling (< 10 orders/sec threshold -> cap at 8 orders/sec).
        Returns True if safe to proceed, False if throttled.
        """
        now_t = time.time()
        with self._order_rate_lock:
            self._order_timestamps = [t for t in self._order_timestamps if (now_t - t) < 1.0]
            if len(self._order_timestamps) + leg_count > 8:
                return False
            for _ in range(leg_count):
                self._order_timestamps.append(now_t)
        return True

    def _record_sebi_audit(
        self,
        algo_id: str,
        execution_mode: str,
        trigger_type: str,
        underlying: str,
        trading_symbol: str,
        exchange_segment: str,
        token: str,
        transaction_type: str,
        quantity: int,
        lots: int,
        order_status: str,
        fill_price: float,
        signal_reason: str,
        strategy_params: Dict[str, Any],
        trade_id: Optional[int] = None,
        client_order_tag: Optional[str] = None,
        broker_order_id: Optional[str] = None,
        broker_response: Optional[Any] = None,
        latency_ms: int = 0,
        user_id: int = 1
    ):
        """Records tamper-evident order & signal reason audit row per SEBI Retail Algo Circular."""
        now_ist = datetime.now(IST)
        try:
            with get_db() as conn:
                conn.execute("""
                    INSERT INTO algo_order_audit_log (
                        created_at, timestamp_epoch, algo_id, execution_mode, trigger_type,
                        underlying, trade_id, trading_symbol, exchange_segment, token,
                        transaction_type, quantity, lots, product, order_type,
                        client_order_tag, broker_order_id, order_status, fill_price,
                        signal_reason, strategy_params_json, client_static_ip,
                        user_id, broker_response_json, latency_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'MIS', 'MKT', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    now_ist.isoformat(timespec="milliseconds"),
                    time.time(),
                    algo_id,
                    execution_mode.upper(),
                    trigger_type.upper(),
                    underlying.upper(),
                    trade_id,
                    trading_symbol,
                    exchange_segment,
                    str(token),
                    transaction_type,
                    int(quantity),
                    int(lots),
                    client_order_tag or "",
                    broker_order_id or "",
                    order_status,
                    round(float(fill_price or 0.0), 2),
                    signal_reason,
                    json.dumps(strategy_params, default=str),
                    self._get_static_egress_ip(),
                    user_id,
                    json.dumps(broker_response, default=str) if broker_response is not None else "",
                    int(latency_ms)
                ))
                conn.commit()
        except Exception as e:
            logger.error(f"Failed writing SEBI audit log: {e}")

    def _execute_straddle_legs(
        self,
        u: str,
        exp_code: str,
        atm_strike: float,
        side: str,
        lots: int,
        quantity: int,
        trade_mode: str,
        trigger_type: str,
        algo_id: str,
        signal_reason: str,
        strategy_params: Dict[str, Any],
        is_exit: bool = False,
        ref_ce_price: float = 0.0,
        ref_pe_price: float = 0.0,
        user_id: int = 1,
        ce_strike: Optional[float] = None,
        pe_strike: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Unified Paper/Real broker execution wrapper for CE+PE straddle/strangle legs with full SEBI audit logging.
        """
        from backend.instrument_master import InstrumentMaster
        from backend.kotak_service import KotakNeoManager

        t_mode = "REAL" if str(trade_mode).upper() == "REAL" else "PAPER"
        trans = "S" if side.upper() == "SELL" else "B"
        action_word = "SELL" if trans == "S" else "BUY"

        eff_ce_strike = float(ce_strike if ce_strike is not None else atm_strike)
        eff_pe_strike = float(pe_strike if pe_strike is not None else atm_strike)
        master = InstrumentMaster.get_instance()
        ce_inst = master.resolve_option(eff_ce_strike, "CE", exp_code, underlying=u)
        pe_inst = master.resolve_option(eff_pe_strike, "PE", exp_code, underlying=u)
        if not ce_inst or not pe_inst:
            raise RuntimeError(f"Could not resolve {u} {int(eff_ce_strike)} CE / {int(eff_pe_strike)} PE for expiry {exp_code}")

        ce_px = float(ref_ce_price or 0.0)
        pe_px = float(ref_pe_price or 0.0)

        if t_mode == "PAPER":
            for inst, px in ((ce_inst, ce_px), (pe_inst, pe_px)):
                self._record_sebi_audit(
                    algo_id=algo_id, execution_mode="PAPER", trigger_type=trigger_type,
                    underlying=u, trading_symbol=inst.trading_symbol,
                    exchange_segment=inst.exchange_segment, token=inst.token,
                    transaction_type=trans, quantity=quantity, lots=lots,
                    order_status="PAPER_SIMULATED", fill_price=px,
                    signal_reason=signal_reason, strategy_params=strategy_params,
                    client_order_tag=f"PPR_{u}_{trans}", broker_order_id="PAPER",
                    user_id=user_id
                )
            return {
                "ok": True,
                "trade_mode": "PAPER",
                "ce_price": round(ce_px, 2),
                "pe_price": round(pe_px, 2),
                "ce_order_id": None,
                "pe_order_id": None
            }

        # REAL BROKER EXECUTION PATH
        mgr = KotakNeoManager.get_instance(user_id)
        if not mgr.is_connected or not mgr.trade_token or mgr.is_session_expired():
            err_msg = "Kotak 2FA session not connected or expired. Cannot place REAL broker order."
            for inst in (ce_inst, pe_inst):
                self._record_sebi_audit(
                    algo_id=algo_id, execution_mode="REAL", trigger_type=trigger_type,
                    underlying=u, trading_symbol=inst.trading_symbol,
                    exchange_segment=inst.exchange_segment, token=inst.token,
                    transaction_type=trans, quantity=quantity, lots=lots,
                    order_status="BLOCKED_NO_SESSION", fill_price=0.0,
                    signal_reason=signal_reason, strategy_params=strategy_params,
                    broker_response={"error": err_msg}, user_id=user_id
                )
            return {"ok": False, "error": err_msg}

        if not self._check_sebi_ops_throttle(leg_count=2):
            err_msg = "SEBI OPS Throttle protection triggered (>8 orders/sec)."
            for inst in (ce_inst, pe_inst):
                self._record_sebi_audit(
                    algo_id=algo_id, execution_mode="REAL", trigger_type=trigger_type,
                    underlying=u, trading_symbol=inst.trading_symbol,
                    exchange_segment=inst.exchange_segment, token=inst.token,
                    transaction_type=trans, quantity=quantity, lots=lots,
                    order_status="BLOCKED_THROTTLE", fill_price=0.0,
                    signal_reason=signal_reason, strategy_params=strategy_params,
                    broker_response={"error": err_msg}, user_id=user_id
                )
            return {"ok": False, "error": err_msg}

        tag_prefix = "STG_X" if is_exit else "STG_E"
        leg_results = []
        for idx_l, (inst, ref_p) in enumerate(((ce_inst, ce_px), (pe_inst, pe_px))):
            t0 = time.time()
            leg_payload = {
                "trading_symbol": inst.trading_symbol,
                "exchange_segment": inst.exchange_segment,
                "token": inst.token,
                "action": action_word,
                "quantity": quantity,
                "order_type": "MKT",
                "product": "MIS",
                "tag": f"{tag_prefix}_{u[:3]}"
            }
            res = mgr.place_order_leg(leg_payload, is_exit=is_exit)
            lat_ms = int((time.time() - t0) * 1000)
            ord_id = res.get("order_id")
            ok_leg = (res.get("status") == "success" and bool(ord_id))
            leg_results.append((inst, res, ord_id, ok_leg, lat_ms, ref_p))

            self._record_sebi_audit(
                algo_id=algo_id, execution_mode="REAL", trigger_type=trigger_type,
                underlying=u, trading_symbol=inst.trading_symbol,
                exchange_segment=inst.exchange_segment, token=inst.token,
                transaction_type=trans, quantity=quantity, lots=lots,
                order_status="PLACED" if ok_leg else "FAILED",
                fill_price=ref_p if ok_leg else 0.0,
                signal_reason=signal_reason, strategy_params=strategy_params,
                client_order_tag=leg_payload["tag"], broker_order_id=ord_id,
                broker_response=res, latency_ms=lat_ms, user_id=user_id
            )

            # Emergency unwind if 1st leg filled on entry and 2nd leg failed
            if idx_l == 1 and not ok_leg and not is_exit and leg_results[0][3]:
                unwind_action = "BUY" if trans == "S" else "SELL"
                unwind_trans = "B" if trans == "S" else "S"
                u_inst = leg_results[0][0]
                u_res = mgr.place_order_leg({
                    "trading_symbol": u_inst.trading_symbol,
                    "exchange_segment": u_inst.exchange_segment,
                    "token": u_inst.token,
                    "action": unwind_action,
                    "quantity": quantity,
                    "order_type": "MKT",
                    "product": "MIS",
                    "tag": f"STG_U_{u[:3]}"
                }, is_exit=True)
                self._record_sebi_audit(
                    algo_id=algo_id, execution_mode="REAL", trigger_type="EMERGENCY_UNWIND",
                    underlying=u, trading_symbol=u_inst.trading_symbol,
                    exchange_segment=u_inst.exchange_segment, token=u_inst.token,
                    transaction_type=unwind_trans, quantity=quantity, lots=lots,
                    order_status="EXECUTED" if u_res.get("status") == "success" else "FAILED",
                    fill_price=leg_results[0][5],
                    signal_reason=f"Emergency unwind after 2nd leg ({inst.trading_symbol}) failed: {res.get('message')}",
                    strategy_params=strategy_params,
                    client_order_tag=f"STG_U_{u[:3]}", broker_order_id=u_res.get("order_id"),
                    broker_response=u_res, user_id=user_id
                )

        ce_res = leg_results[0]
        pe_res = leg_results[1]
        if not (ce_res[3] and pe_res[3]):
            err = f"CE={ce_res[1].get('message')} | PE={pe_res[1].get('message')}"
            return {"ok": False, "error": err}

        # Resolve true broker fill prices cleanly
        time.sleep(0.35)
        ce_fill = ce_res[5]
        pe_fill = pe_res[5]
        try:
            f1 = mgr.get_order_fill_price(ce_res[2])
            if f1 and f1.get("fill_price") and float(f1["fill_price"]) > 0:
                ce_fill = float(f1["fill_price"])
            f2 = mgr.get_order_fill_price(pe_res[2])
            if f2 and f2.get("fill_price") and float(f2["fill_price"]) > 0:
                pe_fill = float(f2["fill_price"])
        except Exception:
            pass

        # Update fill prices cleanly on audit rows
        try:
            with get_db() as conn:
                conn.execute("UPDATE algo_order_audit_log SET fill_price = ?, order_status = 'EXECUTED' WHERE broker_order_id = ? AND order_status = 'PLACED'", (round(ce_fill, 2), ce_res[2]))
                conn.execute("UPDATE algo_order_audit_log SET fill_price = ?, order_status = 'EXECUTED' WHERE broker_order_id = ? AND order_status = 'PLACED'", (round(pe_fill, 2), pe_res[2]))
                conn.commit()
        except Exception:
            pass

        return {
            "ok": True,
            "trade_mode": "REAL",
            "ce_price": round(ce_fill, 2),
            "pe_price": round(pe_fill, 2),
            "ce_order_id": str(ce_res[2]),
            "pe_order_id": str(pe_res[2])
        }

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
        self,
        underlying: str,
        candle_ts: int,
        candle_time_ist: str,
        candle_date: str,
        strike: float,
        s_open: float,
        s_high: float,
        s_low: float,
        s_close: float,
        curr_vwap: float,
        pos_before: str,
        pos_after: str,
        below_streak: int,
        above_streak: int,
        decision: str,
        reason: str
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
                    round(s_open, 2), round(s_high, 2), round(s_low, 2), round(s_close, 2), round(curr_vwap, 2),
                    pos_before, pos_after, int(below_streak), int(above_streak), decision, reason
                ))
                conn.commit()
        except Exception as e:
            logger.warning(f"Failed to insert straddle_algo_log: {e}")

    def evaluate_algo_for_all(self):
        for u in ("NIFTY", "SENSEX"):
            try:
                self.enforce_intraday_cutoff_for_underlying(u)
                self.evaluate_algo_for_underlying(u)
            except Exception as e:
                logger.warning(f"Algo evaluation error for {u}: {e}")
        try:
            from backend.straddle_920 import straddle_920_service
            from backend.scalp_engine import scalp_service
            straddle_920_service.evaluate_all()
            scalp_service.check_sl_triggers()
        except Exception as e:
            logger.warning(f"9:20 / Scalp evaluation error: {e}")

    def evaluate_algo_for_underlying(self, underlying: str):
        """
        Evaluates newly closed 1-minute live broker candles for the given underlying ('NIFTY' or 'SENSEX').
        Rules (1-min TF, Current Day VWAP with source OC2, Paper Trading ONLY):
          - Entry / Re-entry: 1st 1m candle closes below VWAP + 2nd consecutive candle is RED (Close < Open)
            and completely below VWAP (High < VWAP).
          - Exit: 2 consecutive 1m candles close ABOVE Current-Day VWAP.
          - Intraday Rule: At 15:15 IST (3:15 PM), close any open trade immediately and take NO new trades after 15:15 IST.
        """
        u = underlying.upper()
        lock = self._algo_locks.get(u)
        if not lock:
            return

        with lock:
            now_ist = datetime.now(IST)
            if self._is_waiting_for_0916(now_ist):
                return

            cfg = self._get_config_row(u)
            if not cfg.get("is_running"):
                return

            chart_res = self.get_straddle_chart_data(
                underlying=u,
                tf=1,
                expiry_code=cfg.get("expiry_code") or None,
                strike_offset=self._normalize_strike_offset(u, cfg.get("strike_offset") or 0),
                user_id=1
            )
            if chart_res.get("status") != "success" or not chart_res.get("candles"):
                return

            now_ts = int(time.time())
            exp_code = chart_res.get("expiry_code")
            atm_strike = float(chart_res.get("atm_strike") or 0)
            ce_strike = float(chart_res.get("ce_strike") or atm_strike)
            pe_strike = float(chart_res.get("pe_strike") or atm_strike)
            off_val = int(chart_res.get("strike_offset") or 0)
            ce_sym = chart_res.get("ce_symbol") or ""
            pe_sym = chart_res.get("pe_symbol") or ""
            lot_size = int(chart_res.get("lot_size") or (20 if u == "SENSEX" else 65))
            lots = max(1, int(cfg.get("lots") or 1))
            quantity = lots * lot_size

            # Only evaluate closed 1-min live candles from current session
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
            trade_mode = "REAL" if str(cfg.get("trade_mode") or "PAPER").upper() == "REAL" else "PAPER"
            algo_id = str(cfg.get("algo_id") or f"SEBI_STRADDLE_{u}_V1")

            for b in new_bars:
                b_ts = int(b["time"])
                b_ist = b["ist_time"]
                b_date = b["date"]
                b_open = float(b["open"])
                b_high = float(b["high"])
                b_close = float(b["close"])
                b_vwap = float(b["curr_day_vwap"])
                b_dt = datetime.fromtimestamp(b_ts, tz=IST)
                b_hhmm = b_dt.hour * 100 + b_dt.minute

                # Reset streaks cleanly at the start of a fresh session (09:15 candle)
                if b_dt.hour == 9 and b_dt.minute == 15:
                    below_streak = 0
                    above_streak = 0

                open_trade = self._get_open_trade(u)
                pos_before = (
                    "SHORT_OPEN" if (open_trade and open_trade["side"] == "SELL")
                    else ("LONG_OPEN" if (open_trade and open_trade["side"] == "BUY") else "FLAT")
                )

                strat_snapshot = {
                    "candle_time_ist": b_ist,
                    "open": b_open, "high": b_high, "low": float(b["low"]), "close": b_close,
                    "curr_day_vwap": b_vwap, "atm_strike": atm_strike, "ce_strike": ce_strike,
                    "pe_strike": pe_strike, "strike_offset": off_val, "expiry": exp_code,
                    "spot": b.get("spot_close"), "lots": lots, "quantity": quantity
                }

                # Hard Intraday Cutoff at/after 15:15 IST (3:15 PM)
                if b_hhmm >= 1515:
                    below_streak = 0
                    above_streak = 0
                    if open_trade:
                        ot_mode = str(open_trade.get("trade_mode") or ("PAPER" if open_trade.get("is_paper", 1) else "REAL")).upper()
                        ex_ce_s = float(open_trade.get("ce_strike") or open_trade["strike"])
                        ex_pe_s = float(open_trade.get("pe_strike") or open_trade["strike"])
                        side_to_close = "BUY" if open_trade["side"] == "SELL" else "SELL"
                        eod_reason = f"[Rule4 15:15 Cutoff: ✓] Closing {open_trade['side']} @ ₹{b_close:.2f}"
                        exec_res = self._execute_straddle_legs(
                            u=u, exp_code=open_trade["expiry_code"], atm_strike=float(open_trade["strike"]),
                            ce_strike=ex_ce_s, pe_strike=ex_pe_s,
                            side=side_to_close, lots=int(open_trade["lots"]), quantity=int(open_trade["quantity"]),
                            trade_mode=ot_mode, trigger_type="EOD_SQOFF", algo_id=algo_id,
                            signal_reason=eod_reason, strategy_params=strat_snapshot,
                            is_exit=True, ref_ce_price=float(b.get("ce_close") or 0.0),
                            ref_pe_price=float(b.get("pe_close") or 0.0)
                        )
                        if exec_res.get("ok"):
                            ce_ex = float(exec_res.get("ce_price") or b.get("ce_close") or 0.0)
                            pe_ex = float(exec_res.get("pe_price") or b.get("pe_close") or 0.0)
                            exit_p = round(ce_ex + pe_ex, 2) if (ce_ex > 0 and pe_ex > 0) else b_close
                            entry_p = float(open_trade["entry_straddle_price"])
                            qty = int(open_trade["quantity"])
                            is_short = (open_trade["side"] == "SELL")
                            pnl = round(((entry_p - exit_p) if is_short else (exit_p - entry_p)) * qty, 2)
                            reason = f"[Rule4 15:15 Cutoff: ✓] Auto Square-Off [{ot_mode}] @ ₹{exit_p:.2f} | P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}"
                            with get_db() as conn:
                                conn.execute("""
                                    UPDATE straddle_algo_trades
                                    SET exit_ts = ?, exit_time_ist = ?, exit_ce_price = ?, exit_pe_price = ?,
                                        exit_straddle_price = ?, exit_vwap = ?, exit_reason = ?,
                                        ce_exit_order_id = ?, pe_exit_order_id = ?,
                                        realized_pnl = ?, status = 'CLOSED'
                                    WHERE id = ?
                                """, (
                                    b_ts, b_ist, ce_ex, pe_ex, exit_p, b_vwap, reason,
                                    exec_res.get("ce_order_id"), exec_res.get("pe_order_id"),
                                    pnl, open_trade["id"]
                                ))
                                conn.commit()
                            pos_after = "FLAT"
                            decision = "INTRA_SQOFF"
                        else:
                            pos_after = pos_before
                            decision = "REAL_BLOCKED"
                            reason = f"[Rule4 15:15 Cutoff] Real broker square-off error: {exec_res.get('error')}"
                    else:
                        pos_after = "FLAT"
                        decision = "EOD_CUTOFF"
                        reason = f"[Rule4 15:15 Cutoff: ✓] No new entries allowed at/after 15:15 IST ({b_ist}). Staying FLAT."
                    self._insert_algo_log(
                        u, b_ts, b_ist, b_date, atm_strike,
                        b_open, b_high, float(b["low"]), b_close, b_vwap,
                        pos_before, pos_after, below_streak, above_streak, decision, reason
                    )
                    last_eval_ts = b_ts
                    continue

                is_below = b_close < b_vwap
                is_above = b_close > b_vwap
                is_red = b_close < b_open
                is_full_below = b_high < b_vwap

                c1_txt = f"Close<VWAP {'✓' if is_below else '✗'}"
                c2_txt = f"RED {'✓' if is_red else '✗(Green)'}"
                c3_txt = f"Full<VWAP {'✓' if is_full_below else '✗(H≥VWAP)'}"

                pos_after = pos_before
                decision = "STAY_FLAT"
                reason = ""

                if pos_before == "FLAT":
                    if is_above:
                        below_streak = 0
                        above_streak += 1
                        if exec_mode == "AUTO":
                            decision = "STAY_FLAT"
                            reason = f"[{c1_txt}] Close ₹{b_close:.2f} > VWAP ₹{b_vwap:.2f} | FullRed reset 0/2 → Staying FLAT."
                        else:
                            decision = "MANUAL_WATCH"
                            reason = f"[MANUAL] [{c1_txt}] Close ₹{b_close:.2f} > VWAP ₹{b_vwap:.2f} | FullRed reset 0/2."
                    elif is_below:
                        above_streak = 0
                        if exec_mode == "AUTO":
                            if is_red and is_full_below:
                                below_streak += 1
                                if below_streak >= 2:
                                    sig_reason = (
                                        f"[{c1_txt}] [{c2_txt}] [{c3_txt}] | FullRed=2/2 → Entered {trade_mode} SELL @ ₹{b_close:.2f} "
                                        f"(O ₹{b_open:.2f}, H ₹{b_high:.2f} < VWAP ₹{b_vwap:.2f}, C ₹{b_close:.2f})"
                                    )
                                    exec_res = self._execute_straddle_legs(
                                        u=u, exp_code=exp_code, atm_strike=atm_strike,
                                        ce_strike=ce_strike, pe_strike=pe_strike,
                                        side="SELL", lots=lots, quantity=quantity,
                                        trade_mode=trade_mode, trigger_type="AUTO", algo_id=algo_id,
                                        signal_reason=sig_reason, strategy_params=strat_snapshot,
                                        is_exit=False,
                                        ref_ce_price=float(b.get("ce_close") or 0.0),
                                        ref_pe_price=float(b.get("pe_close") or 0.0)
                                    )
                                    if exec_res.get("ok"):
                                        ce_en = float(exec_res.get("ce_price") or b.get("ce_close") or 0.0)
                                        pe_en = float(exec_res.get("pe_price") or b.get("pe_close") or 0.0)
                                        entry_px = round(ce_en + pe_en, 2) if (ce_en > 0 and pe_en > 0) else b_close
                                        is_p_flag = 1 if trade_mode == "PAPER" else 0
                                        with get_db() as conn:
                                            conn.execute("""
                                                INSERT INTO straddle_algo_trades (
                                                    underlying, expiry_code, strike, ce_strike, pe_strike, ce_symbol, pe_symbol,
                                                    side, mode, trade_mode, algo_id, lots, quantity,
                                                    entry_ts, entry_time_ist, entry_ce_price, entry_pe_price,
                                                    entry_straddle_price, entry_vwap, entry_reason,
                                                    ce_entry_order_id, pe_entry_order_id, status, is_paper
                                                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'SELL', 'AUTO', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                                            """, (
                                                u, exp_code, atm_strike, ce_strike, pe_strike, ce_sym, pe_sym,
                                                trade_mode, algo_id, lots, quantity, b_ts, b_ist,
                                                ce_en, pe_en, entry_px, b_vwap, sig_reason,
                                                exec_res.get("ce_order_id"), exec_res.get("pe_order_id"), is_p_flag
                                            ))
                                            conn.commit()
                                        pos_after = "SHORT_OPEN"
                                        decision = "ENTER_SELL"
                                        below_streak = 0
                                        above_streak = 0
                                        reason = sig_reason
                                        logger.info(f"⚡ [ALGO {u}] ENTER_SELL [{trade_mode}] @ ₹{entry_px:.2f} at {b_ist}")
                                    else:
                                        decision = "REAL_BLOCKED"
                                        reason = f"[{c1_txt}] [{c2_txt}] [{c3_txt}] | Signal triggered but {trade_mode} order blocked: {exec_res.get('error')}"
                                else:
                                    decision = "WAIT_BELOW"
                                    reason = f"[{c1_txt}] [{c2_txt}] [{c3_txt}] | FullRed={below_streak}/2 → Waiting 2nd full RED candle < VWAP."
                            else:
                                # Price stayed below VWAP: keep accumulated FullRed count intact (2nd, 3rd, or later red enters!)
                                decision = "WAIT_BELOW"
                                reason = f"[{c1_txt}] [{c2_txt}] [{c3_txt}] | FullRed={below_streak}/2 kept (below VWAP, awaiting full RED < VWAP)."
                        else:
                            decision = "MANUAL_WATCH"
                            reason = f"[MANUAL] [{c1_txt}] [{c2_txt}] [{c3_txt}] | Awaiting manual order."
                    else:
                        above_streak = 0
                        decision = "STAY_FLAT"
                        reason = f"[Close==VWAP] Close ₹{b_close:.2f} = VWAP ₹{b_vwap:.2f} | Staying FLAT (FullRed={below_streak}/2)."

                elif pos_before == "SHORT_OPEN" and open_trade:
                    if is_above:
                        above_streak += 1
                        below_streak = 0
                    else:
                        above_streak = 0
                        below_streak = 0

                    if exec_mode == "AUTO":
                        if above_streak >= 2:
                            ot_mode = str(open_trade.get("trade_mode") or ("PAPER" if open_trade.get("is_paper", 1) else "REAL")).upper()
                            ex_ce_s = float(open_trade.get("ce_strike") or open_trade["strike"])
                            ex_pe_s = float(open_trade.get("pe_strike") or open_trade["strike"])
                            exit_sig = f"[Exit Close>VWAP: ✓ (2/2 consecutive)] C ₹{b_close:.2f} > VWAP ₹{b_vwap:.2f} → Exiting {ot_mode} SHORT."
                            exec_res = self._execute_straddle_legs(
                                u=u, exp_code=open_trade["expiry_code"], atm_strike=float(open_trade["strike"]),
                                ce_strike=ex_ce_s, pe_strike=ex_pe_s,
                                side="BUY", lots=int(open_trade["lots"]), quantity=int(open_trade["quantity"]),
                                trade_mode=ot_mode, trigger_type="AUTO", algo_id=algo_id,
                                signal_reason=exit_sig, strategy_params=strat_snapshot,
                                is_exit=True,
                                ref_ce_price=float(b.get("ce_close") or 0.0),
                                ref_pe_price=float(b.get("pe_close") or 0.0)
                            )
                            if exec_res.get("ok"):
                                ce_ex = float(exec_res.get("ce_price") or b.get("ce_close") or 0.0)
                                pe_ex = float(exec_res.get("pe_price") or b.get("pe_close") or 0.0)
                                exit_px = round(ce_ex + pe_ex, 2) if (ce_ex > 0 and pe_ex > 0) else b_close
                                entry_p = float(open_trade["entry_straddle_price"])
                                qty = int(open_trade["quantity"])
                                pnl = round((entry_p - exit_px) * qty, 2)
                                reason = f"{exit_sig} Exit @ ₹{exit_px:.2f} | P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}."
                                with get_db() as conn:
                                    conn.execute("""
                                        UPDATE straddle_algo_trades
                                        SET exit_ts = ?, exit_time_ist = ?, exit_ce_price = ?, exit_pe_price = ?,
                                            exit_straddle_price = ?, exit_vwap = ?, exit_reason = ?,
                                            ce_exit_order_id = ?, pe_exit_order_id = ?,
                                            realized_pnl = ?, status = 'CLOSED'
                                        WHERE id = ?
                                    """, (
                                        b_ts, b_ist, ce_ex, pe_ex, exit_px, b_vwap, reason,
                                        exec_res.get("ce_order_id"), exec_res.get("pe_order_id"),
                                        pnl, open_trade["id"]
                                    ))
                                    conn.commit()
                                pos_after = "FLAT"
                                decision = "EXIT_SELL"
                                above_streak = 0
                                below_streak = 0
                                logger.info(f"⚡ [ALGO {u}] EXIT_SELL [{ot_mode}] @ ₹{exit_px:.2f} | PnL: {pnl:.2f}")
                            else:
                                decision = "REAL_BLOCKED"
                                reason = f"{exit_sig} Broker exit error: {exec_res.get('error')}"
                        elif is_above:
                            decision = "WARN_ABOVE"
                            reason = f"[Exit Close>VWAP: ✓ (1/2)] C ₹{b_close:.2f} > VWAP ₹{b_vwap:.2f} → Exits if next bar closes > VWAP."
                        else:
                            decision = "HOLD_SHORT"
                            reason = f"[Hold Close≤VWAP: ✓] C ₹{b_close:.2f} ≤ VWAP ₹{b_vwap:.2f} | AboveStreak reset 0/2 → Holding SELL."
                    else:
                        decision = "MANUAL_HOLD"
                        reason = f"[MANUAL] Holding Short @ ₹{open_trade['entry_straddle_price']:.2f} | C ₹{b_close:.2f} vs VWAP ₹{b_vwap:.2f}."

                else:
                    decision = "HOLD_LONG"
                    reason = f"[Hold Long @ ₹{open_trade['entry_straddle_price']:.2f}] C ₹{b_close:.2f} vs VWAP ₹{b_vwap:.2f}."

                self._insert_algo_log(
                    u, b_ts, b_ist, b_date, atm_strike,
                    b_open, b_high, float(b["low"]), b_close, b_vwap,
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

    def start_algo(
        self,
        underlying: str,
        lots: int = 1,
        expiry_code: Optional[str] = None,
        strike_offset: Optional[int] = None
    ) -> Dict[str, Any]:
        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"

        lock = self._algo_locks[u]
        with lock:
            cfg = self._get_config_row(u)
            cur_exp = (cfg.get("expiry_code") or "").strip()
            cur_off = self._normalize_strike_offset(u, cfg.get("strike_offset") or 0)
            exp_val = expiry_code.strip() if expiry_code is not None else cur_exp
            off_val = self._normalize_strike_offset(u, strike_offset) if strike_offset is not None else cur_off

            is_locked, lock_reason = self.is_strike_or_expiry_locked(u)
            if is_locked and (exp_val != cur_exp or off_val != cur_off):
                raise ValueError(lock_reason)

            lots_val = max(1, int(lots or cfg.get("lots") or 1))

            now_ist = datetime.now(IST)
            now_ts = int(time.time())
            hhmm = now_ist.hour * 100 + now_ist.minute
            is_waiting = self._is_waiting_for_0916(now_ist)
            baseline_ts = 0 if is_waiting else int(cfg.get("last_eval_candle_ts") or 0)

            if not is_waiting:
                chart_res = self.get_straddle_chart_data(
                    underlying=u, tf=1, expiry_code=exp_val or None, strike_offset=off_val, user_id=1
                )
                closed_curr = [
                    c for c in (chart_res.get("candles") or [])
                    if c.get("session") == "CURR" and c.get("curr_day_vwap") is not None and (int(c["time"]) + 60) <= now_ts
                ]

                if hhmm >= 917 and closed_curr:
                    latest_closed = closed_curr[-1]
                    today_0915_ts = int(now_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
                    if baseline_ts < today_0915_ts:
                        baseline_ts = int(latest_closed["time"])
                        strat_lbl = f"OTM Strangle ±{off_val}" if off_val > 0 else f"ATM {chart_res.get('atm_strike')}"
                        self._insert_algo_log(
                            u, baseline_ts, latest_closed["ist_time"], latest_closed["date"],
                            float(chart_res.get("atm_strike") or 0),
                            float(latest_closed["open"]), float(latest_closed["high"]),
                            float(latest_closed["low"]), float(latest_closed["close"]),
                            float(latest_closed["curr_day_vwap"]),
                            cfg.get("position_status", "FLAT"), cfg.get("position_status", "FLAT"),
                            0, 0, "ALGO_STARTED",
                            f"Started {u} {strat_lbl} Algo ({cfg.get('exec_mode', 'AUTO')} mode, {lots_val} Lot). Auto square-off at 15:15 IST."
                        )

            with get_db() as conn:
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET is_running = 1, lots = ?, expiry_code = ?, strike_offset = ?,
                        below_vwap_streak = 0, above_vwap_streak = 0,
                        last_eval_candle_ts = ?, started_at = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (lots_val, exp_val, off_val, baseline_ts, now_ist.isoformat(), u))
                conn.commit()
            self._refresh_ws_meta(u)

        return self.get_algo_state(u)

    def set_strike_and_expiry(
        self,
        underlying: str,
        strike_offset: Optional[int] = None,
        expiry_code: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Updates strike_offset (0 = ATM Straddle, 50..500 = OTM Strangle) and/or expiry_code.
        Blocked whenever an intraday position is OPEN OR after 09:15 IST while the algo is running.
        """
        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"

        lock = self._algo_locks[u]
        with lock:
            is_locked, lock_reason = self.is_strike_or_expiry_locked(u)
            if is_locked:
                raise ValueError(lock_reason)

            cfg = self._get_config_row(u)
            new_off = self._normalize_strike_offset(u, strike_offset) if strike_offset is not None else self._normalize_strike_offset(u, cfg.get("strike_offset") or 0)
            new_exp = expiry_code.strip() if expiry_code is not None else (cfg.get("expiry_code") or "")

            changed = (
                new_off != self._normalize_strike_offset(u, cfg.get("strike_offset") or 0)
                or new_exp != (cfg.get("expiry_code") or "")
            )
            with get_db() as conn:
                if changed:
                    conn.execute("""
                        UPDATE straddle_algo_config
                        SET strike_offset = ?, expiry_code = ?,
                            below_vwap_streak = 0, above_vwap_streak = 0,
                            last_eval_candle_ts = 0, updated_at = CURRENT_TIMESTAMP
                        WHERE underlying = ?
                    """, (new_off, new_exp, u))
                else:
                    conn.execute("""
                        UPDATE straddle_algo_config
                        SET strike_offset = ?, expiry_code = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE underlying = ?
                    """, (new_off, new_exp, u))
                conn.commit()

            if changed:
                self._vwap_bases.pop(u, None)
                self._live_ws_snapshot.pop(u, None)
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

    def set_algo_trade_mode(
        self,
        underlying: str,
        trade_mode: str,
        algo_id: Optional[str] = None,
        user_id: int = 1
    ) -> Dict[str, Any]:
        """
        Switches an underlying between 'PAPER' and 'REAL' broker execution safely.
        Requires closed position before switching mode, and active Kotak 2FA session for REAL mode.
        """
        from backend.kotak_service import KotakNeoManager

        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"
        t_norm = "REAL" if str(trade_mode).upper() == "REAL" else "PAPER"

        lock = self._algo_locks[u]
        with lock:
            cfg = self._get_config_row(u)
            open_tr = self._get_open_trade(u)
            if open_tr:
                raise ValueError(f"Cannot switch {u} to {t_norm} mode while a {open_tr.get('trade_mode', 'PAPER')} trade is OPEN. Square off first.")

            if t_norm == "REAL":
                mgr = KotakNeoManager.get_instance(user_id)
                if not mgr.is_connected or not mgr.trade_token or mgr.is_session_expired():
                    raise ValueError("Please log into Kotak Neo 2FA session first before enabling REAL BROKER execution.")

            aid = (algo_id or cfg.get("algo_id") or f"SEBI_STRADDLE_{u}_V1").strip()
            with get_db() as conn:
                conn.execute("""
                    UPDATE straddle_algo_config
                    SET trade_mode = ?, algo_id = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (t_norm, aid, u))
                conn.commit()
            self._refresh_ws_meta(u)
        return self.get_algo_state(u)

    def place_manual_trade(
        self,
        underlying: str,
        action: str,
        lots: int = 1,
        expiry_code: Optional[str] = None,
        strike_offset: Optional[int] = None,
        user_id: int = 1
    ) -> Dict[str, Any]:
        """
        Places a Paper or Real Broker manual Straddle/Strangle SELL or BUY/EXIT order with SEBI audit tracking.
        Enforces 15:15 IST intraday cutoff (no new entries at or after 3:15 PM IST).
        """
        u = underlying.upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"
        act = str(action).upper()
        if act not in ("SELL", "BUY", "EXIT"):
            raise ValueError("Invalid manual straddle action. Expected SELL, BUY, or EXIT.")

        lock = self._algo_locks[u]
        with lock:
            now_ist = datetime.now(IST)
            hhmm = now_ist.hour * 100 + now_ist.minute
            open_trade = self._get_open_trade(u)

            if not open_trade and self._is_waiting_for_0916(now_ist):
                raise ValueError("Waiting until 09:16 IST to lock today's ATM strike. Entries open after 09:16 IST.")

            # Enforce 3:15 PM IST cutoff on new manual entries
            if not open_trade and act in ("SELL", "BUY") and now_ist.weekday() < 5 and hhmm >= 1515:
                raise ValueError("Intraday trading cutoff (3:15 PM IST) has passed. No new trades allowed after 3:15 PM.")

            cfg = self._get_config_row(u)
            trade_mode = "REAL" if str(cfg.get("trade_mode") or "PAPER").upper() == "REAL" else "PAPER"
            algo_id = str(cfg.get("algo_id") or f"SEBI_STRADDLE_{u}_V1")
            exp_val = expiry_code or cfg.get("expiry_code") or None
            off_val = self._normalize_strike_offset(u, strike_offset if strike_offset is not None else (cfg.get("strike_offset") or 0))
            lots_val = max(1, int(lots or cfg.get("lots") or 1))
            chart_res = self.get_straddle_chart_data(
                underlying=u, tf=1, expiry_code=exp_val, strike_offset=off_val, user_id=user_id
            )
            if chart_res.get("status") != "success":
                raise RuntimeError(chart_res.get("message") or "Could not fetch live straddle quote")

            exp_code = chart_res["expiry_code"]
            atm_strike = float(chart_res["atm_strike"])
            ce_strike = float(chart_res.get("ce_strike") or atm_strike)
            pe_strike = float(chart_res.get("pe_strike") or atm_strike)
            ce_sym = chart_res["ce_symbol"]
            pe_sym = chart_res["pe_symbol"]
            ce_ltp = float(chart_res["ce_ltp"])
            pe_ltp = float(chart_res["pe_ltp"])
            strad_ltp = round(ce_ltp + pe_ltp, 2)
            curr_vwap = float(chart_res.get("curr_day_vwap") or strad_ltp)
            lot_size = int(chart_res.get("lot_size") or (20 if u == "SENSEX" else 65))
            quantity = lots_val * lot_size

            now_ts = int(now_ist.timestamp())
            now_ist_str = now_ist.strftime("%d %b %H:%M:%S")
            now_date = now_ist.strftime("%Y-%m-%d")

            strat_snapshot = {
                "trigger": "MANUAL", "atm_strike": atm_strike, "ce_strike": ce_strike,
                "pe_strike": pe_strike, "strike_offset": off_val, "expiry": exp_code,
                "curr_day_vwap": curr_vwap, "spot": chart_res.get("live_spot"),
                "ce_ltp": ce_ltp, "pe_ltp": pe_ltp, "lots": lots_val, "quantity": quantity
            }

            if open_trade and (act == "EXIT" or (act == "BUY" and open_trade["side"] == "SELL") or (act == "SELL" and open_trade["side"] == "BUY")):
                ot_mode = str(open_trade.get("trade_mode") or ("PAPER" if open_trade.get("is_paper", 1) else "REAL")).upper()
                ex_ce_s = float(open_trade.get("ce_strike") or open_trade["strike"])
                ex_pe_s = float(open_trade.get("pe_strike") or open_trade["strike"])
                close_side = "BUY" if open_trade["side"] == "SELL" else "SELL"
                sig_reason = f"Manual {act} ({ot_mode} Square-Off) initiated by user @ live ₹{strad_ltp:.2f} (VWAP ₹{curr_vwap:.2f})"
                exec_res = self._execute_straddle_legs(
                    u=u, exp_code=open_trade["expiry_code"], atm_strike=float(open_trade["strike"]),
                    ce_strike=ex_ce_s, pe_strike=ex_pe_s,
                    side=close_side, lots=int(open_trade["lots"]), quantity=int(open_trade["quantity"]),
                    trade_mode=ot_mode, trigger_type="MANUAL", algo_id=algo_id,
                    signal_reason=sig_reason, strategy_params=strat_snapshot,
                    is_exit=True, ref_ce_price=ce_ltp, ref_pe_price=pe_ltp, user_id=user_id
                )
                if not exec_res.get("ok"):
                    raise RuntimeError(f"Real broker square-off failed: {exec_res.get('error')}")

                ce_ex = float(exec_res.get("ce_price") or ce_ltp)
                pe_ex = float(exec_res.get("pe_price") or pe_ltp)
                exit_strad = round(ce_ex + pe_ex, 2)
                entry_p = float(open_trade["entry_straddle_price"])
                qty = int(open_trade["quantity"])
                is_short = (open_trade["side"] == "SELL")
                pnl = round(((entry_p - exit_strad) if is_short else (exit_strad - entry_p)) * qty, 2)
                reason = f"Manual {act} ({ot_mode} Square-Off) @ ₹{exit_strad:.2f} | Realized P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}"
                with get_db() as conn:
                    conn.execute("""
                        UPDATE straddle_algo_trades
                        SET exit_ts = ?, exit_time_ist = ?, exit_ce_price = ?, exit_pe_price = ?,
                            exit_straddle_price = ?, exit_vwap = ?, exit_reason = ?,
                            ce_exit_order_id = ?, pe_exit_order_id = ?,
                            realized_pnl = ?, status = 'CLOSED'
                        WHERE id = ?
                    """, (
                        now_ts, now_ist_str, ce_ex, pe_ex, exit_strad, curr_vwap, reason,
                        exec_res.get("ce_order_id"), exec_res.get("pe_order_id"), pnl, open_trade["id"]
                    ))
                    conn.execute("UPDATE straddle_algo_config SET position_status = 'FLAT', updated_at = CURRENT_TIMESTAMP WHERE underlying = ?", (u,))
                    conn.commit()
                self._insert_algo_log(
                    u, now_ts, now_ist.strftime("%d %b %H:%M"), now_date, atm_strike,
                    exit_strad, exit_strad, exit_strad, exit_strad, curr_vwap,
                    "SHORT_OPEN" if is_short else "LONG_OPEN", "FLAT",
                    0, 0, "MANUAL_EXIT", reason
                )
            elif open_trade:
                raise ValueError(f"An open {u} {open_trade['side']} straddle position already exists. Square off before opening another.")
            else:
                if act == "EXIT":
                    raise ValueError(f"No open {u} straddle position to exit.")
                side = act
                strat_lbl = f"Strangle ±{off_val}" if off_val > 0 else "Straddle"
                sig_reason = f"Manual {trade_mode} {strat_lbl} {side} ({lots_val} Lot / {quantity} Qty) @ live ₹{strad_ltp:.2f} (CE ₹{ce_ltp:.2f} + PE ₹{pe_ltp:.2f})"
                exec_res = self._execute_straddle_legs(
                    u=u, exp_code=exp_code, atm_strike=atm_strike,
                    ce_strike=ce_strike, pe_strike=pe_strike,
                    side=side, lots=lots_val, quantity=quantity,
                    trade_mode=trade_mode, trigger_type="MANUAL", algo_id=algo_id,
                    signal_reason=sig_reason, strategy_params=strat_snapshot,
                    is_exit=False, ref_ce_price=ce_ltp, ref_pe_price=pe_ltp, user_id=user_id
                )
                if not exec_res.get("ok"):
                    raise RuntimeError(f"Real broker order failed: {exec_res.get('error')}")

                ce_en = float(exec_res.get("ce_price") or ce_ltp)
                pe_en = float(exec_res.get("pe_price") or pe_ltp)
                entry_strad = round(ce_en + pe_en, 2)
                is_p_flag = 1 if trade_mode == "PAPER" else 0
                reason = f"Manual {trade_mode} {strat_lbl} {side} ({lots_val}L / {quantity} Qty) @ ₹{entry_strad:.2f}"
                with get_db() as conn:
                    conn.execute("""
                        INSERT INTO straddle_algo_trades (
                            underlying, expiry_code, strike, ce_strike, pe_strike, ce_symbol, pe_symbol,
                            side, mode, trade_mode, algo_id, lots, quantity,
                            entry_ts, entry_time_ist, entry_ce_price, entry_pe_price,
                            entry_straddle_price, entry_vwap, entry_reason,
                            ce_entry_order_id, pe_entry_order_id, status, is_paper
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'MANUAL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                    """, (
                        u, exp_code, atm_strike, ce_strike, pe_strike, ce_sym, pe_sym, side, trade_mode, algo_id,
                        lots_val, quantity, now_ts, now_ist_str,
                        ce_en, pe_en, entry_strad, curr_vwap, reason,
                        exec_res.get("ce_order_id"), exec_res.get("pe_order_id"), is_p_flag
                    ))
                    new_pos = "SHORT_OPEN" if side == "SELL" else "LONG_OPEN"
                    conn.execute("UPDATE straddle_algo_config SET position_status = ?, updated_at = CURRENT_TIMESTAMP WHERE underlying = ?", (new_pos, u))
                    conn.commit()
                self._insert_algo_log(
                    u, now_ts, now_ist.strftime("%d %b %H:%M"), now_date, atm_strike,
                    entry_strad, entry_strad, entry_strad, entry_strad, curr_vwap,
                    "FLAT", new_pos, 0, 0, f"MANUAL_{side}", reason
                )
            self._refresh_ws_meta(u, ce_ltp=ce_ltp, pe_ltp=pe_ltp)

        return self.get_algo_state(u)

    def get_sebi_audit_logs(self, underlying: Optional[str] = None, execution_mode: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        """Returns SEBI Algo Order Audit Trail records ordered newest-first."""
        clauses = []
        params: List[Any] = []
        if underlying and underlying.upper() in ("NIFTY", "SENSEX"):
            clauses.append("underlying = ?")
            params.append(underlying.upper())
        if execution_mode and execution_mode.upper() in ("REAL", "PAPER"):
            clauses.append("execution_mode = ?")
            params.append(execution_mode.upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(1000, int(limit))))
        try:
            with get_db() as conn:
                rows = conn.execute(
                    f"SELECT * FROM algo_order_audit_log {where_sql} ORDER BY id DESC LIMIT ?",
                    params
                ).fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []

    def square_off_trade(self, trade_id: int) -> Dict[str, Any]:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM straddle_algo_trades WHERE id = ?", (trade_id,)).fetchone()
            if not row:
                raise ValueError("Trade not found")
            trade = dict(row)
        if trade["status"] != "OPEN":
            raise ValueError("Trade is already closed")
        return self.place_manual_trade(trade["underlying"], "EXIT", trade["lots"], trade["expiry_code"])

    def get_past_performance(self, days: int = 30, underlying: Optional[str] = None) -> Dict[str, Any]:
        """
        Aggregates Past Performance P&L across closed straddle trades (summary KPIs,
        day-by-day realized P&L breakdown, and historical closed trade ledger).
        """
        now_ist = datetime.now(IST)
        u_filter = underlying.upper() if underlying and underlying.upper() in ("NIFTY", "SENSEX") else None
        days_val = int(days) if days is not None else 30

        clauses = ["status = 'CLOSED'"]
        params: List[Any] = []
        if u_filter:
            clauses.append("underlying = ?")
            params.append(u_filter)
        if days_val > 0:
            start_dt = (now_ist - timedelta(days=max(0, days_val - 1))).replace(hour=0, minute=0, second=0, microsecond=0)
            clauses.append("entry_ts >= ?")
            params.append(int(start_dt.timestamp()))

        where_sql = f"WHERE {' AND '.join(clauses)}"
        with get_db() as conn:
            rows = [
                dict(r) for r in conn.execute(
                    f"SELECT * FROM straddle_algo_trades {where_sql} ORDER BY entry_ts DESC, id DESC LIMIT 500",
                    params
                ).fetchall()
            ]

        total_pnl = 0.0
        nifty_pnl = 0.0
        sensex_pnl = 0.0
        paper_pnl = 0.0
        real_pnl = 0.0
        wins = 0
        losses = 0
        best_pnl: Optional[float] = None
        worst_pnl: Optional[float] = None
        day_map: Dict[str, Dict[str, Any]] = {}

        for tr in rows:
            pnl = round(float(tr.get("realized_pnl") or 0.0), 2)
            sym = str(tr.get("underlying") or "NIFTY").upper()
            t_mode = str(tr.get("trade_mode") or ("PAPER" if tr.get("is_paper", 1) else "REAL")).upper()
            entry_dt = datetime.fromtimestamp(int(tr.get("entry_ts") or 0), tz=IST)
            day_key = entry_dt.strftime("%Y-%m-%d")
            day_label = entry_dt.strftime("%a, %d %b %Y")
            tr["trade_date"] = day_key
            tr["trade_date_label"] = entry_dt.strftime("%d %b %Y")

            total_pnl += pnl
            if sym == "SENSEX":
                sensex_pnl += pnl
            else:
                nifty_pnl += pnl
            if t_mode == "REAL":
                real_pnl += pnl
            else:
                paper_pnl += pnl

            if pnl > 0:
                wins += 1
            elif pnl < 0:
                losses += 1
            best_pnl = pnl if best_pnl is None else max(best_pnl, pnl)
            worst_pnl = pnl if worst_pnl is None else min(worst_pnl, pnl)

            bucket = day_map.get(day_key)
            if not bucket:
                bucket = {
                    "date": day_key,
                    "date_label": day_label,
                    "nifty_pnl": 0.0,
                    "sensex_pnl": 0.0,
                    "combined_pnl": 0.0,
                    "trades_count": 0,
                    "wins": 0,
                    "losses": 0,
                }
                day_map[day_key] = bucket

            bucket["combined_pnl"] = round(bucket["combined_pnl"] + pnl, 2)
            if sym == "SENSEX":
                bucket["sensex_pnl"] = round(bucket["sensex_pnl"] + pnl, 2)
            else:
                bucket["nifty_pnl"] = round(bucket["nifty_pnl"] + pnl, 2)
            bucket["trades_count"] += 1
            if pnl > 0:
                bucket["wins"] += 1
            elif pnl < 0:
                bucket["losses"] += 1

        days_breakdown = []
        for dk in sorted(day_map.keys(), reverse=True):
            b = day_map[dk]
            cnt = b["trades_count"]
            b["win_rate"] = round((b["wins"] / cnt) * 100.0, 1) if cnt > 0 else 0.0
            days_breakdown.append(b)

        total_trades = len(rows)
        return {
            "status": "success",
            "days": days_val,
            "underlying": u_filter or "ALL",
            "summary": {
                "total_realized_pnl": round(total_pnl, 2),
                "nifty_pnl": round(nifty_pnl, 2),
                "sensex_pnl": round(sensex_pnl, 2),
                "paper_pnl": round(paper_pnl, 2),
                "real_pnl": round(real_pnl, 2),
                "total_trades": total_trades,
                "winning_trades": wins,
                "losing_trades": losses,
                "win_rate": round((wins / total_trades) * 100.0, 1) if total_trades > 0 else 0.0,
                "avg_trade_pnl": round(total_pnl / total_trades, 2) if total_trades > 0 else 0.0,
                "best_trade_pnl": round(best_pnl, 2) if best_pnl is not None else 0.0,
                "worst_trade_pnl": round(worst_pnl, 2) if worst_pnl is not None else 0.0,
            },
            "days_breakdown": days_breakdown,
            "trades": rows[:250],
        }

    def get_algo_state(self, underlying: str = "NIFTY") -> Dict[str, Any]:
        u = (underlying or "NIFTY").upper()
        if u not in ("NIFTY", "SENSEX"):
            u = "NIFTY"

        now_ist = datetime.now(IST)
        self._run_nightly_reset_if_needed(now_ist)
        is_waiting = self._is_waiting_for_0916(now_ist)

        configs = {}
        for sym in ("NIFTY", "SENSEX"):
            cfg_sym = self._get_config_row(sym)
            cfg_sym["strike_offset"] = self._normalize_strike_offset(sym, cfg_sym.get("strike_offset") or 0)
            c_locked, c_reason = self.is_strike_or_expiry_locked(sym, now_ist)
            cfg_sym["config_locked"] = c_locked
            cfg_sym["lock_reason"] = c_reason
            configs[sym] = cfg_sym

        with get_db() as conn:
            u_logs = [dict(r) for r in conn.execute("SELECT * FROM straddle_algo_logs WHERE underlying = ? ORDER BY candle_ts DESC LIMIT 120", (u,)).fetchall()]

        live_ltp_map: Dict[str, Tuple[float, float, float]] = {}
        live_ltps: Dict[str, Dict[str, Any]] = {}
        if not is_waiting:
            for sym in ("NIFTY", "SENSEX"):
                try:
                    c_data = self.get_straddle_chart_data(
                        sym, tf=1,
                        expiry_code=configs[sym].get("expiry_code") or None,
                        strike_offset=configs[sym].get("strike_offset"),
                        user_id=1
                    )
                    if c_data.get("status") == "success":
                        ce_l = float(c_data.get("ce_ltp") or 0.0)
                        pe_l = float(c_data.get("pe_ltp") or 0.0)
                        st_l = float(c_data.get("straddle_ltp") or 0.0)
                        live_ltp_map[sym] = (ce_l, pe_l, st_l)
                        live_ltps[sym] = {
                            "straddle_ltp": st_l,
                            "ce_ltp": ce_l,
                            "pe_ltp": pe_l,
                            "curr_day_vwap": c_data.get("curr_day_vwap"),
                            "broker_atp": c_data.get("broker_atp"),
                            "atm_strike": c_data.get("atm_strike"),
                            "ce_strike": c_data.get("ce_strike"),
                            "pe_strike": c_data.get("pe_strike"),
                            "strike_offset": c_data.get("strike_offset")
                        }
                except Exception:
                    pass

        pnl_summary, by_sym, all_today_trades = self._compute_today_pnl_and_trades(live_ltp_map=live_ltp_map)

        return {
            "status": "success",
            "waiting_for_0916": is_waiting,
            "server_ist_ts": int(now_ist.timestamp()),
            "selected_underlying": u,
            "configs": configs,
            "live_quotes": live_ltps,
            "pnl_summary": pnl_summary,
            "trades": by_sym.get(u, []),
            "all_today_trades": all_today_trades,
            "logs": u_logs,
            "audit_logs": self.get_sebi_audit_logs(limit=120)
        }


straddle_algo_service = StraddleAlgoService.get_instance()
