import logging
import time
from datetime import datetime
from typing import Dict, Any, Optional

from backend.database import get_db
from backend.straddle_algo import IST, straddle_algo_service

logger = logging.getLogger("scalp_engine")


class ScalpService:
    """
    Individual CE / PE Leg Scalping Engine connected to PAPER / REAL mode & SEBI Audit:
    - BUY: Opens a LONG position or pyramids (+1 Lot) onto existing LONG position.
    - SELL: Exits 1 Lot at a time ("exit one by one") while LONG.
    - EXIT ALL: Closes the entire remaining open scalp position on that leg.
    - SL: Optional Stop-Loss price checked on live ticks.
    """
    _instance = None

    @classmethod
    def get_instance(cls) -> "ScalpService":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _get_open_pos(self, u: str, opt_type: str) -> Optional[Dict[str, Any]]:
        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM scalp_positions WHERE underlying = ? AND option_type = ? AND status = 'OPEN' ORDER BY id DESC LIMIT 1",
                (u.upper(), opt_type.upper())
            ).fetchone()
            return dict(row) if row else None

    def _execute_single_leg(self, u: str, inst, side: str, lots: int, qty: int, trade_mode: str, ref_px: float, reason: str, is_exit: bool, user_id: int = 1) -> Dict[str, Any]:
        from backend.kotak_service import KotakNeoManager
        t_mode = "REAL" if str(trade_mode).upper() == "REAL" else "PAPER"
        trans = "S" if side.upper() == "SELL" else "B"
        algo_id = f"SEBI_SCALP_{u}_V1"

        if t_mode == "PAPER":
            straddle_algo_service._record_sebi_audit(
                algo_id=algo_id, execution_mode="PAPER", trigger_type="SCALP",
                underlying=u, trading_symbol=inst.trading_symbol, exchange_segment=inst.exchange_segment,
                token=inst.token, transaction_type=trans, quantity=qty, lots=lots,
                order_status="PAPER_SIMULATED", fill_price=ref_px, signal_reason=reason,
                strategy_params={"option_type": inst.option_type, "strike": inst.strike},
                client_order_tag=f"PPR_SCALP_{trans}", broker_order_id="PAPER", user_id=user_id
            )
            return {"ok": True, "fill_price": round(ref_px, 2)}

        mgr = KotakNeoManager.get_instance(user_id)
        if not mgr.is_connected or not mgr.trade_token or mgr.is_session_expired():
            return {"ok": False, "error": "Kotak 2FA session not connected or expired for REAL scalp order."}
        if not straddle_algo_service._check_sebi_ops_throttle(leg_count=1):
            return {"ok": False, "error": "SEBI OPS throttle triggered."}

        res = mgr.place_order_leg({
            "trading_symbol": inst.trading_symbol,
            "exchange_segment": inst.exchange_segment,
            "token": inst.token,
            "action": "SELL" if trans == "S" else "BUY",
            "quantity": qty,
            "order_type": "MKT",
            "product": "MIS",
            "tag": f"SCP_{u[:3]}"
        }, is_exit=is_exit)
        ord_id = res.get("order_id")
        ok = (res.get("status") == "success" and bool(ord_id))
        fill_px = ref_px
        if ok:
            try:
                f = mgr.get_order_fill_price(ord_id)
                if f and f.get("fill_price") and float(f["fill_price"]) > 0:
                    fill_px = float(f["fill_price"])
            except Exception:
                pass
        straddle_algo_service._record_sebi_audit(
            algo_id=algo_id, execution_mode="REAL", trigger_type="SCALP",
            underlying=u, trading_symbol=inst.trading_symbol, exchange_segment=inst.exchange_segment,
            token=inst.token, transaction_type=trans, quantity=qty, lots=lots,
            order_status="EXECUTED" if ok else "FAILED", fill_price=fill_px if ok else 0.0,
            signal_reason=reason, strategy_params={"option_type": inst.option_type, "strike": inst.strike},
            client_order_tag=f"SCP_{u[:3]}", broker_order_id=ord_id, broker_response=res, user_id=user_id
        )
        if not ok:
            return {"ok": False, "error": res.get("message") or "Broker order failed"}
        return {"ok": True, "fill_price": round(fill_px, 2)}

    def buy_leg(self, underlying: str, option_type: str, lots: int = 1, sl_price: float = 0.0, expiry_code: Optional[str] = None, strike_offset: Optional[int] = None, user_id: int = 1) -> Dict[str, Any]:
        from backend.instrument_master import InstrumentMaster
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        opt = "PE" if str(option_type).upper() == "PE" else "CE"
        lots_add = max(1, int(lots or 1))
        cfg = straddle_algo_service._get_config_row(u)
        t_mode = str(cfg.get("trade_mode") or "PAPER").upper()

        chart_res = straddle_algo_service.get_straddle_chart_data(u, tf=1, expiry_code=expiry_code, strike_offset=strike_offset, user_id=user_id)
        if chart_res.get("status") != "success":
            raise ValueError(chart_res.get("message") or "Market data not ready yet.")

        strike = float(chart_res["ce_strike"] if opt == "CE" else chart_res["pe_strike"])
        exp_code = chart_res["expiry_code"]
        inst = InstrumentMaster.get_instance().resolve_option(strike, opt, exp_code, underlying=u)
        if not inst:
            raise ValueError(f"Could not resolve {u} {int(strike)} {opt}")
        ltp = float(chart_res["ce_ltp"] if opt == "CE" else chart_res["pe_ltp"])
        if ltp <= 0:
            raise ValueError("Live LTP unavailable.")
        qty_add = lots_add * int(inst.lot_size or (20 if u == "SENSEX" else 65))

        exec_res = self._execute_single_leg(
            u, inst, "BUY", lots_add, qty_add, t_mode, ltp,
            f"Scalp BUY +{lots_add}L {inst.trading_symbol} @ ₹{ltp:.2f}", is_exit=False, user_id=user_id
        )
        if not exec_res.get("ok"):
            raise RuntimeError(exec_res.get("error"))
        fill_px = float(exec_res["fill_price"])
        now_ts = int(time.time())
        with get_db() as conn:
            conn.execute("""
                INSERT INTO scalp_positions (
                    underlying, option_type, expiry_code, strike, trading_symbol, exchange_segment, token,
                    trade_mode, lots, quantity, avg_entry_price, sl_price, realized_pnl, status, entry_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'OPEN', ?)
            """, (
                u, opt, exp_code, strike, inst.trading_symbol, inst.exchange_segment, str(inst.token),
                t_mode, lots_add, qty_add, fill_px, float(sl_price or 0.0), now_ts
            ))
            conn.commit()
        return self.get_state(u)

    def sell_leg(self, underlying: str, option_type: str, lots: int = 1, exit_all: bool = False, user_id: int = 1) -> Dict[str, Any]:
        from backend.instrument_master import InstrumentMaster
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        opt = "PE" if str(option_type).upper() == "PE" else "CE"
        with get_db() as conn:
            open_rows = [dict(r) for r in conn.execute(
                "SELECT * FROM scalp_positions WHERE underlying = ? AND option_type = ? AND status = 'OPEN' ORDER BY id ASC",
                (u, opt)
            ).fetchall()]
        if not open_rows:
            raise ValueError(f"No open {u} {opt} scalp position to exit.")

        total_open_lots = sum(int(r["lots"]) for r in open_rows)
        total_open_qty = sum(int(r["quantity"]) for r in open_rows)
        first_pos = open_rows[0]
        lot_size = max(1, int(first_pos["quantity"]) // max(1, int(first_pos["lots"])))
        sell_lots = total_open_lots if exit_all else min(total_open_lots, max(1, int(lots or 1)))
        sell_qty = total_open_qty if sell_lots >= total_open_lots else (sell_lots * lot_size)

        inst = InstrumentMaster.get_instance().resolve_option(float(first_pos["strike"]), opt, first_pos["expiry_code"], underlying=u)
        if not inst:
            raise ValueError(f"Could not resolve {first_pos['trading_symbol']}")

        snap = straddle_algo_service._live_ws_snapshot.get(u, {})
        ltp = float(snap.get("ce_ltp" if opt == "CE" else "pe_ltp") or first_pos["avg_entry_price"])
        exec_res = self._execute_single_leg(
            u, inst, "SELL", sell_lots, sell_qty, first_pos["trade_mode"], ltp,
            f"Scalp SELL {'ALL' if exit_all else f'-{sell_lots}L'} {inst.trading_symbol} @ ₹{ltp:.2f}", is_exit=True, user_id=user_id
        )
        if not exec_res.get("ok"):
            raise RuntimeError(exec_res.get("error"))
        fill_px = float(exec_res["fill_price"])
        now_ts = int(time.time())
        rem_to_sell = sell_lots

        with get_db() as conn:
            for row in open_rows:
                if rem_to_sell <= 0:
                    break
                r_lots = int(row["lots"])
                r_qty = int(row["quantity"])
                r_lot_size = max(1, r_qty // max(1, r_lots))
                close_lots = min(r_lots, rem_to_sell)
                close_qty = r_qty if close_lots >= r_lots else (close_lots * r_lot_size)
                pnl_delta = round((fill_px - float(row["avg_entry_price"])) * close_qty, 2)
                new_realized = round(float(row.get("realized_pnl") or 0.0) + pnl_delta, 2)
                rem_to_sell -= close_lots

                if close_lots >= r_lots:
                    # Preserve original lots and quantity on closed row
                    conn.execute(
                        "UPDATE scalp_positions SET realized_pnl = ?, status = 'CLOSED', exit_ts = ?, exit_price = ? WHERE id = ?",
                        (new_realized, now_ts, fill_px, row["id"])
                    )
                else:
                    conn.execute(
                        "UPDATE scalp_positions SET lots = ?, quantity = ?, realized_pnl = ? WHERE id = ?",
                        (r_lots - close_lots, r_qty - close_qty, new_realized, row["id"])
                    )
            conn.commit()
        return self.get_state(u)

    def set_sl(self, underlying: str, option_type: str, sl_price: float) -> Dict[str, Any]:
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        opt = "PE" if str(option_type).upper() == "PE" else "CE"
        with get_db() as conn:
            cur = conn.execute(
                "UPDATE scalp_positions SET sl_price = ? WHERE underlying = ? AND option_type = ? AND status = 'OPEN'",
                (max(0.0, float(sl_price or 0.0)), u, opt)
            )
            if cur.rowcount == 0:
                raise ValueError(f"No open {u} {opt} scalp position.")
            conn.commit()
        return self.get_state(u)

    def check_sl_triggers(self):
        with get_db() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM scalp_positions WHERE status = 'OPEN' AND sl_price > 0").fetchall()]
        for pos in rows:
            u = pos["underlying"].upper()
            opt = pos["option_type"].upper()
            snap = straddle_algo_service._live_ws_snapshot.get(u, {})
            ltp = float(snap.get("ce_ltp" if opt == "CE" else "pe_ltp") or 0.0)
            if ltp > 0 and ltp <= float(pos["sl_price"]):
                try:
                    self.sell_leg(u, opt, exit_all=True)
                except Exception as e:
                    logger.warning(f"Scalp SL trigger failed for {u} {opt}: {e}")

    def get_state(self, underlying: str = "NIFTY") -> Dict[str, Any]:
        u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX") else "NIFTY"
        _, day_start_ts, _ = straddle_algo_service._today_bounds_ist()
        with get_db() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM scalp_positions WHERE underlying = ? AND (entry_ts >= ? OR status = 'OPEN') ORDER BY id DESC LIMIT 50",
                (u, day_start_ts)
            ).fetchall()]
        snap = straddle_algo_service._live_ws_snapshot.get(u, {})

        def _agg_open(opt_type: str):
            open_list = [r for r in rows if r["option_type"] == opt_type and r["status"] == "OPEN"]
            if not open_list:
                return None
            tot_lots = sum(int(r["lots"]) for r in open_list)
            tot_qty = sum(int(r["quantity"]) for r in open_list)
            w_avg = round(sum(float(r["avg_entry_price"]) * int(r["quantity"]) for r in open_list) / max(1, tot_qty), 2)
            sl_vals = [float(r.get("sl_price") or 0.0) for r in open_list if float(r.get("sl_price") or 0.0) > 0]
            agg = dict(open_list[0])
            agg["lots"] = tot_lots
            agg["quantity"] = tot_qty
            agg["avg_entry_price"] = w_avg
            agg["sl_price"] = sl_vals[0] if sl_vals else 0.0
            return agg

        ce_open = _agg_open("CE")
        pe_open = _agg_open("PE")
        realized = sum(float(r.get("realized_pnl") or 0.0) for r in rows)
        unrealized = 0.0
        for pos, key in ((ce_open, "ce_ltp"), (pe_open, "pe_ltp")):
            if pos:
                ltp = float(snap.get(key) or pos["avg_entry_price"])
                unr = round((ltp - float(pos["avg_entry_price"])) * int(pos["quantity"]), 2)
                pos["unrealized_pnl"] = unr
                unrealized += unr
        return {
            "status": "success",
            "underlying": u,
            "ce_open": ce_open,
            "pe_open": pe_open,
            "today_trades": rows,
            "pnl_summary": {
                "realized": round(realized, 2),
                "unrealized": round(unrealized, 2),
                "total": round(realized + unrealized, 2)
            }
        }

    def get_history(self, days: int = 30, underlying: Optional[str] = None) -> Dict[str, Any]:
        """Returns historical closed scalp trades and performance analytics."""
        from datetime import timedelta
        now_ist = datetime.now(IST)
        u_filter = underlying.upper() if underlying and underlying.upper() in ("NIFTY", "SENSEX") else None
        days_val = int(days) if days is not None else 30

        clauses = ["status = 'CLOSED'"]
        params = []
        if u_filter:
            clauses.append("underlying = ?")
            params.append(u_filter)
        if days_val > 0:
            cutoff_ts = int((now_ist - timedelta(days=max(0, days_val - 1))).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            clauses.append("entry_ts >= ?")
            params.append(cutoff_ts)

        where_sql = f"WHERE {' AND '.join(clauses)}"
        with get_db() as conn:
            rows = [dict(r) for r in conn.execute(
                f"SELECT * FROM scalp_positions {where_sql} ORDER BY entry_ts DESC, id DESC LIMIT 300",
                params
            ).fetchall()]

        total_pnl = ce_pnl = pe_pnl = 0.0
        wins = losses = 0
        best_pnl = worst_pnl = None
        for r in rows:
            p = round(float(r.get("realized_pnl") or 0.0), 2)
            total_pnl += p
            if r.get("option_type") == "PE":
                pe_pnl += p
            else:
                ce_pnl += p
            if p > 0:
                wins += 1
            elif p < 0:
                losses += 1
            best_pnl = p if best_pnl is None else max(best_pnl, p)
            worst_pnl = p if worst_pnl is None else min(worst_pnl, p)
            r["entry_time_ist"] = datetime.fromtimestamp(int(r.get("entry_ts") or 0), tz=IST).strftime("%d %b %H:%M")
            r["exit_time_ist"] = datetime.fromtimestamp(int(r.get("exit_ts") or 0), tz=IST).strftime("%d %b %H:%M") if r.get("exit_ts") else "--"

        cnt = len(rows)
        return {
            "status": "success",
            "summary": {
                "total_pnl": round(total_pnl, 2),
                "ce_pnl": round(ce_pnl, 2),
                "pe_pnl": round(pe_pnl, 2),
                "total_trades": cnt,
                "wins": wins,
                "losses": losses,
                "win_rate": round((wins / cnt) * 100.0, 1) if cnt > 0 else 0.0,
                "avg_pnl": round(total_pnl / cnt, 2) if cnt > 0 else 0.0,
                "best_pnl": round(best_pnl, 2) if best_pnl is not None else 0.0,
                "worst_pnl": round(worst_pnl, 2) if worst_pnl is not None else 0.0,
            },
            "trades": rows
        }


scalp_service = ScalpService.get_instance()
