import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from typing import Dict, Any, List, Optional
from fastapi import FastAPI, Depends, HTTPException, WebSocket, WebSocketDisconnect, status, Query, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path
from datetime import datetime

from backend.database import init_db, get_db
from backend.auth import (
    hash_password, verify_password, generate_totp_secret, 
    get_totp_uri, generate_qr_code_base64, verify_totp, 
    create_new_user_session, get_current_user, verify_ws_token
)
from backend.kotak_service import KotakNeoManager
from backend.market_engine import MarketEngine
from backend.config import (
    BASE_DIR, DEFAULT_ADMIN_USERNAME, DEFAULT_ADMIN_PASSWORD, ADMIN_SEED,
    REGISTRATION_ENABLED, MAX_USERS
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("main")

market_engine = MarketEngine.get_instance()
background_tasks = set()

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize DB schema
    init_db()
    # Seed default user if enabled and no user exists
    if ADMIN_SEED:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM users WHERE username = ?", (DEFAULT_ADMIN_USERNAME,))
            if not cursor.fetchone():
                secret = generate_totp_secret()
                h_pwd = hash_password(DEFAULT_ADMIN_PASSWORD)
                cursor.execute(
                    "INSERT INTO users (username, hashed_password, totp_secret, totp_enabled) VALUES (?, ?, ?, 1)",
                    (DEFAULT_ADMIN_USERNAME, h_pwd, secret)
                )
                new_uid = cursor.lastrowid
                cursor.execute(
                    "INSERT OR IGNORE INTO kotak_config (user_id, consumer_key, mobile_number, ucc, mpin, is_connected) VALUES (?, '', '', '', '', 0)",
                    (new_uid,)
                )
                conn.commit()
                logger.info(f"Default admin created: '{DEFAULT_ADMIN_USERNAME}'")

    # Start live feed broadcaster loop
    task = asyncio.create_task(market_engine.start_feed_loop())
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)

    # Start Straddle Algo 1-min forward candle recorder
    try:
        from backend.straddle_algo import straddle_algo_service
        straddle_task = asyncio.create_task(straddle_algo_service.start_recorder_loop())
        background_tasks.add(straddle_task)
        straddle_task.add_done_callback(background_tasks.discard)
    except Exception as e:
        logger.warning(f"Could not start Straddle Algo recorder: {e}")

    # Ensure token master is loaded and updated for today at server start
    try:
        from backend.instrument_master import InstrumentMaster
        scrip_task = asyncio.create_task(asyncio.to_thread(InstrumentMaster.get_instance().ensure_today_master))
        background_tasks.add(scrip_task)
        scrip_task.add_done_callback(background_tasks.discard)
    except Exception as e:
        logger.warning(f"Could not initialize token master background update: {e}")

    yield
    market_engine.is_running = False
    try:
        from backend.straddle_algo import straddle_algo_service
        straddle_algo_service.is_running = False
    except Exception:
        pass

app = FastAPI(title="Kotak Neo Nifty Options Engine", lifespan=lifespan)

# Allow CORS for mobile browsers and local dev
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Models ---
class LoginRequest(BaseModel):
    username: str
    password: str
    totp_code: str

class RegisterRequest(BaseModel):
    username: str
    password: str

class KotakLoginRequest(BaseModel):
    consumer_key: Optional[str] = None
    mobile_number: Optional[str] = None
    ucc: Optional[str] = None
    mpin: Optional[str] = None
    totp: Optional[str] = None
    totp_secret: Optional[str] = None

class StrategyLegInput(BaseModel):
    trading_symbol: Optional[str] = None
    token: Optional[str] = None
    strike: float
    option_type: str  # CE or PE
    action: str       # BUY or SELL
    quantity: int
    expiry: Optional[str] = None
    entry_price: Optional[float] = 0.0
    order_type: Optional[str] = "MKT"
    exchange_segment: Optional[str] = None

class StrategyCreateRequest(BaseModel):
    name: str
    strategy_type: str
    index_sl_price: float
    index_sl_condition: str  # LESS_THAN_OR_EQUAL or GREATER_THAN_OR_EQUAL
    index_target_price: Optional[float] = None
    expiry_code: Optional[str] = None
    order_type: Optional[str] = "MKT"
    max_profit: Optional[float] = None
    max_loss: Optional[float] = None
    breakeven_low: Optional[float] = None
    breakeven_high: Optional[float] = None
    risk_reward: Optional[str] = None
    hedge_distance: Optional[float] = None
    index_sl_mode: Optional[str] = "LIVE"     # 'LIVE' or 'CANDLE'
    candle_interval: Optional[int] = 0         # 0, 5, 15, 30, 60 minutes
    sl_target_type: Optional[str] = "INDEX"    # 'INDEX' or 'STRATEGY_LTP'
    strategy_sl_value: Optional[float] = None  # Trigger value for Strategy LTP SL
    underlying: Optional[str] = "NIFTY"
    is_paper: Optional[bool] = False
    legs: List[StrategyLegInput]

class StrategyUpdateSLRequest(BaseModel):
    index_sl_price: Optional[float] = None
    index_sl_condition: Optional[str] = None   # 'LESS_THAN_OR_EQUAL' or 'GREATER_THAN_OR_EQUAL'
    index_sl_mode: Optional[str] = "LIVE"      # 'LIVE' or 'CANDLE'
    candle_interval: Optional[int] = 0         # 0, 5, 15, 30, 60 minutes
    sl_target_type: Optional[str] = None       # 'INDEX' or 'STRATEGY_LTP'
    strategy_sl_value: Optional[float] = None  # Trigger value for Strategy LTP SL

class StrategyPreviewRequest(BaseModel):
    strategy_type: str
    expiry_code: Optional[str] = None
    spread_width: Optional[float] = 100.0
    wing_width: Optional[float] = 300.0
    lots: Optional[int] = 1
    spot_price: Optional[float] = None
    main_strike: Optional[float] = None
    hedge_distance: Optional[float] = None
    custom_legs: Optional[List[Dict[str, Any]]] = None
    underlying: Optional[str] = "NIFTY"

class SingleOrderRequest(BaseModel):
    trading_symbol: str
    token: Optional[str] = ""
    action: str  # BUY or SELL
    quantity: int = 1
    strike: Optional[float] = None
    option_type: Optional[str] = None
    product: Optional[str] = "NRML"
    order_type: Optional[str] = "MKT"
    price: Optional[float] = 0.0
    exchange_segment: Optional[str] = "nse_fo"

class NakedOrderRequest(BaseModel):
    underlying: str = "NIFTY"                # "NIFTY" or "SENSEX"
    expiry_code: Optional[str] = None       # e.g. "07NOV26"
    expiry: Optional[str] = None            # alias for expiry_code
    strike: float                           # e.g. 24600.0
    option_type: str                        # "CE" or "PE"
    action: str                             # "BUY" or "SELL"
    lots: Optional[int] = 1                 # Number of lots
    quantity: Optional[int] = None          # Optional explicit total quantity
    order_type: Optional[str] = "MKT"       # "MKT" or "L"
    limit_price: Optional[float] = 0.0      # Limit price if entry is "L"
    price: Optional[float] = 0.0            # alias for limit_price
    product: Optional[str] = "MIS"          # "MIS" (Intraday) or "NRML"
    enable_sl: Optional[bool] = True
    sl_order_type: Optional[str] = "SL"     # "SL" or "SL-M"
    sl_trigger_price: float = 0.0           # Stop loss trigger price
    sl_limit_price: Optional[float] = 0.0   # Stop loss limit price
    is_paper: Optional[bool] = False
    tag: Optional[str] = None

# --- Authentication Endpoints ---

@app.get("/api/auth/registration-status")
def get_registration_status():
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM users")
        user_count = cursor.fetchone()[0]
    return {
        "registration_enabled": REGISTRATION_ENABLED and (user_count < MAX_USERS),
        "user_count": user_count,
        "max_users": MAX_USERS
    }

