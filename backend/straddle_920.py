import logging
from datetime import datetime
from typing import Dict, Any, List, Optional

from backend.database import get_db
from backend.straddle_algo import IST, straddle_algo_service

logger = logging.getLogger("straddle_920")


class Straddle920Service:
    """
    Autonomous 9:20 AM ATM Short Straddle Engine:
    - Enters ATM Short Straddle (CE + PE SELL) at 09:20 IST using 09:20 ATM strike.
    - Stop-Loss: 20% above entry combined straddle price (entry_price * 1.20).
    - Re-entry: If SL is hit, re-enters ONCE if combined straddle comes back <= original 09:20 entry price.
    - Final Exit: Squares off any open trade at 15:20 IST (3:20 PM).
    - Supports PAPER and REAL mode with full SEBI audit logging.
    """
    _instance = None

    @classmethod
    def get_instance(cls) -> "Straddle920Service":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _get_config(self, u: str) -> Dict[str, Any]:
        u = u.upper()
        with get_db() as conn:
            row = conn.execute("SELECT * FROM straddle_920_config WHERE underlying = ?", (u,)).fetchone()
            if not row:
                conn.execute(
                    "INSERT OR IGNORE INTO straddle_920_config (underlying, is_running, trade_mode, lots, position_status) VALUES (?, 1, 'PAPER', 1, 'FLAT')",
                    (u,)
                )
                conn.commit()
                row = conn.execute("SELECT * FROM straddle_920_config WHERE underlying = ?", (u,)).fetchone()
            return dict(row)

    def _get_open_trade(self, u: str) -> Optional[Dict[str, Any]]:
        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM straddle_920_trades WHERE underlying = ? AND status = 'OPEN' ORDER BY id DESC LIMIT 1",
                (u.upper(),)
            ).fetchone()
            return dict(row) if row else None

    def _insert_log(
        self,
        u: str,
        now_ist: datetime,
        strike: float,
        straddle_px: float,
        sl_px: float,
        pos_before: str,
        pos_after: str,
        decision: str,
        reason: str,
        trade_mode: str = "PAPER"
    ):
        try:
            with get_db() as conn:
                conn.execute("""
                    INSERT INTO straddle_920_logs (
                        underlying, event_ts, event_time_ist, event_date, strike,
                        straddle_price, sl_price, position_before, position_after,
                        decision, reason, trade_mode
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    u.upper(), int(now_ist.timestamp()), now_ist.strftime("%d %b %H:%M:%S"),
                    now_ist.strftime("%Y-%m-%d"), float(strike), round(straddle_px, 2),
                    round(sl_px, 2), pos_before, pos_after, decision, reason, trade_mode
                ))
                conn.commit()
        except Exception as e:
            logger.warning(f"Failed to insert straddle_920_log: {e}")

    def _reset_day_if_needed(self, u: str, today_str: str):
        cfg = self._get_config(u)
        if cfg.get("last_date") == today_str:
            return
        with get_db() as conn:
            conn.execute("""
                UPDATE straddle_920_config
                SET position_status = 'FLAT', reentry_count = 0, entry_price = 0,
                    sl_price = 0, atm_strike = 0, expiry_code = '', last_date = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE underlying = ? AND NOT EXISTS (
                    SELECT 1 FROM straddle_920_trades t WHERE t.underlying = ? AND t.status = 'OPEN'
                )
            """, (today_str, u, u))
            conn.commit()

    def start(self, underlying: str, lots: int = 1, trade_mode: Optional[str] = None) -> Dict[str, Any]:
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        lots_val = max(1, int(lots or 1))
        with get_db() as conn:
            if trade_mode and trade_mode.upper() in ("PAPER", "REAL"):
                conn.execute(
                    "UPDATE straddle_920_config SET is_running = 1, lots = ?, trade_mode = ?, updated_at = CURRENT_TIMESTAMP WHERE underlying = ?",
                    (lots_val, trade_mode.upper(), u)
                )
            else:
                conn.execute(
                    "UPDATE straddle_920_config SET is_running = 1, lots = ?, updated_at = CURRENT_TIMESTAMP WHERE underlying = ?",
                    (lots_val, u)
                )
            conn.commit()
        return self.get_state(u)

    def stop(self, underlying: str) -> Dict[str, Any]:
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        with get_db() as conn:
            conn.execute("UPDATE straddle_920_config SET is_running = 0, updated_at = CURRENT_TIMESTAMP WHERE underlying = ?", (u,))
            conn.commit()
        return self.get_state(u)

    def set_trade_mode(self, underlying: str, trade_mode: str) -> Dict[str, Any]:
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        t_mode = "REAL" if str(trade_mode).upper() == "REAL" else "PAPER"
        if self._get_open_trade(u):
            raise ValueError(f"Cannot switch 9:20 {u} Algo to {t_mode} while a trade is OPEN.")
        with get_db() as conn:
            conn.execute("UPDATE straddle_920_config SET trade_mode = ?, updated_at = CURRENT_TIMESTAMP WHERE underlying = ?", (t_mode, u))
            conn.commit()
        return self.get_state(u)

    def evaluate_all(self):
        now_ist = datetime.now(IST)
        if now_ist.weekday() >= 5:
            return
        hhmm = now_ist.hour * 100 + now_ist.minute
        today_str = now_ist.strftime("%Y-%m-%d")
        for u in ("NIFTY", "SENSEX"):
            try:
                self._evaluate_underlying(u, now_ist, hhmm, today_str)
            except Exception as e:
                logger.warning(f"9:20 Algo eval error ({u}): {e}")

    def _evaluate_underlying(self, u: str, now_ist: datetime, hhmm: int, today_str: str):
        self._reset_day_if_needed(u, today_str)
        cfg = self._get_config(u)
        open_tr = self._get_open_trade(u)

        # Final Exit at 15:20 IST (3:20 PM)
        if hhmm >= 1520:
            if open_tr:
                self._close_trade(u, open_tr, now_ist, "3:20 PM Final Exit (15:20 IST)", next_status="DONE_FOR_DAY")
            return

        if not cfg.get("is_running") or hhmm < 920:
            return

        from backend.instrument_master import InstrumentMaster
        master = InstrumentMaster.get_instance()
        step = 100.0 if u == "SENSEX" else 50.0
        pos_status = cfg.get("position_status") or "FLAT"
        t_mode = str(cfg.get("trade_mode") or "PAPER").upper()
        lots = max(1, int(cfg.get("lots") or 1))
        algo_id = f"SEBI_STRADDLE_920_{u}_V1"

        if pos_status == "FLAT" and int(cfg.get("reentry_count") or 0) == 0:
            idx_q = straddle_algo_service._get_live_index_quote(u, user_id=1)
            spot = float(idx_q.get("spot") or idx_q.get("open_915") or 0.0)
            if spot <= 0:
                return
            atm_strike = float(round(spot / step) * step)
            exps = master.get_sorted_expiries(underlying=u)
            if not exps:
                return
            exp_code = exps[0]["code"]
            ce_inst = master.resolve_option(atm_strike, "CE", exp_code, underlying=u)
            pe_inst = master.resolve_option(atm_strike, "PE", exp_code, underlying=u)
            if not ce_inst or not pe_inst:
                return
            q = straddle_algo_service._get_live_batch_option_quotes(1, ce_inst, pe_inst)
            ce_ltp = float((q.get(str(ce_inst.token)) or q.get(ce_inst.trading_symbol) or {}).get("ltp") or 0.0)
            pe_ltp = float((q.get(str(pe_inst.token)) or q.get(pe_inst.trading_symbol) or {}).get("ltp") or 0.0)
            if ce_ltp <= 0 or pe_ltp <= 0:
                return

            lot_size = int(ce_inst.lot_size or (20 if u == "SENSEX" else 65))
            qty = lots * lot_size
            entry_px = round(ce_ltp + pe_ltp, 2)
            sl_px = round(entry_px * 1.20, 2)
            reason = f"9:20 AM ATM Straddle Entry ({t_mode}) @ ₹{entry_px:.2f} | 20% SL @ ₹{sl_px:.2f}"
            exec_res = straddle_algo_service._execute_straddle_legs(
                u=u, exp_code=exp_code, atm_strike=atm_strike, ce_strike=atm_strike, pe_strike=atm_strike,
                side="SELL", lots=lots, quantity=qty, trade_mode=t_mode, trigger_type="ALGO_920",
                algo_id=algo_id, signal_reason=reason,
                strategy_params={"rule": "9:20 ATM Straddle", "sl_pct": 20, "sl_price": sl_px},
                is_exit=False, ref_ce_price=ce_ltp, ref_pe_price=pe_ltp
            )
            if not exec_res.get("ok"):
                return
            ce_en = float(exec_res.get("ce_price") or ce_ltp)
            pe_en = float(exec_res.get("pe_price") or pe_ltp)
            entry_px = round(ce_en + pe_en, 2)
            sl_px = round(entry_px * 1.20, 2)
            now_ts = int(now_ist.timestamp())
            now_str = now_ist.strftime("%d %b %H:%M:%S")
            with get_db() as conn:
                conn.execute("""
                    INSERT INTO straddle_920_trades (
                        underlying, expiry_code, strike, ce_symbol, pe_symbol, side, trade_mode,
                        lots, quantity, entry_ts, entry_time_ist, entry_ce_price, entry_pe_price,
                        entry_straddle_price, sl_price, entry_reason, status, is_reentry
                    ) VALUES (?, ?, ?, ?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 0)
                """, (
                    u, exp_code, atm_strike, ce_inst.trading_symbol, pe_inst.trading_symbol,
                    t_mode, lots, qty, now_ts, now_str, ce_en, pe_en, entry_px, sl_px, reason
                ))
                conn.execute("""
                    UPDATE straddle_920_config
                    SET position_status = 'SHORT_OPEN', entry_price = ?, sl_price = ?,
                        atm_strike = ?, expiry_code = ?, last_date = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE underlying = ?
                """, (entry_px, sl_px, atm_strike, exp_code, today_str, u))
                conn.commit()
            self._insert_log(u, now_ist, atm_strike, entry_px, sl_px, "FLAT", "SHORT_OPEN", "920_ENTRY", reason, t_mode)
            return

        if pos_status == "SHORT_OPEN" and open_tr:
            ce_inst = master.resolve_option(float(open_tr["strike"]), "CE", open_tr["expiry_code"], underlying=u)
            pe_inst = master.resolve_option(float(open_tr["strike"]), "PE", open_tr["expiry_code"], underlying=u)
            if not ce_inst or not pe_inst:
                return
            q = straddle_algo_service._get_live_batch_option_quotes(1, ce_inst, pe_inst)
            ce_ltp = float((q.get(str(ce_inst.token)) or q.get(ce_inst.trading_symbol) or {}).get("ltp") or 0.0)
            pe_ltp = float((q.get(str(pe_inst.token)) or q.get(pe_inst.trading_symbol) or {}).get("ltp") or 0.0)
            if ce_ltp <= 0 or pe_ltp <= 0:
                return
            cur_strad = round(ce_ltp + pe_ltp, 2)
            sl_px = float(open_tr.get("sl_price") or cfg.get("sl_price") or 0.0)
            if sl_px > 0 and cur_strad >= sl_px:
                next_st = "SL_HIT_WAIT_REENTRY" if int(cfg.get("reentry_count") or 0) < 1 else "DONE_FOR_DAY"
                self._close_trade(u, open_tr, now_ist, f"20% SL Hit @ ₹{cur_strad:.2f} (SL ₹{sl_px:.2f})", next_status=next_st, ce_ltp=ce_ltp, pe_ltp=pe_ltp)
            return

        if pos_status == "SL_HIT_WAIT_REENTRY" and int(cfg.get("reentry_count") or 0) < 1:
            atm_strike = float(cfg.get("atm_strike") or 0.0)
            exp_code = cfg.get("expiry_code") or ""
            orig_entry = float(cfg.get("entry_price") or 0.0)
            if atm_strike <= 0 or not exp_code or orig_entry <= 0:
                return
            ce_inst = master.resolve_option(atm_strike, "CE", exp_code, underlying=u)
            pe_inst = master.resolve_option(atm_strike, "PE", exp_code, underlying=u)
            if not ce_inst or not pe_inst:
                return
            q = straddle_algo_service._get_live_batch_option_quotes(1, ce_inst, pe_inst)
            ce_ltp = float((q.get(str(ce_inst.token)) or q.get(ce_inst.trading_symbol) or {}).get("ltp") or 0.0)
            pe_ltp = float((q.get(str(pe_inst.token)) or q.get(pe_inst.trading_symbol) or {}).get("ltp") or 0.0)
            if ce_ltp <= 0 or pe_ltp <= 0:
                return
            cur_strad = round(ce_ltp + pe_ltp, 2)
            if cur_strad <= orig_entry:
                lot_size = int(ce_inst.lot_size or (20 if u == "SENSEX" else 65))
                qty = lots * lot_size
                sl_px = round(cur_strad * 1.20, 2)
                reason = f"9:20 Straddle 1x Re-Entry ({t_mode}) @ ₹{cur_strad:.2f} (returned to 09:20 price ₹{orig_entry:.2f}) | SL ₹{sl_px:.2f}"
                exec_res = straddle_algo_service._execute_straddle_legs(
                    u=u, exp_code=exp_code, atm_strike=atm_strike, ce_strike=atm_strike, pe_strike=atm_strike,
                    side="SELL", lots=lots, quantity=qty, trade_mode=t_mode, trigger_type="ALGO_920_REENTRY",
                    algo_id=algo_id, signal_reason=reason,
                    strategy_params={"rule": "9:20 1x Re-Entry", "orig_entry": orig_entry, "sl_price": sl_px},
                    is_exit=False, ref_ce_price=ce_ltp, ref_pe_price=pe_ltp
                )
                if not exec_res.get("ok"):
                    return
                ce_en = float(exec_res.get("ce_price") or ce_ltp)
                pe_en = float(exec_res.get("pe_price") or pe_ltp)
                re_px = round(ce_en + pe_en, 2)
                sl_px = round(re_px * 1.20, 2)
                now_ts = int(now_ist.timestamp())
                now_str = now_ist.strftime("%d %b %H:%M:%S")
                with get_db() as conn:
                    conn.execute("""
                        INSERT INTO straddle_920_trades (
                            underlying, expiry_code, strike, ce_symbol, pe_symbol, side, trade_mode,
                            lots, quantity, entry_ts, entry_time_ist, entry_ce_price, entry_pe_price,
                            entry_straddle_price, sl_price, entry_reason, status, is_reentry
                        ) VALUES (?, ?, ?, ?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 1)
                    """, (
                        u, exp_code, atm_strike, ce_inst.trading_symbol, pe_inst.trading_symbol,
                        t_mode, lots, qty, now_ts, now_str, ce_en, pe_en, re_px, sl_px, reason
                    ))
                    conn.execute("""
                        UPDATE straddle_920_config
                        SET position_status = 'SHORT_OPEN', reentry_count = 1, sl_price = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE underlying = ?
                    """, (sl_px, u))
                    conn.commit()
                self._insert_log(u, now_ist, atm_strike, re_px, sl_px, "SL_HIT_WAIT_REENTRY", "SHORT_OPEN", "920_REENTRY", reason, t_mode)

    def _close_trade(self, u: str, open_tr: Dict[str, Any], now_ist: datetime, reason_prefix: str, next_status: str = "DONE_FOR_DAY", ce_ltp: float = 0.0, pe_ltp: float = 0.0):
        from backend.instrument_master import InstrumentMaster
        if ce_ltp <= 0 or pe_ltp <= 0:
            master = InstrumentMaster.get_instance()
            ce_inst = master.resolve_option(float(open_tr["strike"]), "CE", open_tr["expiry_code"], underlying=u)
            pe_inst = master.resolve_option(float(open_tr["strike"]), "PE", open_tr["expiry_code"], underlying=u)
            if ce_inst and pe_inst:
                q = straddle_algo_service._get_live_batch_option_quotes(1, ce_inst, pe_inst)
                ce_ltp = float((q.get(str(ce_inst.token)) or q.get(ce_inst.trading_symbol) or {}).get("ltp") or open_tr["entry_ce_price"])
                pe_ltp = float((q.get(str(pe_inst.token)) or q.get(pe_inst.trading_symbol) or {}).get("ltp") or open_tr["entry_pe_price"])
        t_mode = str(open_tr.get("trade_mode") or "PAPER").upper()
        exec_res = straddle_algo_service._execute_straddle_legs(
            u=u, exp_code=open_tr["expiry_code"], atm_strike=float(open_tr["strike"]),
            ce_strike=float(open_tr["strike"]), pe_strike=float(open_tr["strike"]),
            side="BUY", lots=int(open_tr["lots"]), quantity=int(open_tr["quantity"]),
            trade_mode=t_mode, trigger_type="ALGO_920_EXIT", algo_id=f"SEBI_STRADDLE_920_{u}_V1",
            signal_reason=reason_prefix, strategy_params={"trade_id": open_tr["id"]},
            is_exit=True, ref_ce_price=ce_ltp, ref_pe_price=pe_ltp
        )
        if not exec_res.get("ok"):
            return
        ce_ex = float(exec_res.get("ce_price") or ce_ltp)
        pe_ex = float(exec_res.get("pe_price") or pe_ltp)
        exit_px = round(ce_ex + pe_ex, 2)
        pnl = round((float(open_tr["entry_straddle_price"]) - exit_px) * int(open_tr["quantity"]), 2)
        now_ts = int(now_ist.timestamp())
        now_str = now_ist.strftime("%d %b %H:%M:%S")
        with get_db() as conn:
            conn.execute("""
                UPDATE straddle_920_trades
                SET exit_ts = ?, exit_time_ist = ?, exit_ce_price = ?, exit_pe_price = ?,
                    exit_straddle_price = ?, exit_reason = ?, realized_pnl = ?, status = 'CLOSED'
                WHERE id = ?
            """, (now_ts, now_str, ce_ex, pe_ex, exit_px, f"{reason_prefix} | P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}", pnl, open_tr["id"]))
            conn.execute("UPDATE straddle_920_config SET position_status = ?, updated_at = CURRENT_TIMESTAMP WHERE underlying = ?", (next_status, u))
            conn.commit()
        dec = "920_SL_HIT" if "SL Hit" in reason_prefix else "920_EOD_EXIT"
        self._insert_log(u, now_ist, float(open_tr["strike"]), exit_px, float(open_tr.get("sl_price") or 0), "SHORT_OPEN", next_status, dec, f"{reason_prefix} | P&L: {'+' if pnl >= 0 else ''}₹{pnl:.2f}", t_mode)

    def get_state(self, underlying: str = "NIFTY") -> Dict[str, Any]:
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        now_ist = datetime.now(IST)
        today_str = now_ist.strftime("%Y-%m-%d")
        _, day_start_ts, _ = straddle_algo_service._today_bounds_ist(now_ist)
        for sym in ("NIFTY", "SENSEX"):
            self._reset_day_if_needed(sym, today_str)
        configs = {sym: self._get_config(sym) for sym in ("NIFTY", "SENSEX")}

        with get_db() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM straddle_920_trades WHERE entry_ts >= ? OR status = 'OPEN' ORDER BY id DESC LIMIT 50",
                (day_start_ts,)
            ).fetchall()]
            logs = [dict(r) for r in conn.execute(
                "SELECT * FROM straddle_920_logs WHERE underlying = ? ORDER BY id DESC LIMIT 100",
                (u,)
            ).fetchall()]

        summary = {
            "NIFTY": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0},
            "SENSEX": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0},
            "COMBINED": {"realized": 0.0, "unrealized": 0.0, "total": 0.0, "trades_count": 0}
        }
        for t in rows:
            sym = t["underlying"].upper()
            if sym not in summary:
                continue
            summary[sym]["trades_count"] += 1
            summary["COMBINED"]["trades_count"] += 1
            if t["status"] == "OPEN":
                snap = straddle_algo_service._live_ws_snapshot.get(sym, {})
                cur_px = float(snap.get("straddle_ltp") or t["entry_straddle_price"] or 0.0)
                unr = round((float(t["entry_straddle_price"]) - cur_px) * int(t["quantity"]), 2)
                t["unrealized_pnl"] = unr
                summary[sym]["unrealized"] = round(summary[sym]["unrealized"] + unr, 2)
                summary["COMBINED"]["unrealized"] = round(summary["COMBINED"]["unrealized"] + unr, 2)
            else:
                rp = float(t.get("realized_pnl") or 0.0)
                summary[sym]["realized"] = round(summary[sym]["realized"] + rp, 2)
                summary["COMBINED"]["realized"] = round(summary["COMBINED"]["realized"] + rp, 2)

        for k in ("NIFTY", "SENSEX", "COMBINED"):
            summary[k]["total"] = round(summary[k]["realized"] + summary[k]["unrealized"], 2)

        return {
            "status": "success",
            "configs": configs,
            "pnl_summary": summary,
            "trades": [r for r in rows if r["underlying"].upper() == u],
            "all_trades": rows,
            "logs": logs
        }


straddle_920_service = Straddle920Service.get_instance()