@app.post("/api/auth/register")
def register_user(req: RegisterRequest):
    if not REGISTRATION_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, 
            detail="Public registration is disabled by the administrator. Contact host."
        )

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM users")
        user_count = cursor.fetchone()[0]
        if user_count >= MAX_USERS:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Registration limit reached ({MAX_USERS} users max)."
            )

    uname = req.username.strip()
    if len(uname) < 3:
        raise HTTPException(status_code=400, detail="Username must be at least 3 characters long")
    if len(req.password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters long")

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE username = ?", (uname,))
        if cursor.fetchone():
            raise HTTPException(status_code=400, detail="Username already exists. Please choose another username.")
        
        secret = generate_totp_secret()
        h_pwd = hash_password(req.password)
        cursor.execute(
            "INSERT INTO users (username, hashed_password, totp_secret, totp_enabled) VALUES (?, ?, ?, 1)",
            (uname, h_pwd, secret)
        )
        new_user_id = cursor.lastrowid
        cursor.execute(
            "INSERT OR IGNORE INTO kotak_config (user_id, consumer_key, mobile_number, ucc, mpin, is_connected) VALUES (?, '', '', '', '', 0)",
            (new_user_id,)
        )
        conn.commit()

        uri = get_totp_uri(secret, uname)
        qr_base64 = generate_qr_code_base64(uri)
        return {
            "status": "success",
            "message": "User registered successfully. Please scan QR in Google Authenticator.",
            "username": uname,
            "totp_secret": secret,
            "qr_code": qr_base64
        }

@app.post("/api/auth/login")
def login(req: LoginRequest):
    uname = req.username.strip()
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, username, hashed_password, totp_secret, totp_enabled FROM users WHERE username = ?", (uname,))
        user = cursor.fetchone()
        
        if not user or not verify_password(user["hashed_password"], req.password):
            raise HTTPException(status_code=401, detail="Invalid username or password")

        # Verify Google Authenticator 2FA TOTP code
        if user["totp_enabled"]:
            if not verify_totp(user["totp_secret"], req.totp_code):
                raise HTTPException(status_code=401, detail="Invalid 6-digit Google Authenticator code")

        # Create new unique session, strictly invalidating any other open session
        token = create_new_user_session(user["id"], user["username"])

        # Check and download updated token master for today upon the first login of the day
        try:
            from backend.instrument_master import InstrumentMaster
            asyncio.create_task(asyncio.to_thread(InstrumentMaster.get_instance().ensure_today_master))
        except Exception as e:
            logger.warning(f"Could not trigger background token master check: {e}")

        return {
            "access_token": token,
            "token_type": "bearer",
            "user": {"id": user["id"], "username": user["username"]}
        }

@app.get("/api/auth/setup-2fa")
def setup_2fa(user: dict = Depends(get_current_user)):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT totp_secret FROM users WHERE id = ?", (user["id"],))
        row = cursor.fetchone()
        secret = row["totp_secret"]
        uri = get_totp_uri(secret, user["username"])
        qr_base64 = generate_qr_code_base64(uri)
        return {
            "secret": secret,
            "qr_code": qr_base64,
            "uri": uri
        }

@app.get("/api/auth/me")
def get_me(user: dict = Depends(get_current_user)):
    return user

# --- Kotak Neo Integration Endpoints ---

@app.get("/api/kotak/saved-config")
def get_saved_kotak_config(user: dict = Depends(get_current_user)):
    """Returns saved Kotak credentials so the UI automatically auto-fills them"""
    manager = KotakNeoManager.get_instance(user["id"])
    return manager.get_saved_credentials()

@app.post("/api/kotak/login")
def kotak_login(req: KotakLoginRequest, user: dict = Depends(get_current_user)):
    manager = KotakNeoManager.get_instance(user["id"])
    res = manager.login_totp(
        consumer_key=req.consumer_key,
        mobile_number=req.mobile_number,
        ucc=req.ucc,
        totp=req.totp,
        mpin=req.mpin,
        totp_secret=req.totp_secret
    )
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message", "Kotak Neo authentication failed"))
    return res

@app.post("/api/kotak/restore-session")
def kotak_restore_session(user: dict = Depends(get_current_user)):
    manager = KotakNeoManager.get_instance(user["id"])
    if manager.verify_session(force_check=True):
        return {"status": "success", "message": f"Active in-RAM session verified for {manager.client_name} ({manager.ucc})"}
    raise HTTPException(status_code=400, detail="No active in-memory session. Please enter your 6-digit TOTP to authenticate.")

@app.post("/api/kotak/disconnect")
def kotak_disconnect(user: dict = Depends(get_current_user)):
    manager = KotakNeoManager.get_instance(user["id"])
    return manager.disconnect()

@app.post("/api/kotak/test-session")
def set_test_kotak_session(user: dict = Depends(get_current_user)):
    """Initializes in-RAM test session for automated tests"""
    manager = KotakNeoManager.get_instance(user["id"])
    manager.trade_token = "test_ram_token_only"
    manager.trade_sid = "test_ram_sid_only"
    manager.session_created_at = datetime.now()
    manager.is_connected = True
    return {"status": "success", "message": "In-RAM test session active"}

@app.get("/api/kotak/status")
def kotak_status(user: dict = Depends(get_current_user)):
    manager = KotakNeoManager.get_instance(user["id"])
    return manager.get_status()

@app.get("/api/kotak/limits")
def kotak_limits(user: dict = Depends(get_current_user)):
    manager = KotakNeoManager.get_instance(user["id"])
    if not manager.is_connected:
        raise HTTPException(status_code=403, detail="Kotak Neo login required")
    return manager.get_limits()

@app.get("/api/kotak/positions")
def kotak_positions(user: dict = Depends(get_current_user)):
    manager = KotakNeoManager.get_instance(user["id"])
    if not manager.is_connected:
        raise HTTPException(status_code=403, detail="Kotak Neo login required")
    return manager.get_positions()

class CheckMarginRequest(BaseModel):
    legs: List[Dict[str, Any]]
    max_loss: Optional[float] = None
    max_profit: Optional[float] = None

@app.post("/api/kotak/check-margin")
def kotak_check_margin(req: CheckMarginRequest, user: dict = Depends(get_current_user)):
    """Queries Kotak Neo /quick/user/check-margin endpoint for strategy legs"""
    manager = KotakNeoManager.get_instance(user["id"])
    if not manager.is_connected:
        return {"is_connected": False, "message": "Kotak Neo login required"}
    return manager.check_order_margin(req.legs, max_loss=req.max_loss, max_profit=req.max_profit)

# --- Option Strategies & Stop Loss Endpoints ---

def _enrich_strategy_pnl(strat_dict: dict) -> dict:
    """Computes per-leg PnL and total realized PnL for closed or triggered strategies"""
    if strat_dict.get("status") in ["CLOSED", "TRIGGERED_SL"]:
        calc_total_pnl = 0.0
        has_any_exit = False
        for leg in strat_dict.get("legs", []):
            en = float(leg.get("entry_price") or 0.0)
            ex = float(leg.get("exit_price") or 0.0)
            q = abs(int(leg.get("quantity") or 0))
            is_buy = str(leg.get("action") or "").upper().startswith("B")
            if ex > 0 and en > 0:
                has_any_exit = True
                leg_pnl = (ex - en) * q if is_buy else (en - ex) * q
                leg["realized_pnl"] = round(leg_pnl, 2)
                calc_total_pnl += leg_pnl
            else:
                leg["realized_pnl"] = None
        
        db_pnl = strat_dict.get("realized_pnl")
        if (db_pnl is None or db_pnl == 0.0) and has_any_exit:
            strat_dict["realized_pnl"] = round(calc_total_pnl, 2)
    return strat_dict

@app.get("/api/strategies")
def list_strategies(user: dict = Depends(get_current_user)):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT s.*, 
                   (SELECT COUNT(*) FROM strategy_legs WHERE strategy_id = s.id) as leg_count
            FROM strategies s
            WHERE s.user_id = ?
            ORDER BY s.id DESC
        """, (user["id"],))
        rows = cursor.fetchall()
        
        result = []
        for r in rows:
            strat_dict = dict(r)
            cursor.execute("SELECT * FROM strategy_legs WHERE strategy_id = ?", (r["id"],))
            strat_dict["legs"] = [dict(leg) for leg in cursor.fetchall()]
            enriched = _enrich_strategy_pnl(strat_dict)
            if enriched.get("status") == "ACTIVE":
                s_id = enriched.get("id")
                sl_t = enriched.get("sl_target_type") or "INDEX"
                is_c = (enriched.get("index_sl_mode") == "CANDLE") or (sl_t == "STRATEGY_LTP")
                if is_c:
                    iv = enriched.get("candle_interval") or 5
                    cs = market_engine.candle_state.get(s_id)
                    if cs and cs.get("candle_close_time"):
                        enriched["candle_time_remaining_sec"] = max(0, int((cs["candle_close_time"] - datetime.now()).total_seconds()))
                    else:
                        next_c = market_engine._next_candle_close(iv)
                        enriched["candle_time_remaining_sec"] = max(0, int((next_c - datetime.now()).total_seconds()))
            result.append(enriched)
            
        return result

@app.get("/api/strategies/book")
def get_strategy_book(user: dict = Depends(get_current_user)):
    """Returns complete strategy execution book with all legs and Kotak broker order IDs"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT s.id, s.name, s.strategy_type, s.status, s.order_status,
                   s.index_symbol, s.entry_index_price, s.index_sl_price, s.index_sl_condition,
                   s.index_target_price, s.total_lots, s.net_premium, s.realized_pnl,
                   s.created_at, s.closed_at, s.close_reason,
                   s.max_profit, s.max_loss, s.breakeven_low, s.breakeven_high, s.risk_reward, s.hedge_distance,
                   s.index_sl_mode, s.candle_interval, s.sl_target_type, s.strategy_sl_value
            FROM strategies s
            WHERE s.user_id = ?
            ORDER BY s.id DESC
        """, (user["id"],))
        strategies = []
        for s in cursor.fetchall():
            s_dict = dict(s)
            cursor.execute("""
                SELECT id, instrument_token, trading_symbol, strike, option_type, action,
                       quantity, entry_price, exit_price, order_id, status,
                       execution_status, execution_message, executed_at, exit_order_id, exit_executed_at, exchange_segment
                FROM strategy_legs
                WHERE strategy_id = ?
                ORDER BY id ASC
            """, (s["id"],))
            s_dict["legs"] = [dict(leg) for leg in cursor.fetchall()]
            strategies.append(_enrich_strategy_pnl(s_dict))
        return strategies

@app.get("/api/orders/logs")
def get_order_logs(limit: int = Query(100), user: dict = Depends(get_current_user)):
    """SEBI Mandated Log Keeping: Returns full audit logs for all orders sent and responses received"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, timestamp, trading_symbol, exchange_segment, transaction_type,
                   quantity, price, trigger_price, order_type, product, tag, token, is_amo,
                   latency_ms, status, order_id, error_message, sent_payload, received_response, http_status
            FROM order_logs
            WHERE user_id = ?
            ORDER BY id DESC LIMIT ?
        """, (user["id"], limit))
        return [dict(r) for r in cursor.fetchall()]


@app.get("/api/market/expiries")
def get_market_expiries(underlying: str = Query("NIFTY"), user: dict = Depends(get_current_user)):
    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()
    return master.get_sorted_expiries(underlying=underlying)

@app.get("/api/market/strikes")
def get_market_strikes(expiry: Optional[str] = Query(None), underlying: str = Query("NIFTY"), user: dict = Depends(get_current_user)):
    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()
    return master.get_strikes(expiry, underlying=underlying)

def _calc_option_iv(price: float, spot: float, strike: float, dte: float, is_call: bool, r: float = 0.07) -> float:
    """Calculates Implied Volatility (IV) via Black-Scholes bisection model in microseconds"""
    if price <= 0 or spot <= 0 or strike <= 0 or dte <= 0:
        return 0.0
    import math
    intrinsic = max(0.0, spot - strike if is_call else strike - spot)
    if price <= intrinsic:
        return 0.0
    t = max(0.001, dte / 365.0)
    low, high = 0.01, 3.5
    for _ in range(20):
        mid = (low + high) / 2.0
        d1 = (math.log(spot / strike) + (r + 0.5 * mid ** 2) * t) / (mid * math.sqrt(t))
        d2 = d1 - mid * math.sqrt(t)
        cdf_d1 = (1.0 + math.erf(d1 / math.sqrt(2.0))) / 2.0
        cdf_d2 = (1.0 + math.erf(d2 / math.sqrt(2.0))) / 2.0
        if is_call:
            p = spot * cdf_d1 - strike * math.exp(-r * t) * cdf_d2
        else:
            p = strike * math.exp(-r * t) * (1.0 - cdf_d2) - spot * (1.0 - cdf_d1)
        if abs(p - price) < 0.1:
            return round(mid * 100.0, 1)
        if p < price:
            low = mid
        else:
            high = mid
    return round(mid * 100.0, 1)

def _compute_max_pain(strikes: List[float], ce_oi_map: Dict[float, int], pe_oi_map: Dict[float, int]) -> float:
    """Calculates Max Pain strike (strike minimizing total expiry payoff for option sellers)"""
    if not strikes:
        return 0.0
    min_pain = float("inf")
    max_pain_strike = strikes[0]
    for s in strikes:
        pain = 0.0
        for k in strikes:
            pain += ce_oi_map.get(k, 0) * max(0.0, s - k)
            pain += pe_oi_map.get(k, 0) * max(0.0, k - s)
        if pain < min_pain:
            min_pain = pain
            max_pain_strike = s
    return max_pain_strike

@app.get("/api/market/chain")
def get_option_chain(
    expiry: Optional[str] = Query(None),
    count: int = Query(10),
    underlying: str = Query("NIFTY"),
    user: dict = Depends(get_current_user)
):
    """
    Returns enriched live Option Chain data including:
    LTP, Open Interest (OI), Volume, Net Change, IV, Intrinsic & Time Value,
    PCR (Put-Call Ratio), Max Pain strike, and ATM/ITM indicators.
    Efficiently queries Kotak Neo in a single batch request to avoid API rate-limits.
    """
    manager = KotakNeoManager.get_instance(user["id"])

    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()
    u = underlying.upper() if underlying else "NIFTY"
    is_sensex = (u == "SENSEX")
    default_spot = 80000.0 if is_sensex else 25100.0
    live_spot = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
    spot = live_spot or default_spot

    snapshot = master.get_option_chain_snapshot(spot, expiry, count, underlying=u)
    exp_code = snapshot.get("expiry")
    chain_rows = snapshot.get("chain", [])

    # Collect instruments for single batch quote request
    batch_instruments = []
    seg = "bse_fo" if is_sensex else "nse_fo"
    for row in chain_rows:
        if row.get("ce"):
            batch_instruments.append({"segment": seg, "token": row["ce"]["token"], "symbol": row["ce"]["trading_symbol"]})
        if row.get("pe"):
            batch_instruments.append({"segment": seg, "token": row["pe"]["token"], "symbol": row["pe"]["trading_symbol"]})

    # Fetch live quotes in a single batch request from Kotak Neo if connected
    batch_quotes = {}
    if manager.is_connected and batch_instruments:
        try:
            batch_quotes = manager.get_batch_quotes(batch_instruments)
            for k, q in batch_quotes.items():
                if q.get("ltp") and q["ltp"] > 0:
                    market_engine.symbol_ltp_cache[k] = q["ltp"]
        except Exception as e:
            logger.debug(f"Batch quotes fetch error in option chain: {e}")

    # Calculate DTE for IV
    dte = 2.0
    exp_dict = master.expiries.get(u, {})
    if exp_code and exp_code in exp_dict:
        exp_info = exp_dict[exp_code]
        exp_dt = exp_info.get("dt")
        if exp_dt:
            from datetime import date
            cur_d = date.today()
            exp_d = exp_dt.date() if hasattr(exp_dt, "date") else exp_dt
            diff = (exp_d - cur_d).days
            dte = max(0.35, float(diff) + 0.35)

    total_ce_oi = 0
    total_pe_oi = 0
    total_ce_vol = 0
    total_pe_vol = 0
    ce_oi_map = {}
    pe_oi_map = {}
    strikes_list = []

    # Enrich each strike row
    for row in chain_rows:
        stk = float(row["strike"])
        strikes_list.append(stk)

        for side, is_call in [("ce", True), ("pe", False)]:
            inst = row.get(side)
            if not inst:
                continue

            tok = str(inst.get("token") or "")
            sym = str(inst.get("trading_symbol") or "")
            q = batch_quotes.get(tok) or batch_quotes.get(sym) or {}

            # 1. LTP
            ltp = q.get("ltp") or market_engine.get_option_price(sym, stk, "CE" if is_call else "PE", tok)
            if ltp <= 0:
                ltp = master.estimate_option_price(spot, stk, "CE" if is_call else "PE", exp_code, u)
            ltp = round(float(ltp), 2)

            # 2. OI (Open Interest)
            oi = q.get("oi") or inst.get("open_interest") or 0

            # 3. Volume
            volume = q.get("volume") or 0

            # 4. Base Price & Net Change
            base_p = float(inst.get("base_price") or 0.0)
            if q.get("change") is not None and abs(q.get("change")) > 0:
                change = round(float(q["change"]), 2)
                pct_change = round(float(q.get("pct_change") or 0.0), 2)
            elif base_p > 0:
                change = round(ltp - base_p, 2)
                pct_change = round((change / base_p) * 100.0, 2)
            else:
                change = 0.0
                pct_change = 0.0

            # 5. Intrinsic & Time Value
            intrinsic = max(0.0, round(spot - stk if is_call else stk - spot, 2))
            time_value = max(0.0, round(ltp - intrinsic, 2))

            # 6. Implied Volatility (IV)
            iv = _calc_option_iv(ltp, spot, stk, dte, is_call)

            # Save back into inst dict
            inst["ltp"] = ltp
            inst["oi"] = oi
            inst["volume"] = volume
            inst["change"] = change
            inst["pct_change"] = pct_change
            inst["intrinsic"] = intrinsic
            inst["time_value"] = time_value
            inst["iv"] = iv
            inst["is_itm"] = (stk < spot) if is_call else (stk > spot)

            if is_call:
                total_ce_oi += oi
                total_ce_vol += volume
                ce_oi_map[stk] = oi
            else:
                total_pe_oi += oi
                total_pe_vol += volume
                pe_oi_map[stk] = oi

    # PCR (Put Call Ratio)
    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 1.0

    # Max Pain Strike
    max_pain = _compute_max_pain(strikes_list, ce_oi_map, pe_oi_map)

    snapshot["is_live"] = market_engine.is_live and manager.is_connected
    snapshot["total_ce_oi"] = total_ce_oi
    snapshot["total_pe_oi"] = total_pe_oi
    snapshot["total_ce_vol"] = total_ce_vol
    snapshot["total_pe_vol"] = total_pe_vol
    snapshot["pcr"] = pcr
    snapshot["max_pain"] = max_pain
    snapshot["underlying"] = u

    return snapshot

@app.get("/api/algo/straddle/chart")
def get_straddle_algo_chart(
    underlying: str = Query("NIFTY"),
    tf: int = Query(1),
    expiry: Optional[str] = Query(None),
    strike_offset: Optional[int] = Query(None),
    user: dict = Depends(get_current_user)
):
    """Returns 9:15-open anchored ATM straddle / OTM strangle OHLCV + VWAPs + intraday P&L curve"""
    from backend.straddle_algo import straddle_algo_service
    return straddle_algo_service.get_straddle_chart_data(
        underlying=underlying,
        tf=tf,
        expiry_code=expiry,
        strike_offset=strike_offset,
        user_id=user["id"]
    )

class StraddleAlgoActionRequest(BaseModel):
    underlying: str = "NIFTY"
    lots: Optional[int] = 1
    expiry_code: Optional[str] = None
    strike_offset: Optional[int] = None
    exec_mode: Optional[str] = None
    trade_mode: Optional[str] = None
    algo_id: Optional[str] = None
    action: Optional[str] = None

@app.get("/api/algo/straddle/state")
def get_straddle_algo_state(underlying: str = Query("NIFTY"), user: dict = Depends(get_current_user)):
    """Returns independent state, trades, P&L summary, 1m candle logs, and SEBI audit logs"""
    from backend.straddle_algo import straddle_algo_service
    return straddle_algo_service.get_algo_state(underlying=underlying)

@app.post("/api/algo/straddle/config")
def update_straddle_algo_config(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    """Updates strike offset (0 = ATM Straddle, 50..500 = OTM Strangle) and expiry before 09:15 or while FLAT/Stopped"""
    from backend.straddle_algo import straddle_algo_service
    try:
        return straddle_algo_service.set_strike_and_expiry(
            req.underlying, req.strike_offset, req.expiry_code
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Config update failed: {e}")

@app.post("/api/algo/straddle/start")
def start_straddle_algo(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    from backend.straddle_algo import straddle_algo_service
    try:
        return straddle_algo_service.start_algo(req.underlying, req.lots or 1, req.expiry_code, req.strike_offset)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

@app.post("/api/algo/straddle/stop")
def stop_straddle_algo(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    from backend.straddle_algo import straddle_algo_service
    return straddle_algo_service.stop_algo(req.underlying)

@app.post("/api/algo/straddle/mode")
def set_straddle_algo_mode(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    from backend.straddle_algo import straddle_algo_service
    return straddle_algo_service.set_algo_mode(req.underlying, req.exec_mode or "AUTO", req.lots)

@app.post("/api/algo/straddle/trade-mode")
def set_straddle_algo_trade_mode(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    """Switches PAPER vs REAL BROKER execution safely"""
    from backend.straddle_algo import straddle_algo_service
    try:
        return straddle_algo_service.set_algo_trade_mode(
            req.underlying, req.trade_mode or "PAPER", req.algo_id, user_id=user["id"]
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Trade mode switch failed: {e}")

@app.post("/api/algo/straddle/manual-order")
def place_straddle_manual_order(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    """Places a Paper or Real Broker manual trade (SELL / BUY / EXIT) with SEBI audit trail"""
    from backend.straddle_algo import straddle_algo_service
    try:
        return straddle_algo_service.place_manual_trade(
            req.underlying, req.action or "SELL", req.lots or 1, req.expiry_code, req.strike_offset, user_id=user["id"]
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Manual straddle order failed: {e}")

@app.post("/api/algo/straddle/trades/{trade_id}/close")
def close_straddle_algo_trade(trade_id: int, user: dict = Depends(get_current_user)):
    """Squares off an open Straddle Algo trade (Paper or Real Broker)"""
    from backend.straddle_algo import straddle_algo_service
    try:
        return straddle_algo_service.square_off_trade(trade_id)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Square-off failed: {e}")

@app.get("/api/algo/straddle/audit")
def get_straddle_sebi_audit(
    underlying: Optional[str] = Query(None),
    execution_mode: Optional[str] = Query(None),
    limit: int = Query(300),
    user: dict = Depends(get_current_user)
):
    """Returns SEBI-compliant Algo Order Audit Trail records"""
    from backend.straddle_algo import straddle_algo_service
    return {
        "status": "success",
        "audit_logs": straddle_algo_service.get_sebi_audit_logs(underlying, execution_mode, limit)
    }

@app.get("/api/algo/straddle/audit/export")
def export_straddle_sebi_audit_csv(
    underlying: Optional[str] = Query(None),
    execution_mode: Optional[str] = Query(None),
    user: dict = Depends(get_current_user)
):
    """Exports SEBI Algo Order Audit Trail as downloadable CSV for 5-year regulatory archiving"""
    import csv, io
    from fastapi.responses import StreamingResponse
    from backend.straddle_algo import straddle_algo_service

    rows = straddle_algo_service.get_sebi_audit_logs(underlying, execution_mode, limit=1000)
    output = io.StringIO()
    cols = [
        "id", "created_at", "algo_id", "execution_mode", "trigger_type", "underlying",
        "trade_id", "trading_symbol", "exchange_segment", "token", "transaction_type",
        "quantity", "lots", "product", "order_type", "client_order_tag", "broker_order_id",
        "order_status", "fill_price", "client_static_ip", "latency_ms", "signal_reason", "strategy_params_json"
    ]
    writer = csv.DictWriter(output, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=sebi_algo_audit_{datetime.now().strftime('%Y-%m-%d')}.csv"}
    )

@app.get("/api/algo/straddle/performance")
def get_straddle_past_performance(
    days: int = Query(30),
    underlying: Optional[str] = Query(None),
    user: dict = Depends(get_current_user)
):
    """Returns Past Performance realized P&L summary, daily breakdown, and closed trade history."""
    from backend.straddle_algo import straddle_algo_service
    return straddle_algo_service.get_past_performance(days=days, underlying=underlying)

@app.get("/api/algo/straddle-920/state")
def get_straddle_920_state(underlying: str = Query("NIFTY"), user: dict = Depends(get_current_user)):
    from backend.straddle_920 import straddle_920_service
    return straddle_920_service.get_state(underlying)

@app.post("/api/algo/straddle-920/start")
def start_straddle_920(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    from backend.straddle_920 import straddle_920_service
    return straddle_920_service.start(req.underlying, req.lots or 1, req.trade_mode)

@app.post("/api/algo/straddle-920/stop")
def stop_straddle_920(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    from backend.straddle_920 import straddle_920_service
    return straddle_920_service.stop(req.underlying)

@app.post("/api/algo/straddle-920/trade-mode")
def set_straddle_920_trade_mode(req: StraddleAlgoActionRequest, user: dict = Depends(get_current_user)):
    from backend.straddle_920 import straddle_920_service
    try:
        return straddle_920_service.set_trade_mode(req.underlying, req.trade_mode or "PAPER")
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

class ScalpActionRequest(BaseModel):
    underlying: str = "NIFTY"
    option_type: str = "CE"
    lots: int = 1
    sl_price: Optional[float] = 0.0
    exit_all: bool = False
    expiry_code: Optional[str] = None
    strike_offset: Optional[int] = None

@app.get("/api/algo/scalp/state")
def get_scalp_state(underlying: str = Query("NIFTY"), user: dict = Depends(get_current_user)):
    from backend.scalp_engine import scalp_service
    return scalp_service.get_state(underlying)

@app.get("/api/algo/scalp/history")
def get_scalp_history(days: int = Query(30), underlying: Optional[str] = Query(None), user: dict = Depends(get_current_user)):
    from backend.scalp_engine import scalp_service
    return scalp_service.get_history(days=days, underlying=underlying)

@app.post("/api/algo/scalp/buy")
def scalp_buy(req: ScalpActionRequest, user: dict = Depends(get_current_user)):
    from backend.scalp_engine import scalp_service
    try:
        return scalp_service.buy_leg(req.underlying, req.option_type, req.lots, req.sl_price or 0.0, req.expiry_code, req.strike_offset, user_id=user["id"])
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/algo/scalp/sell")
def scalp_sell(req: ScalpActionRequest, user: dict = Depends(get_current_user)):
    from backend.scalp_engine import scalp_service
    try:
        return scalp_service.sell_leg(req.underlying, req.option_type, req.lots, req.exit_all, user_id=user["id"])
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/algo/scalp/sl")
def scalp_set_sl(req: ScalpActionRequest, user: dict = Depends(get_current_user)):
    from backend.scalp_engine import scalp_service
    try:
        return scalp_service.set_sl(req.underlying, req.option_type, req.sl_price or 0.0)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/algo/tfc/candles")
def get_tfc_candles(
    underlying: str = Query("NIFTY"),
    option_type: str = Query("CE"),
    strike: float = Query(0.0),
    expiry_code: Optional[str] = Query(None),
    tf: int = Query(1),
    user: dict = Depends(get_current_user)
):
    from backend.instrument_master import InstrumentMaster
    from backend.straddle_algo import straddle_algo_service
    u = underlying.upper() if underlying.upper() in ("NIFTY", "SENSEX", "BANKNIFTY") else "NIFTY"
    opt = str(option_type or "CE").upper()
    tf_val = max(1, min(15, int(tf or 1)))
    try:
        if opt == "INDEX" or strike <= 0:
            res = straddle_algo_service.get_straddle_chart_data(
                "SENSEX" if u == "SENSEX" else "NIFTY", tf=tf_val, expiry_code=expiry_code, strike_offset=0, user_id=user["id"]
            )
            return {"status": "success", "candles": res.get("candles") or []}

        master = InstrumentMaster.get_instance()
        inst = master.resolve_option(float(strike), opt, expiry_code or None, underlying=u)
        if not inst:
            return {"status": "error", "message": f"Token not found in InstrumentMaster for {u} {strike} {opt}", "candles": []}

        # Use distinct cache key for CE vs PE so they never collide
        ce_k = float(strike) if opt == "CE" else -float(strike)
        pe_k = float(strike) if opt == "PE" else -float(strike)
        straddle_algo_service._sync_kotak_historical_straddle(
            u=u,
            exp_code=inst.expiry_code,
            ce_strike=ce_k,
            pe_strike=pe_k,
            ce_inst=inst,
            pe_inst=inst,
            user_id=user["id"]
        )
        key = (u, inst.expiry_code, ce_k, pe_k)
        series = straddle_algo_service._mem_candles.get(key, {})
        bars_1m = [
            {
                "ts": int(ts_k),
                "open": float(v.get("ce_open") or 0),
                "high": float(v.get("ce_high") or 0),
                "low": float(v.get("ce_low") or 0),
                "close": float(v.get("ce_close") or 0),
                "volume": float(v.get("ce_vol") or 1),
            }
            for ts_k, v in sorted(series.items())
            if float(v.get("ce_close") or 0) > 0
        ]
        if not bars_1m:
            return {"status": "success", "token": str(inst.token), "symbol": inst.trading_symbol, "candles": []}

        if tf_val == 1:
            candles = [{"time": int(b["ts"]), "open": float(b["open"]), "high": float(b["high"]), "low": float(b["low"]), "close": float(b["close"]), "volume": float(b.get("volume") or 1)} for b in bars_1m]
        else:
            candles = []
            bucket_sec = tf_val * 60
            cur = None
            for b in bars_1m:
                bt = (int(b["ts"]) // bucket_sec) * bucket_sec
                if cur is None or cur["time"] != bt:
                    if cur is not None:
                        candles.append(cur)
                    cur = {"time": bt, "open": float(b["open"]), "high": float(b["high"]), "low": float(b["low"]), "close": float(b["close"]), "volume": float(b.get("volume") or 1)}
                else:
                    cur["high"] = max(cur["high"], float(b["high"]))
                    cur["low"] = min(cur["low"], float(b["low"]))
                    cur["close"] = float(b["close"])
                    cur["volume"] += float(b.get("volume") or 0)
            if cur is not None:
                candles.append(cur)
        return {"status": "success", "token": str(inst.token), "symbol": inst.trading_symbol, "candles": candles}
    except Exception as e:
        return {"status": "error", "message": str(e), "candles": []}

@app.get("/api/algo/tfc/candles")
def get_tfc_candles(
    underlying: str = Query("NIFTY"),
    kind: str = Query("OPTION"),
    strike: float = Query(0.0),
    option_type: str = Query("CE"),
    expiry_code: Optional[str] = Query(None),
    tf: int = Query(1),
    user: dict = Depends(get_current_user)
):
    """Fetches 2-day intraday candles for any option strike (via InstrumentMaster token) or index."""
    from backend.instrument_master import InstrumentMaster, OptionInstrument
    from backend.straddle_algo import straddle_algo_service
    from datetime import datetime, timedelta
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    now_ist = datetime.now(ist)
    u = (underlying or "NIFTY").upper()
    k = (kind or "OPTION").upper()
    tf_val = max(1, min(15, int(tf or 1)))

    if k == "INDEX":
        idx_map = {
            "NIFTY": OptionInstrument("nse_cm", "26000", "Nifty 50", "NIFTY", 0.0, "INDEX", "INDEX", 65),
            "SENSEX": OptionInstrument("bse_cm", "1", "SENSEX", "SENSEX", 0.0, "INDEX", "INDEX", 20),
            "BANKNIFTY": OptionInstrument("nse_cm", "26009", "Nifty Bank", "BANKNIFTY", 0.0, "INDEX", "INDEX", 30),
        }
        inst = idx_map.get(u, idx_map["NIFTY"])
    else:
        master = InstrumentMaster.get_instance()
        exp = expiry_code
        if not exp:
            exps = master.get_available_expiries(u)
            exp = exps[0]["expiry_code"] if exps else ""
        opt = "PE" if str(option_type).upper() == "PE" else "CE"
        inst = master.resolve_option(float(strike), opt, exp, underlying=u)
        if not inst:
            return {"status": "error", "message": f"Token not found for {u} {int(strike)} {opt}", "candles": []}

    # Fetch last 2 working days + today
    end_dt = now_ist
    start_dt = (now_ist - timedelta(days=4)).replace(hour=9, minute=15, second=0, microsecond=0)
    raw_bars = straddle_algo_service._fetch_kotak_intraday_1m_bars(inst, start_dt, end_dt, user_id=user["id"])

    # Aggregate to requested timeframe if > 1m
    candles = []
    if tf_val == 1:
        for b in raw_bars:
            candles.append({
                "time": int(b["ts"]),
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
                "volume": int(b.get("volume") or 1),
            })
    else:
        buckets = {}
        sec = tf_val * 60
        for b in raw_bars:
            bt = (int(b["ts"]) // sec) * sec
            if bt not in buckets:
                buckets[bt] = {
                    "time": bt,
                    "open": float(b["open"]),
                    "high": float(b["high"]),
                    "low": float(b["low"]),
                    "close": float(b["close"]),
                    "volume": int(b.get("volume") or 1),
                }
            else:
                cur = buckets[bt]
                cur["high"] = max(cur["high"], float(b["high"]))
                cur["low"] = min(cur["low"], float(b["low"]))
                cur["close"] = float(b["close"])
                cur["volume"] += int(b.get("volume") or 1)
        candles = [buckets[k] for k in sorted(buckets.keys())]

    return {
        "status": "success",
        "symbol": inst.trading_symbol,
        "token": str(inst.token),
        "exchange_segment": inst.exchange_segment,
        "candles": candles,
    }

@app.get("/api/market/option-quote")
def get_single_option_quote(
    underlying: str = Query("NIFTY"),
    expiry: Optional[str] = Query(None),
    strike: float = Query(...),
    option_type: str = Query(...),
    user: dict = Depends(get_current_user)
):
    """Fetches real-time live LTP and instrument metadata for a specific option contract"""
    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()
    u = underlying.upper() if underlying else "NIFTY"
    is_sensex = (u == "SENSEX")
    seg = "bse_fo" if is_sensex else "nse_fo"

    # 1. Resolve contract
    inst = master.resolve_option(strike, option_type, expiry, underlying=u)
    if not inst:
        raise HTTPException(status_code=404, detail=f"Contract not found for {u} {strike} {option_type}")

    token = inst.token
    symbol = inst.trading_symbol

    # 2. Check live LTP in market engine cache
    ltp = market_engine.get_option_price(symbol, strike, option_type, token)

    # If missing or zero, fetch live from Kotak Neo API directly
    manager = KotakNeoManager.get_instance(user["id"])
    if ltp <= 0 and manager.is_connected:
        try:
            live_quote = manager.get_instrument_ltp(seg, token, symbol)
            if live_quote > 0:
                ltp = live_quote
                market_engine.symbol_ltp_cache[token] = ltp
                market_engine.symbol_ltp_cache[symbol] = ltp
        except Exception as e:
            logger.debug(f"Error fetching live quote for {symbol}: {e}")

    # Fallback to pricing model if market is closed / no trade today
    spot = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
    if spot <= 0:
        spot = 80000.0 if is_sensex else 24500.0
    if ltp <= 0:
        ltp = master.estimate_option_price(spot, strike, option_type, inst.expiry_date, u)

    # Intrinsic / Time value
    is_ce = option_type.upper() == "CE"
    intrinsic = max(0.0, round(spot - strike if is_ce else strike - spot, 2))
    time_value = max(0.0, round(ltp - intrinsic, 2))

    return {
        "status": "success",
        "symbol": symbol,
        "trading_symbol": symbol,
        "token": token,
        "strike": inst.strike,
        "option_type": inst.option_type,
        "expiry_code": inst.expiry_code,
        "expiry_date": inst.expiry_date,
        "exchange_segment": inst.exchange_segment,
        "lot_size": inst.lot_size,
        "ltp": round(ltp, 2),
        "spot": round(spot, 2),
        "intrinsic": intrinsic,
        "intrinsic_value": intrinsic,
        "time_value": time_value
    }

@app.post("/api/market/refresh-master")
def refresh_token_master(user: dict = Depends(get_current_user)):
    """Manually force re-download of today's scrip master from Kotak Neo"""
    manager = KotakNeoManager.get_instance(user["id"])
    key = manager.consumer_key
    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()
    success = master.ensure_today_master(force=True, consumer_key=key)
    expiries = master.get_sorted_expiries()
    return {
        "status": "success" if success else "warning",
        "message": "Token master updated successfully for today!" if success else "Using existing token master copy.",
        "expiries_count": len(expiries),
        "nearest_expiry": expiries[0]["display"] if expiries else None,
        "expiries": expiries
    }

@app.post("/api/strategies/preview")
def preview_strategy(req: StrategyPreviewRequest, user: dict = Depends(get_current_user)):
    """Computes exact strikes, expiries, tokens, symbols, auto strategy name, and payoff profile for preset"""
    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()
    u = (req.underlying or "NIFTY").upper()
    is_sensex = (u == "SENSEX")
    default_spot = 80000.0 if is_sensex else 25100.0
    live_spot = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
    spot = req.spot_price or live_spot or default_spot
    default_spread = 200.0 if is_sensex else 100.0
    step = 100.0 if is_sensex else 50.0
    effective_hedge = req.hedge_distance if req.hedge_distance is not None else (req.spread_width or default_spread)

    if req.custom_legs and len(req.custom_legs) > 0:
        legs = master.resolve_custom_legs(
            custom_legs=req.custom_legs,
            spot_price=spot,
            default_expiry=req.expiry_code,
            lots=req.lots or 1,
            underlying=u
        )
    else:
        legs = master.build_strategy_legs(
            strategy_type=req.strategy_type,
            spot_price=spot,
            expiry_code=req.expiry_code,
            spread_width=effective_hedge,
            wing_width=req.wing_width or (600.0 if is_sensex else 300.0),
            lots=req.lots or 1,
            main_strike=req.main_strike,
            hedge_distance=effective_hedge,
            underlying=u
        )

    # ── Fetch Live Real Quotes from Kotak Neo API if connected ──
    try:
        manager = KotakNeoManager.get_instance(user["id"])
        if manager.is_connected:
            import concurrent.futures
            def _fetch_live_quote(leg):
                # Don't overwrite if user manually set a custom price
                if leg.get("is_custom_price") and float(leg.get("price") or 0.0) > 0:
                    return float(leg["price"])
                tok = str(leg.get("token") or "").strip()
                sym = str(leg.get("trading_symbol") or "").strip()
                seg = str(leg.get("exchange_segment") or ("bse_fo" if is_sensex else "nse_fo")).strip()
                
                cached = market_engine.get_option_price(sym, leg.get("strike", 0), leg.get("option_type", ""), tok)
                if cached > 0:
                    return cached

                try:
                    ltp = manager.get_instrument_ltp(seg, tok, sym)
                    if ltp > 0:
                        market_engine.symbol_ltp_cache[sym] = ltp
                        if tok:
                            market_engine.symbol_ltp_cache[tok] = ltp
                        return ltp
                except Exception as e:
                    logger.warning(f"Error fetching live quote for {sym}: {e}")
                return 0.0

            if legs:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(legs))) as executor:
                    live_quotes = list(executor.map(_fetch_live_quote, legs))

                for leg, ltp in zip(legs, live_quotes):
                    if ltp > 0:
                        leg["price"] = ltp
                        leg["entry_price"] = ltp
    except Exception as e:
        logger.error(f"Error in preview live quote retrieval: {e}")

    payoff = master.compute_payoff_profile(legs, spot, underlying=u)
    auto_name = master.generate_strategy_name(req.strategy_type, legs, underlying=u)
    anchor = req.main_strike if req.main_strike is not None else (round(spot / step) * step)

    # Fetch live full margin from Kotak Neo API if connected
    margin_req = payoff.get("margin_required")
    try:
        if manager.is_connected and legs:
            margin_res = manager.check_order_margin(legs, max_loss=payoff.get("max_loss"), max_profit=payoff.get("max_profit"))
            if margin_res and margin_res.get("broker_total_margin", 0) > 0:
                margin_req = margin_res["broker_total_margin"]
    except Exception as e:
        logger.debug(f"Error checking broker margin during preview: {e}")

    return {
        "strategy_type": req.strategy_type,
        "strategy_name": auto_name,
        "spot_price": spot,
        "main_strike": anchor,
        "hedge_distance": effective_hedge,
        "expiry_code": req.expiry_code,
        "legs": legs,
        "max_profit": payoff.get("max_profit"),
        "max_loss": payoff.get("max_loss"),
        "breakeven_low": payoff.get("breakeven_low"),
        "breakeven_high": payoff.get("breakeven_high"),
        "breakevens": payoff.get("breakevens", []),
        "risk_reward": payoff.get("risk_reward"),
        "margin_required": margin_req,
        "net_premium": payoff.get("net_premium"),
        "payoff_curve": payoff.get("payoff_curve", [])
    }

@app.post("/api/orders/place")
def place_single_order(req: SingleOrderRequest, user: dict = Depends(get_current_user)):
    """Places a single order on Kotak Neo API with token and symbol verification"""
    manager = KotakNeoManager.get_instance(user["id"])
    if not manager.is_connected:
        raise HTTPException(status_code=403, detail="Kotak Neo login required")

    res = manager.place_order_leg({
        "trading_symbol": req.trading_symbol,
        "token": req.token,
        "action": req.action,
        "quantity": req.quantity,
        "strike": req.strike,
        "option_type": req.option_type,
        "product": req.product or "MIS",
        "order_type": req.order_type or "MKT",
        "price": req.price or 0.0,
        "exchange_segment": req.exchange_segment or ("nse_cm" if req.product == "CNC" else "nse_fo")
    })
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message", "Order rejected"))
    return res

@app.post("/api/orders/test-itc")
def test_itc_order(user: dict = Depends(get_current_user)):
    """Places a live test order for 1 share of ITC (ITC-EQ, token 1660, nse_cm, CNC) on Kotak Neo and measures latency"""
    manager = KotakNeoManager.get_instance(user["id"])
    if not manager.is_connected:
        raise HTTPException(status_code=403, detail="Kotak Neo login required")

    t0 = time.time()
    res = manager.place_order_leg({
        "trading_symbol": "ITC-EQ",
        "token": "1660",
        "action": "BUY",
        "quantity": 1,
        "exchange_segment": "nse_cm",
        "product": "CNC",
        "order_type": "L",
        "price": 400.0,
        "tag": "TEST_ITC_1"
    })
    elapsed_ms = int((time.time() - t0) * 1000)
    res["benchmark_latency_ms"] = elapsed_ms
    logger.info(f"Test ITC order latency: {elapsed_ms} ms (Broker Result: {res.get('status')})")
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message", "ITC Test Order Rejected"))
    return res

@app.post("/api/orders/naked")
def place_naked_order(req: NakedOrderRequest, background_tasks: BackgroundTasks, user: dict = Depends(get_current_user)):
    """
    Executes a single-leg Naked Option trade (Buy or Sell) on Kotak Neo (or in Paper Simulation),
    and immediately places a broker Stop-Loss (SL / SL-M) order directly with the broker (or simulated).
    Records the position in active strategies for live PnL and exit tracking.
    """
    is_paper = bool(getattr(req, "is_paper", False))
    manager = None
    if not is_paper:
        manager = KotakNeoManager.get_instance(user["id"])
        if not manager.is_connected:
            raise HTTPException(status_code=403, detail="Kotak Neo login required to place live orders.")

    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()
    u = (req.underlying or "NIFTY").upper()
    is_sensex = (u == "SENSEX")
    seg = "bse_fo" if is_sensex else "nse_fo"
    exp = req.expiry_code or req.expiry
    # 1. Resolve Instrument
    inst = master.resolve_option(req.strike, req.option_type, exp, underlying=u)
    if not inst:
        raise HTTPException(
            status_code=400,
            detail=f"Could not resolve option contract for {u} {req.strike} {req.option_type} ({exp})"
        )

    token = inst.token
    symbol = inst.trading_symbol
    lot_size = inst.lot_size if (inst and inst.lot_size) else (20 if is_sensex else 65)
    quantity = req.quantity if (req.quantity and req.quantity > 0) else int((req.lots or 1) * lot_size)

    # Live LTP Quote
    live_ltp = market_engine.get_option_price(symbol, req.strike, req.option_type, token)
    if live_ltp <= 0:
        live_ltp = master.estimate_option_price(
            market_engine.sensex_spot if is_sensex else market_engine.nifty_spot,
            req.strike, req.option_type, inst.expiry_date, u
        )

    action_norm = "BUY" if str(req.action).upper().startswith("B") else "SELL"
    is_buy = (action_norm == "BUY")

    # Validate Stop-Loss if enabled
    if req.enable_sl:
        if req.sl_trigger_price <= 0:
            raise HTTPException(status_code=400, detail="Please enter a valid Stop-Loss trigger price greater than 0.")
        if is_buy and req.sl_trigger_price >= live_ltp:
            raise HTTPException(
                status_code=400,
                detail=f"For Option BUY, Stop-Loss trigger price (₹{req.sl_trigger_price:.2f}) must be below current LTP (₹{live_ltp:.2f})."
            )
        if not is_buy and req.sl_trigger_price <= live_ltp:
            raise HTTPException(
                status_code=400,
                detail=f"For Option SELL, Stop-Loss trigger price (₹{req.sl_trigger_price:.2f}) must be above current LTP (₹{live_ltp:.2f})."
            )

    # 2. Create Strategy Record in SQLite FIRST (for SEBI mandated order logging)
    strat_type = "NAKED_BUY" if is_buy else "NAKED_SELL"
    strat_name = f"{u} {int(req.strike)} {req.option_type} ({action_norm} {req.lots or 1} Lot)"
    net_prem = round(live_ltp * quantity * (-1 if is_buy else 1), 2)
    max_prof = None if is_buy else round(live_ltp * quantity, 2)
    max_ls = round(abs(live_ltp - req.sl_trigger_price) * quantity, 2) if req.enable_sl else (round(live_ltp * quantity, 2) if is_buy else None)

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO strategies
            (user_id, name, strategy_type, index_symbol, index_sl_price, index_sl_condition,
             entry_index_price, net_premium, max_profit, max_loss, total_lots,
             index_sl_mode, candle_interval, sl_target_type, strategy_sl_value, order_status, status, is_paper)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user["id"], strat_name, strat_type, u, 0.0,
            "LESS_THAN_OR_EQUAL" if is_buy else "GREATER_THAN_OR_EQUAL",
            market_engine.sensex_spot if is_sensex else market_engine.nifty_spot,
            net_prem, max_prof, max_ls, req.lots or 1,
            "LIVE", 0, "BROKER_SL", req.sl_trigger_price, "ROUTING", "ACTIVE", 1 if is_paper else 0
        ))
        strat_id = cursor.lastrowid

        cursor.execute("""
            INSERT INTO strategy_legs
            (strategy_id, instrument_token, trading_symbol, strike, option_type, action,
             quantity, entry_price, exchange_segment, status, execution_status, is_paper)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 'ROUTING', ?)
        """, (
            strat_id, token, symbol, req.strike, req.option_type, action_norm,
            quantity, live_ltp, seg, 1 if is_paper else 0
        ))
        leg_id = cursor.lastrowid
        conn.commit()

    # If Paper Trading: simulate fills immediately without touching Kotak Neo broker API
    if is_paper:
        ts_now = int(time.time() * 1000)
        entry_order_id = f"PAPER_{ts_now}"
        sl_order_id = f"PAPER_SL_{ts_now}" if req.enable_sl else None
        fill_price = float(req.limit_price or req.price or live_ltp)

        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE strategy_legs
                SET order_id = ?, exit_order_id = ?, entry_price = ?, status = 'OPEN',
                    execution_status = 'SUCCESS', execution_message = 'Simulated Paper Order'
                WHERE id = ?
            """, (str(entry_order_id), str(sl_order_id) if sl_order_id else None, fill_price, leg_id))
            cursor.execute("UPDATE strategies SET order_status = 'ALL_PLACED' WHERE id = ?", (strat_id,))
            conn.commit()

        market_engine.reload_active_strategies()
        logger.info(f"✔ [PAPER] Naked {action_norm} simulated order executed: {symbol} @ ₹{fill_price:.2f} (SL: {req.sl_trigger_price})")

        return {
            "status": "success",
            "strategy_id": strat_id,
            "name": strat_name,
            "order_id": str(entry_order_id),
            "entry_order_id": str(entry_order_id),
            "exit_order_id": str(sl_order_id) if sl_order_id else None,
            "sl_order_id": str(sl_order_id) if sl_order_id else None,
            "sl_status": "PLACED" if sl_order_id else ("DISABLED"),
            "sl_error": None,
            "fill_price": fill_price,
            "quantity": quantity,
            "is_paper": True,
            "message": f"[PAPER] Naked {action_norm} order executed in simulation at ₹{fill_price:.2f}! Zero broker orders sent."
        }

    # 3. Place Entry Order on Kotak Neo API (with strategy_id linked for order_logs)
    entry_payload = {
        "trading_symbol": symbol,
        "token": token,
        "action": action_norm,
        "quantity": quantity,
        "strike": req.strike,
        "option_type": req.option_type,
        "product": req.product or "MIS",
        "order_type": req.order_type or "MKT",
        "price": float(req.limit_price or req.price or 0.0),
        "exchange_segment": seg
    }

    logger.info(f"Placing Naked {action_norm} entry order for Strategy #{strat_id}: {symbol} ({quantity} qty @ {req.order_type})...")
    entry_res = manager.place_order_leg(entry_payload, strategy_id=strat_id, is_exit=False)
    if entry_res.get("status") != "success":
        err = entry_res.get("message") or "Entry order rejected by Kotak Neo"
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE strategies SET order_status = 'ALL_REJECTED', status = 'REJECTED' WHERE id = ?", (strat_id,))
            cursor.execute("UPDATE strategy_legs SET status = 'REJECTED', execution_status = 'FAILED', execution_message = ? WHERE id = ?", (err, leg_id))
            conn.commit()
        raise HTTPException(status_code=400, detail=f"Entry order failed on Kotak: {err}")

    entry_order_id = entry_res.get("order_id")
    fill_price = float(req.limit_price or req.price or live_ltp)

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE strategy_legs
            SET order_id = ?, entry_price = ?, status = 'OPEN', execution_status = 'SUCCESS',
                execution_message = ?
            WHERE id = ?
        """, (str(entry_order_id), fill_price, f"Order #{entry_order_id} placed on Kotak Neo", leg_id))
        cursor.execute("""
            UPDATE strategies
            SET order_status = 'ENTRY_PLACED'
            WHERE id = ?
        """, (strat_id,))
        conn.commit()

    # 4. Immediately Place Broker Stop-Loss Order (if enabled)
    sl_res = None
    sl_order_id = None
    sl_err = None

    if req.enable_sl:
        exit_action = "SELL" if is_buy else "BUY"
        sl_type = str(req.sl_order_type or "SL").upper()
        if sl_type not in ["SL", "SL-M"]:
            sl_type = "SL"

        tp = float(req.sl_trigger_price)
        limit_p = float(req.sl_limit_price or 0.0)
        if limit_p <= 0:
            if exit_action == "SELL":
                limit_p = max(0.05, round(round((tp * 0.98) / 0.05) * 0.05, 2))
            else:
                limit_p = round(round((tp * 1.02) / 0.05) * 0.05, 2)

        sl_payload = {
            "trading_symbol": symbol,
            "token": token,
            "action": exit_action,
            "quantity": quantity,
            "strike": req.strike,
            "option_type": req.option_type,
            "product": req.product or "MIS",
            "order_type": sl_type,
            "price": limit_p if sl_type == "SL" else 0.0,
            "trigger_price": tp,
            "exchange_segment": seg
        }

        logger.info(f"Submitting immediate broker Stop-Loss order for Strategy #{strat_id}: {symbol} ({exit_action} {quantity} @ TP {tp}, Limit {limit_p})...")
        sl_res = manager.place_order_leg(sl_payload, strategy_id=strat_id, is_exit=True)
        if sl_res.get("status") == "success":
            sl_order_id = sl_res.get("order_id")
            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    UPDATE strategy_legs
                    SET exit_order_id = ?
                    WHERE id = ?
                """, (str(sl_order_id), leg_id))
                cursor.execute("""
                    UPDATE strategies
                    SET order_status = 'ALL_PLACED'
                    WHERE id = ?
                """, (strat_id,))
                conn.commit()
            logger.info(f"✔ Immediate Stop-Loss Order #{sl_order_id} placed on Kotak Neo for Strategy #{strat_id}")
        else:
            sl_err = sl_res.get("message") or "Broker rejected SL order"
            logger.warning(f"Immediate SL order failed on Kotak: {sl_err}")
            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    UPDATE strategies
                    SET order_status = 'PARTIAL_PLACED'
                    WHERE id = ?
                """, (strat_id,))
                conn.commit()

    # 5. Offload fill price syncing to background task to respond instantly
    background_tasks.add_task(manager.sync_strategy_fill_prices, strat_id)
    market_engine.reload_active_strategies()

    msg = f"Naked {action_norm} order #{entry_order_id} placed successfully!"
    if sl_order_id:
        msg += f" Stop-Loss order #{sl_order_id} is active with broker."
    elif sl_err:
        msg += f" (Note: Broker SL placement returned: {sl_err})"

    return {
        "status": "success",
        "strategy_id": strat_id,
        "name": strat_name,
        "order_id": str(entry_order_id),
        "entry_order_id": str(entry_order_id),
        "exit_order_id": str(sl_order_id) if sl_order_id else None,
        "sl_order_id": str(sl_order_id) if sl_order_id else None,
        "sl_status": "PLACED" if sl_order_id else ("FAILED" if req.enable_sl else "DISABLED"),
        "sl_error": sl_err,
        "fill_price": fill_price,
        "quantity": quantity,
        "message": msg
    }

@app.post("/api/strategies")
def create_strategy(req: StrategyCreateRequest, background_tasks: BackgroundTasks, user: dict = Depends(get_current_user)):
    is_paper = bool(getattr(req, "is_paper", False))
    manager = None
    if not is_paper:
        manager = KotakNeoManager.get_instance(user["id"])
        if not manager.is_connected:
            raise HTTPException(status_code=403, detail="Cannot place orders: Kotak Neo is not logged in.")

    from backend.instrument_master import InstrumentMaster
    master = InstrumentMaster.get_instance()

    u = (getattr(req, "underlying", None) or "NIFTY").upper()
    is_sensex = (u == "SENSEX")
    default_exchange_seg = "bse_fo" if is_sensex else "nse_fo"
    default_spot = 80000.0 if is_sensex else 25100.0
    live_spot = market_engine.sensex_spot if is_sensex else market_engine.nifty_spot
    current_spot = live_spot or default_spot
    sl_target = req.sl_target_type or "INDEX"
    effective_sl_mode = "CANDLE" if sl_target == "STRATEGY_LTP" else (req.index_sl_mode or "LIVE")
    effective_candle_interval = req.candle_interval if effective_sl_mode == "CANDLE" else 0
    if effective_sl_mode == "CANDLE" and not effective_candle_interval:
        effective_candle_interval = 5

    # Stop-Loss Premature Trigger Safeguard: Prevent deploying with an Index SL that is already breached
    if sl_target == "INDEX":
        index_label = "SENSEX" if is_sensex else "Nifty"
        if req.index_sl_condition == "LESS_THAN_OR_EQUAL" and req.index_sl_price >= current_spot:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot deploy strategy: For '≤' condition, Stop-Loss price ({req.index_sl_price}) must be strictly below current {index_label} Spot ({current_spot}). It would trigger an immediate exit."
            )
        if req.index_sl_condition == "GREATER_THAN_OR_EQUAL" and req.index_sl_price <= current_spot:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot deploy strategy: For '≥' condition, Stop-Loss price ({req.index_sl_price}) must be strictly above current {index_label} Spot ({current_spot}). It would trigger an immediate exit."
            )

    # Auto-resolve tokens, symbols, and entry prices for all legs
    net_premium = 0.0
    legs_to_execute = []
    resolved_legs_info = []

    for leg in req.legs:
        # Resolve instrument metadata if token or symbol missing
        token = leg.token
        symbol = leg.trading_symbol
        seg = getattr(leg, "exchange_segment", None) or default_exchange_seg
        if not token or not symbol:
            inst = master.resolve_option(leg.strike, leg.option_type, req.expiry_code or leg.expiry, underlying=u)
            if inst:
                token = inst.token
                symbol = inst.trading_symbol
                leg.quantity = leg.quantity or inst.lot_size
                seg = inst.exchange_segment
            else:
                token = f"TOKEN_{int(leg.strike)}_{leg.option_type}"
                symbol = symbol or f"{u}{int(leg.strike)}{leg.option_type}"

        price = leg.entry_price or market_engine.get_option_price(symbol, leg.strike, leg.option_type, token)
        leg.entry_price = price
        if leg.action.upper().startswith("B"):
            net_premium -= price
        else:
            net_premium += price

        leg_ot = getattr(leg, "order_type", None) or req.order_type or "MKT"
        resolved_legs_info.append({
            "token": token,
            "symbol": symbol,
            "strike": leg.strike,
            "option_type": leg.option_type,
            "action": leg.action,
            "quantity": leg.quantity,
            "entry_price": leg.entry_price,
            "order_type": leg_ot,
            "exchange_segment": seg
        })

    # Compute Payoff Profile & Metrics
    payoff = master.compute_payoff_profile(resolved_legs_info, current_spot, underlying=u)
    final_max_profit = req.max_profit if req.max_profit is not None else payoff.get("max_profit")
    final_max_loss = req.max_loss if req.max_loss is not None else payoff.get("max_loss")
    final_be_low = req.breakeven_low if req.breakeven_low is not None else payoff.get("breakeven_low")
    final_be_high = req.breakeven_high if req.breakeven_high is not None else payoff.get("breakeven_high")
    final_rr = req.risk_reward or payoff.get("risk_reward")
    final_hedge = req.hedge_distance if req.hedge_distance is not None else (
        abs(resolved_legs_info[0]["strike"] - resolved_legs_info[1]["strike"]) if len(resolved_legs_info) >= 2 else (200.0 if is_sensex else 100.0)
    )

    strat_name = req.name.strip() if req.name and req.name.strip() else master.generate_strategy_name(req.strategy_type, resolved_legs_info, underlying=u)
    strat_sl_val = req.strategy_sl_value if req.strategy_sl_value is not None else req.index_sl_price

    # 1. Save strategy into database
    index_label = "SENSEX" if is_sensex else "NIFTY 50"
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO strategies 
            (user_id, name, strategy_type, index_symbol, index_sl_price, index_sl_condition, index_target_price, entry_index_price, net_premium,
             max_profit, max_loss, breakeven_low, breakeven_high, risk_reward, hedge_distance,
             index_sl_mode, candle_interval, sl_target_type, strategy_sl_value, is_paper)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user["id"], strat_name, req.strategy_type, index_label, req.index_sl_price, 
            req.index_sl_condition, req.index_target_price, current_spot, round(net_premium, 2),
            final_max_profit, final_max_loss, final_be_low, final_be_high, final_rr, final_hedge,
            effective_sl_mode, effective_candle_interval, sl_target, strat_sl_val,
            1 if is_paper else 0
        ))
        strat_id = cursor.lastrowid

        # 2. Save individual legs with real token, symbol, and exchange segment
        default_ot = (req.order_type or "MKT").strip().upper()
        if default_ot in ["M", "MARKET", "MKT"]:
            default_ot = "MKT"
        elif default_ot in ["L", "LIMIT"]:
            default_ot = "L"

        for item in resolved_legs_info:
            leg_seg = item.get("exchange_segment") or default_exchange_seg
            cursor.execute("""
                INSERT INTO strategy_legs 
                (strategy_id, instrument_token, trading_symbol, strike, option_type, action, quantity, entry_price, exchange_segment, is_paper)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                strat_id, item["token"], item["symbol"],
                item["strike"], item["option_type"], item["action"], item["quantity"], item["entry_price"], leg_seg,
                1 if is_paper else 0
            ))
            leg_id = cursor.lastrowid

            leg_ot = str(item.get("order_type") or default_ot).strip().upper()
            if leg_ot in ["M", "MARKET", "MKT"]:
                leg_ot = "MKT"
                exec_price = 0.0
            elif leg_ot in ["L", "LIMIT"]:
                leg_ot = "L"
                exec_price = float(item["entry_price"] or 0.0)
            else:
                leg_ot = "MKT"
                exec_price = 0.0

            legs_to_execute.append({
                "leg_id": leg_id,
                "trading_symbol": item["symbol"],
                "token": item["token"],
                "action": item["action"],
                "quantity": item["quantity"],
                "price": exec_price,
                "order_type": leg_ot,
                "exchange_segment": leg_seg,
                "product": "NRML"
            })
        conn.commit()

    # 3. Handle Paper Trading vs Live Execution
    if is_paper:
        ts_now = int(time.time() * 1000)
        exec_results = []
        with get_db() as conn:
            cursor = conn.cursor()
            for idx, item in enumerate(resolved_legs_info):
                leg_id = legs_to_execute[idx]["leg_id"]
                sim_order_id = f"PAPER_{strat_id}_{idx+1}_{ts_now}"
                fill_price = float(item["entry_price"] or 0.0)
                cursor.execute("""
                    UPDATE strategy_legs
                    SET order_id = ?, entry_price = ?, status = 'OPEN', execution_status = 'SUCCESS',
                        execution_message = 'Simulated Paper Order'
                    WHERE id = ?
                """, (sim_order_id, fill_price, leg_id))
                exec_results.append({
                    "leg_id": leg_id,
                    "order_id": sim_order_id,
                    "status": "success",
                    "message": "Simulated Paper Order",
                    "action": item["action"],
                    "trading_symbol": item["symbol"],
                    "quantity": item["quantity"],
                    "price": fill_price
                })
            cursor.execute("UPDATE strategies SET order_status = 'ALL_PLACED' WHERE id = ?", (strat_id,))
            conn.commit()

        market_engine.reload_active_strategies()
        logger.info(f"✔ [PAPER] Strategy #{strat_id} ({strat_name}) simulated deployment complete with {len(exec_results)} legs.")

        return {
            "status": "success",
            "order_status": "ALL_PLACED",
            "strategy_id": strat_id,
            "name": strat_name,
            "entry_index_price": current_spot,
            "index_sl_price": req.index_sl_price,
            "execution": exec_results,
            "is_paper": True,
            "message": f"[PAPER] Strategy '{strat_name}' deployed successfully in simulation! Zero broker orders sent."
        }

    # Execute live order on Kotak Neo API with BUY legs placed first
    try:
        exec_results = manager.execute_multi_leg_strategy(legs_to_execute, is_exit=False, strategy_id=strat_id)
    except Exception as e:
        logger.error(f"Error executing strategy legs: {e}")
        raise HTTPException(status_code=400, detail=f"Failed to place orders: {e}")

    # Determine execution summary
    all_success = all(r.get("status") == "success" for r in exec_results) if exec_results else False
    any_success = any(r.get("status") == "success" for r in exec_results) if exec_results else False
    order_status_summary = "ALL_PLACED" if all_success else ("PARTIAL_PLACED" if any_success else "ALL_REJECTED")

    # 4. If orders were placed, immediately sync executed fill prices from Kotak Neo API in background
    if any_success:
        background_tasks.add_task(manager.sync_strategy_fill_prices, strat_id)

    # 5. Reload active strategies into memory for sub-millisecond live tick monitoring
    market_engine.reload_active_strategies()

    first_err = ""
    for r in exec_results:
        if r.get("status") != "success":
            first_err = r.get("message") or ""
            break

    msg = "Strategy deployed and broker orders placed!" if all_success else (
        f"Some orders were rejected by Kotak RMS: {first_err}" if any_success else f"Orders rejected by Kotak: {first_err or 'Check order logs'}"
    )

    return {
        "status": "success" if any_success else "warning",
        "order_status": order_status_summary,
        "strategy_id": strat_id,
        "name": req.name,
        "entry_index_price": current_spot,
        "index_sl_price": req.index_sl_price,
        "execution": exec_results,
        "message": msg
    }

@app.post("/api/strategies/{strategy_id}/sync")
def sync_strategy(strategy_id: int, user: dict = Depends(get_current_user)):
    """Fetches real-time executed fill prices from Kotak Neo API and recalculates payoff profile"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT is_paper FROM strategies WHERE id = ? AND user_id = ?", (strategy_id, user["id"]))
        strat = cursor.fetchone()
        if strat and strat["is_paper"]:
            return {"status": "success", "message": "Paper strategy synchronized with live market data."}

    manager = KotakNeoManager.get_instance(user["id"])
    if not manager.is_connected:
        raise HTTPException(status_code=403, detail="Kotak Neo login required")

    res = manager.sync_strategy_fill_prices(strategy_id)
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("message", "Sync failed"))
    return res

@app.put("/api/strategies/{strategy_id}/sl")
def update_strategy_sl(strategy_id: int, req: StrategyUpdateSLRequest, user: dict = Depends(get_current_user)):
    """Dynamically updates the Stop Loss target type, price, condition, SL trigger mode, and candle timeframe for an active strategy"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, name, status, index_sl_price, index_sl_condition, index_sl_mode, candle_interval,
                   sl_target_type, strategy_sl_value
            FROM strategies WHERE id = ? AND user_id = ?
        """, (strategy_id, user["id"]))
        strat = cursor.fetchone()
        if not strat:
            raise HTTPException(status_code=404, detail="Strategy not found")
        if strat["status"] != "ACTIVE":
            raise HTTPException(status_code=400, detail="Cannot update SL for a non-active strategy")

        strat_dict = dict(strat)
        new_target = req.sl_target_type or strat_dict.get("sl_target_type") or "INDEX"
        new_cond = req.index_sl_condition or strat_dict["index_sl_condition"]
        new_mode = "CANDLE" if new_target == "STRATEGY_LTP" else (req.index_sl_mode or strat_dict.get("index_sl_mode") or "LIVE")
        new_interval = req.candle_interval if new_mode == "CANDLE" else 0
        if new_mode == "CANDLE" and not new_interval:
            new_interval = strat_dict.get("candle_interval") or 5

        new_idx_sl = req.index_sl_price if req.index_sl_price is not None else strat_dict["index_sl_price"]
        new_strat_sl_val = req.strategy_sl_value if req.strategy_sl_value is not None else strat_dict.get("strategy_sl_value")
        if new_target == "STRATEGY_LTP" and new_strat_sl_val is None:
            new_strat_sl_val = new_idx_sl

        cursor.execute("""
            UPDATE strategies
            SET index_sl_price = ?, index_sl_condition = ?, index_sl_mode = ?, candle_interval = ?,
                sl_target_type = ?, strategy_sl_value = ?
            WHERE id = ?
        """, (new_idx_sl, new_cond, new_mode, new_interval, new_target, new_strat_sl_val, strategy_id))

        cursor.execute("""
            INSERT INTO activity_logs (user_id, strategy_id, log_level, message, details)
            VALUES (?, ?, 'INFO', ?, ?)
        """, (
            user["id"],
            strategy_id,
            f"SL settings updated for strategy #{strategy_id} ({strat_dict['name']})",
            json.dumps({
                "sl_target_type": new_target,
                "strategy_sl_value": new_strat_sl_val,
                "index_sl_price": new_idx_sl,
                "index_sl_condition": new_cond,
                "index_sl_mode": new_mode,
                "candle_interval": new_interval
            })
        ))
        conn.commit()

    # Immediately reload in-memory cache and reinitialize candle state if needed
    market_engine.reload_active_strategies()
    logger.info(f"Updated SL settings for strategy #{strategy_id}: Target={new_target}, StratSL={new_strat_sl_val}, IdxSL={new_idx_sl}, mode={new_mode}, interval={new_interval}m")

    return {
        "status": "success",
        "message": f"Stop loss settings updated for {strat_dict['name']}",
        "strategy_id": strategy_id,
        "sl_target_type": new_target,
        "strategy_sl_value": new_strat_sl_val,
        "index_sl_price": new_idx_sl,
        "index_sl_condition": new_cond,
        "index_sl_mode": new_mode,
        "candle_interval": new_interval
    }

@app.post("/api/strategies/{strategy_id}/close")
def emergency_close_strategy(strategy_id: int, user: dict = Depends(get_current_user)):
    """Manually square off an active strategy immediately on Kotak Neo (or in Paper simulation)"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM strategies WHERE id = ? AND user_id = ?", (strategy_id, user["id"]))
        strat = cursor.fetchone()
        if not strat:
            raise HTTPException(status_code=404, detail="Strategy not found")
        if strat["status"] != "ACTIVE":
            raise HTTPException(status_code=400, detail="Strategy is not active")

        cursor.execute("SELECT * FROM strategy_legs WHERE strategy_id = ?", (strategy_id,))
        legs = [dict(leg) for leg in cursor.fetchall()]

    is_paper = bool(strat["is_paper"]) if "is_paper" in strat.keys() else False

    if is_paper:
        # Paper simulation square-off: calculate simulated exit prices and realized PnL
        now_iso = datetime.now().isoformat()
        total_realized_pnl = 0.0
        ts_now = int(time.time() * 1000)
        results = []

        with get_db() as conn:
            cursor = conn.cursor()
            for idx, leg in enumerate(legs):
                sym = leg.get("trading_symbol") or ""
                token_val = str(leg.get("instrument_token") or "").strip()
                cur_p = market_engine.get_option_price(sym, leg.get("strike", 0), leg.get("option_type", ""), token_val)
                en_p = float(leg.get("entry_price") or 0.0)
                if cur_p <= 0:
                    cur_p = en_p
                qty = abs(int(leg.get("quantity") or 0))
                is_buy = str(leg.get("action") or "").upper().startswith("B")
                leg_pnl = (cur_p - en_p) * qty if is_buy else (en_p - cur_p) * qty
                total_realized_pnl += leg_pnl

                exit_oid = f"PAPER_EXIT_{strategy_id}_{idx+1}_{ts_now}"
                cursor.execute("""
                    UPDATE strategy_legs
                    SET exit_price = ?, status = 'CLOSED', exit_order_id = ?, exit_executed_at = ?
                    WHERE id = ?
                """, (cur_p, exit_oid, now_iso, leg["id"]))
                results.append({
                    "leg_id": leg["id"],
                    "trading_symbol": sym,
                    "action": "SELL" if is_buy else "BUY",
                    "quantity": qty,
                    "exit_price": cur_p,
                    "status": "success",
                    "order_id": exit_oid
                })

            cursor.execute("""
                UPDATE strategies
                SET status = 'CLOSED', closed_at = ?, close_reason = 'Manual Square-Off',
                    realized_pnl = ?, order_status = 'EXIT_PLACED'
                WHERE id = ?
            """, (now_iso, round(total_realized_pnl, 2), strategy_id))
            conn.commit()

        market_engine.reload_active_strategies()
        logger.info(f"✔ [PAPER] Strategy #{strategy_id} squared off in simulation. Realized PnL: ₹{total_realized_pnl:.2f}")

        return {
            "status": "success",
            "message": f"[PAPER] Strategy #{strategy_id} squared off in simulation! Total Realized P&L: ₹{total_realized_pnl:.2f}",
            "is_paper": True,
            "results": results
        }

    # For Live Trades: Require Kotak Neo Connection
    manager = KotakNeoManager.get_instance(user["id"])
    if not manager.is_connected:
        raise HTTPException(status_code=403, detail="Kotak Neo login required")

    # If any leg has an existing pending broker SL order, cancel it first to prevent double execution
    for leg in legs:
        if leg.get("exit_order_id"):
            try:
                manager.cancel_order(str(leg["exit_order_id"]))
            except Exception as ce:
                logger.warning(f"Could not cancel pending SL order #{leg['exit_order_id']}: {ce}")

    # Square off by reversing actions (BUY legs become SELL, SELL legs become BUY)
    # Manual square off MUST execute as MARKET (MKT) orders for guaranteed immediate fill
    exit_legs = []
    for leg in legs:
        exit_action = "BUY" if str(leg["action"]).upper().startswith("S") else "SELL"
        token_val = str(leg["instrument_token"] or "").strip()
        sym = leg.get("trading_symbol") or ""
        seg = leg.get("exchange_segment")
        if not seg or (str(seg).lower() == "nse_fo" and "SENSEX" in sym.upper()):
            seg = "bse_fo" if "SENSEX" in sym.upper() else "nse_fo"

        exit_legs.append({
            "leg_id": leg["id"],
            "trading_symbol": sym,
            "token": token_val,
            "action": exit_action,
            "quantity": leg["quantity"],
            "price": 0.0,
            "entry_price": leg["entry_price"] or 0.0,
            "order_type": "MKT",
            "product": "NRML",
            "exchange_segment": seg
        })

    # Execute square-off with BUY (cover shorts) first
    results = manager.execute_multi_leg_strategy(exit_legs, is_exit=True, strategy_id=strategy_id)

    any_success = any(r.get("status") == "success" for r in results)
    all_success = all(r.get("status") == "success" for r in results)

    # Mark as CLOSED in database and record exit prices & realized PnL
    now_iso = datetime.now().isoformat()
    total_realized_pnl = 0.0
    with get_db() as conn:
        cursor = conn.cursor()
        if any_success:
            for leg in legs:
                token_val = str(leg["instrument_token"] or "").strip()
                cur_p = market_engine.get_option_price(leg["trading_symbol"], leg["strike"], leg["option_type"], token_val)
                en_p = float(leg["entry_price"] or 0.0)
                qty = abs(int(leg["quantity"] or 0))
                is_buy = str(leg["action"] or "").upper().startswith("B")
                if cur_p > 0 and en_p > 0:
                    total_realized_pnl += ((cur_p - en_p) * qty if is_buy else (en_p - cur_p) * qty)
                cursor.execute("""
                    UPDATE strategy_legs 
                    SET exit_price = ?, status = 'CLOSED' 
                    WHERE id = ?
                """, (cur_p, leg["id"]))

            if all_success:
                cursor.execute("""
                    UPDATE strategies 
                    SET status = 'CLOSED', closed_at = ?, close_reason = 'Manual Square-Off', realized_pnl = ?, order_status = 'EXIT_PLACED' 
                    WHERE id = ?
                """, (now_iso, round(total_realized_pnl, 2), strategy_id))
            else:
                cursor.execute("""
                    UPDATE strategies 
                    SET close_reason = 'Partial Square-Off', realized_pnl = ?, order_status = 'PARTIAL_EXIT' 
                    WHERE id = ?
                """, (round(total_realized_pnl, 2), strategy_id))
        else:
            cursor.execute("""
                UPDATE strategies 
                SET order_status = 'EXIT_REJECTED' 
                WHERE id = ?
            """, (strategy_id,))
        conn.commit()

    try:
        manager.sync_strategy_fill_prices(strategy_id)
    except Exception as e:
        logger.warning(f"Could not immediately sync exit fill prices: {e}")

    market_engine.reload_active_strategies()

    if not any_success:
        first_err = results[0].get("message") if len(results) > 0 else "Broker rejected exit order"
        raise HTTPException(status_code=400, detail=f"Square-off failed on Kotak: {first_err}")

    return {
        "status": "success",
        "message": "Strategy squared off successfully on Kotak Neo" if all_success else "Partial square-off executed on Kotak",
        "results": results
    }

@app.delete("/api/strategies/{strategy_id}")
def delete_strategy(strategy_id: int, user: dict = Depends(get_current_user)):
    """
    Permanently deletes a strategy and its legs from the database and active memory.
    Used for failed/stuck strategies or manual clearance.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM strategies WHERE id = ? AND user_id = ?", (strategy_id, user["id"]))
        strat = cursor.fetchone()
        if not strat:
            raise HTTPException(status_code=404, detail="Strategy not found")
        
        strat_name = strat["name"]
        cursor.execute("DELETE FROM strategy_legs WHERE strategy_id = ?", (strategy_id,))
        cursor.execute("DELETE FROM strategies WHERE id = ? AND user_id = ?", (strategy_id, user["id"]))
        
        cursor.execute("""
            INSERT INTO activity_logs (user_id, strategy_id, log_level, message, details)
            VALUES (?, ?, 'WARNING', ?, ?)
        """, (
            user["id"],
            strategy_id,
            f"Strategy #{strategy_id} ('{strat_name}') permanently deleted.",
            json.dumps({"deleted_at": datetime.now().isoformat(), "strategy_id": strategy_id, "name": strat_name})
        ))
        conn.commit()

    # Remove from active engine memory if currently active
    market_engine.active_strategies.pop(strategy_id, None)
    market_engine.reload_active_strategies()
    logger.info(f"Strategy #{strategy_id} permanently deleted by user {user['id']}")

    return {
        "status": "success",
        "message": f"Strategy #{strategy_id} ('{strat_name}') deleted successfully."
    }

# --- System Health & Live Resources Endpoint ---

@app.get("/api/system/health")
def get_server_health(user: dict = Depends(get_current_user)):
    """Returns live server resource metrics (CPU, RAM, Disk, Process, Uptime, IST time)"""
    from backend.system_monitor import get_system_health
    return get_system_health(ws_clients_count=len(market_engine.active_connections))

@app.post("/api/system/restart-service")
async def restart_service(user: dict = Depends(get_current_user)):
    """Restarts the neotrader systemd service on Linux host"""
    import subprocess
    import platform
    logger.warning(f"User '{user['username']}' requested service restart")

    async def _do_restart():
        await asyncio.sleep(0.8)
        try:
            if platform.system() == "Linux":
                subprocess.Popen(["sudo", "systemctl", "restart", "neotrader.service"])
            else:
                logger.info("Restart service requested in dev environment.")
        except Exception as e:
            logger.error(f"Failed to restart service: {e}")

    asyncio.create_task(_do_restart())
    return {
        "status": "success",
        "action": "RESTART_SERVICE",
        "message": "Service restart initiated. The system will reconnect in a few seconds."
    }

@app.post("/api/system/reboot")
async def reboot_server(user: dict = Depends(get_current_user)):
    """Reboots the entire virtual machine host"""
    import subprocess
    import platform
    logger.critical(f"User '{user['username']}' requested complete server reboot")

    async def _do_reboot():
        await asyncio.sleep(0.8)
        try:
            if platform.system() == "Linux":
                subprocess.Popen(["sudo", "reboot"])
            else:
                logger.info("Server reboot requested in dev environment.")
        except Exception as e:
            logger.error(f"Failed to trigger reboot: {e}")

    asyncio.create_task(_do_reboot())
    return {
        "status": "success",
        "action": "REBOOT_SERVER",
        "message": "Server reboot initiated. The VM will reboot and reconnect in about 30–45 seconds."
    }


# --- WebSocket Endpoint for Live Streaming to Front-end ---

@app.websocket("/ws/market")
async def websocket_market_feed(websocket: WebSocket, token: Optional[str] = Query(None)):
    # Validate session token if provided
    if token:
        user = verify_ws_token(token)
        if not user:
            await websocket.close(code=4001, reason="Invalid or expired session")
            return

    await market_engine.connect_client(websocket)
    try:
        while True:
            raw_msg = await websocket.receive_text()
            if raw_msg:
                try:
                    parsed = json.loads(raw_msg)
                    msg_type = parsed.get("type")
                    if msg_type in ["WATCH_LEGS", "SUBSCRIBE_LEGS"]:
                        legs_list = parsed.get("legs") or []
                        market_engine.set_client_watch_legs(websocket, legs_list)
                except Exception as parse_err:
                    logger.debug(f"WS client message parse error: {parse_err}")
    except WebSocketDisconnect:
        market_engine.disconnect_client(websocket)
    except Exception:
        market_engine.disconnect_client(websocket)

# Serve Frontend static assets with SPA fallback
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
if FRONTEND_DIST.exists():
    from starlette.responses import FileResponse
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
    async def serve_spa(full_path: str):
        if full_path.startswith("api") or full_path.startswith("ws"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        file_path = FRONTEND_DIST / full_path
        if file_path.is_file():
            return FileResponse(file_path)
        index_file = FRONTEND_DIST / "index.html"
        if index_file.exists():
            return FileResponse(
                index_file,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0"
                }
            )
        raise HTTPException(status_code=404, detail="Index file not found")
