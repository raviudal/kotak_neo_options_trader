import sqlite3
import json
from datetime import datetime
from backend.config import DB_PATH

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # Enable WAL mode for high performance and low lock contention
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn

def init_db():
    with get_db() as conn:
        cursor = conn.cursor()
        
        # 1. Users table (Username, Password, Google Authenticator Secret, Active Session)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            hashed_password TEXT NOT NULL,
            totp_secret TEXT NOT NULL,
            totp_enabled INTEGER DEFAULT 1,
            active_session_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        
        # Ensure active_session_id column exists if table was created previously
        try:
            cursor.execute("ALTER TABLE users ADD COLUMN active_session_id TEXT;")
        except Exception:
            pass  # Already exists
        
        # 2. Kotak Neo Credentials & Session
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS kotak_config (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            consumer_key TEXT,
            consumer_secret TEXT,
            mobile_number TEXT,
            ucc TEXT,
            mpin TEXT,
            totp_secret TEXT,
            environment TEXT DEFAULT 'prod',
            is_connected INTEGER DEFAULT 0,
            last_login_at TIMESTAMP,
            access_token TEXT,
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        """)
        # Ensure zero session tokens exist on disk (strict RAM-only security)
        cursor.execute("UPDATE kotak_config SET access_token = NULL, neo_fin_key = NULL, is_connected = 0;")
        
        # 3. Option Strategies & Index-based SL
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS strategies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            strategy_type TEXT NOT NULL,
            status TEXT DEFAULT 'ACTIVE',
            index_symbol TEXT DEFAULT 'NIFTY 50',
            entry_index_price REAL,
            index_sl_price REAL NOT NULL,
            index_sl_condition TEXT NOT NULL,
            index_target_price REAL,
            total_lots INTEGER DEFAULT 1,
            net_premium REAL DEFAULT 0,
            realized_pnl REAL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            closed_at TIMESTAMP,
            close_reason TEXT,
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        """)
        
        # 4. Individual Strategy Legs
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS strategy_legs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id INTEGER NOT NULL,
            instrument_token TEXT NOT NULL,
            trading_symbol TEXT NOT NULL,
            strike REAL NOT NULL,
            option_type TEXT NOT NULL,
            action TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            entry_price REAL DEFAULT 0,
            exit_price REAL,
            order_id TEXT,
            status TEXT DEFAULT 'OPEN',
            FOREIGN KEY (strategy_id) REFERENCES strategies (id)
        );
        """)
        
        # 5. Activity and Audit Logs
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            strategy_id INTEGER,
            log_level TEXT DEFAULT 'INFO',
            message TEXT NOT NULL,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # 6. SEBI-Mandated Order Audit Logs (records every sent payload and broker response)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS order_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            strategy_id INTEGER,
            timestamp TEXT NOT NULL,
            trading_symbol TEXT NOT NULL,
            exchange_segment TEXT NOT NULL,
            transaction_type TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            price REAL NOT NULL,
            trigger_price REAL DEFAULT 0,
            order_type TEXT NOT NULL,
            product TEXT NOT NULL,
            tag TEXT,
            token TEXT,
            is_amo TEXT DEFAULT 'NO',
            sent_payload TEXT NOT NULL,
            received_response TEXT NOT NULL,
            http_status INTEGER,
            latency_ms INTEGER,
            status TEXT NOT NULL,
            order_id TEXT,
            error_message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # 7. Straddle Algo 1-Minute Candles Store (records live CE+PE OHLCV bars forward in time)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS straddle_candles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            underlying TEXT NOT NULL,
            expiry_code TEXT NOT NULL,
            strike REAL NOT NULL,
            candle_ts INTEGER NOT NULL,
            candle_date TEXT NOT NULL,
            ce_open REAL,
            ce_high REAL,
            ce_low REAL,
            ce_close REAL,
            ce_vol INTEGER DEFAULT 0,
            pe_open REAL,
            pe_high REAL,
            pe_low REAL,
            pe_close REAL,
            pe_vol INTEGER DEFAULT 0,
            straddle_open REAL NOT NULL,
            straddle_high REAL NOT NULL,
            straddle_low REAL NOT NULL,
            straddle_close REAL NOT NULL,
            straddle_vol INTEGER DEFAULT 0,
            spot_open REAL DEFAULT 0,
            spot_close REAL DEFAULT 0,
            source TEXT DEFAULT 'LIVE_RECORDER',
            UNIQUE(underlying, expiry_code, strike, candle_ts)
        );
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_straddle_candles_lookup
        ON straddle_candles (underlying, expiry_code, strike, candle_date, candle_ts);
        """)

        # 8. Straddle Algo Engine Config (Independent state per NIFTY and SENSEX)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS straddle_algo_config (
            underlying TEXT PRIMARY KEY,
            is_running INTEGER DEFAULT 0,
            exec_mode TEXT DEFAULT 'AUTO',
            lots INTEGER DEFAULT 1,
            expiry_code TEXT DEFAULT '',
            position_status TEXT DEFAULT 'FLAT',
            below_vwap_streak INTEGER DEFAULT 0,
            above_vwap_streak INTEGER DEFAULT 0,
            last_eval_candle_ts INTEGER DEFAULT 0,
            started_at TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        for sym in ("NIFTY", "SENSEX"):
            cursor.execute("""
                INSERT OR IGNORE INTO straddle_algo_config (underlying, is_running, exec_mode, lots, position_status)
                VALUES (?, 0, 'AUTO', 1, 'FLAT')
            """, (sym,))

        # 9. Straddle Algo Paper Trades Ledger
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS straddle_algo_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            underlying TEXT NOT NULL,
            expiry_code TEXT NOT NULL,
            strike REAL NOT NULL,
            ce_symbol TEXT NOT NULL,
            pe_symbol TEXT NOT NULL,
            side TEXT DEFAULT 'SELL',
            mode TEXT NOT NULL,
            lots INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            entry_ts INTEGER NOT NULL,
            entry_time_ist TEXT NOT NULL,
            entry_ce_price REAL NOT NULL,
            entry_pe_price REAL NOT NULL,
            entry_straddle_price REAL NOT NULL,
            entry_vwap REAL DEFAULT 0,
            entry_reason TEXT,
            exit_ts INTEGER,
            exit_time_ist TEXT,
            exit_ce_price REAL,
            exit_pe_price REAL,
            exit_straddle_price REAL,
            exit_vwap REAL,
            exit_reason TEXT,
            realized_pnl REAL DEFAULT 0,
            status TEXT DEFAULT 'OPEN',
            is_paper INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # 10. Straddle Algo 1-Min Candle Evaluation & Activity Logs
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS straddle_algo_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            underlying TEXT NOT NULL,
            candle_ts INTEGER NOT NULL,
            candle_time_ist TEXT NOT NULL,
            candle_date TEXT NOT NULL,
            strike REAL NOT NULL,
            straddle_open REAL NOT NULL,
            straddle_high REAL NOT NULL,
            straddle_low REAL NOT NULL,
            straddle_close REAL NOT NULL,
            curr_day_vwap REAL NOT NULL,
            position_before TEXT NOT NULL,
            position_after TEXT NOT NULL,
            below_streak INTEGER DEFAULT 0,
            above_streak INTEGER DEFAULT 0,
            decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            is_paper INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(underlying, candle_ts)
        );
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_straddle_algo_logs_lookup
        ON straddle_algo_logs (underlying, id DESC);
        """)

        # 11. SEBI Algo Order Audit Log (Mandatory Audit Trail per SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS algo_order_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            timestamp_epoch REAL NOT NULL,
            algo_id TEXT NOT NULL,
            execution_mode TEXT NOT NULL,
            trigger_type TEXT NOT NULL,
            underlying TEXT NOT NULL,
            trade_id INTEGER,
            trading_symbol TEXT NOT NULL,
            exchange_segment TEXT NOT NULL,
            token TEXT NOT NULL,
            transaction_type TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            lots INTEGER NOT NULL,
            product TEXT NOT NULL,
            order_type TEXT NOT NULL,
            client_order_tag TEXT,
            broker_order_id TEXT,
            order_status TEXT NOT NULL,
            fill_price REAL DEFAULT 0,
            signal_reason TEXT NOT NULL,
            strategy_params_json TEXT NOT NULL,
            client_static_ip TEXT,
            user_id INTEGER DEFAULT 1,
            broker_response_json TEXT,
            latency_ms INTEGER DEFAULT 0
        );
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_algo_audit_lookup
        ON algo_order_audit_log (id DESC);
        """)

        # 12. 9:20 ATM Straddle Algo Config & Trades (20% SL, 1x Re-Entry, 15:20 Exit)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS straddle_920_config (
            underlying TEXT PRIMARY KEY,
            is_running INTEGER DEFAULT 1,
            trade_mode TEXT DEFAULT 'PAPER',
            lots INTEGER DEFAULT 1,
            position_status TEXT DEFAULT 'FLAT',
            reentry_count INTEGER DEFAULT 0,
            entry_price REAL DEFAULT 0,
            sl_price REAL DEFAULT 0,
            atm_strike REAL DEFAULT 0,
            expiry_code TEXT DEFAULT '',
            last_date TEXT DEFAULT '',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        for sym in ("NIFTY", "SENSEX"):
            cursor.execute("""
                INSERT OR IGNORE INTO straddle_920_config (underlying, is_running, trade_mode, lots, position_status)
                VALUES (?, 1, 'PAPER', 1, 'FLAT')
            """, (sym,))

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS straddle_920_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            underlying TEXT NOT NULL,
            expiry_code TEXT NOT NULL,
            strike REAL NOT NULL,
            ce_symbol TEXT NOT NULL,
            pe_symbol TEXT NOT NULL,
            side TEXT DEFAULT 'SELL',
            trade_mode TEXT DEFAULT 'PAPER',
            lots INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            entry_ts INTEGER NOT NULL,
            entry_time_ist TEXT NOT NULL,
            entry_ce_price REAL NOT NULL,
            entry_pe_price REAL NOT NULL,
            entry_straddle_price REAL NOT NULL,
            sl_price REAL DEFAULT 0,
            entry_reason TEXT,
            exit_ts INTEGER,
            exit_time_ist TEXT,
            exit_ce_price REAL,
            exit_pe_price REAL,
            exit_straddle_price REAL,
            exit_reason TEXT,
            realized_pnl REAL DEFAULT 0,
            status TEXT DEFAULT 'OPEN',
            is_reentry INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS straddle_920_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            underlying TEXT NOT NULL,
            event_ts INTEGER NOT NULL,
            event_time_ist TEXT NOT NULL,
            event_date TEXT NOT NULL,
            strike REAL NOT NULL,
            straddle_price REAL NOT NULL,
            sl_price REAL DEFAULT 0,
            position_before TEXT NOT NULL,
            position_after TEXT NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            trade_mode TEXT DEFAULT 'PAPER',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # 13. CE / PE Individual Scalping Positions (Buy / Add Qty / Partial Sell / Exit / SL)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS scalp_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            underlying TEXT NOT NULL,
            option_type TEXT NOT NULL,
            expiry_code TEXT NOT NULL,
            strike REAL NOT NULL,
            trading_symbol TEXT NOT NULL,
            exchange_segment TEXT NOT NULL,
            token TEXT NOT NULL,
            trade_mode TEXT DEFAULT 'PAPER',
            lots INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            avg_entry_price REAL NOT NULL,
            sl_price REAL DEFAULT 0,
            realized_pnl REAL DEFAULT 0,
            status TEXT DEFAULT 'OPEN',
            entry_ts INTEGER NOT NULL,
            exit_ts INTEGER,
            exit_price REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Strategy and leg columns migrations
        for alter_sql in [
            "ALTER TABLE strategy_legs ADD COLUMN execution_status TEXT DEFAULT 'PENDING';",
            "ALTER TABLE strategy_legs ADD COLUMN execution_message TEXT;",
            "ALTER TABLE strategy_legs ADD COLUMN executed_at TIMESTAMP;",
            "ALTER TABLE strategy_legs ADD COLUMN exit_order_id TEXT;",
            "ALTER TABLE strategy_legs ADD COLUMN exit_executed_at TIMESTAMP;",
            "ALTER TABLE strategy_legs ADD COLUMN exchange_segment TEXT DEFAULT 'nse_fo';",
            "ALTER TABLE strategies ADD COLUMN order_status TEXT DEFAULT 'PENDING';",
            "ALTER TABLE strategies ADD COLUMN max_profit REAL;",
            "ALTER TABLE strategies ADD COLUMN max_loss REAL;",
            "ALTER TABLE strategies ADD COLUMN breakeven_low REAL;",
            "ALTER TABLE strategies ADD COLUMN breakeven_high REAL;",
            "ALTER TABLE strategies ADD COLUMN risk_reward TEXT;",
            "ALTER TABLE strategies ADD COLUMN hedge_distance REAL;",
            "ALTER TABLE strategies ADD COLUMN index_sl_mode TEXT DEFAULT 'LIVE';",
            "ALTER TABLE strategies ADD COLUMN candle_interval INTEGER DEFAULT 0;",
            "ALTER TABLE strategies ADD COLUMN sl_target_type TEXT DEFAULT 'INDEX';",
            "ALTER TABLE strategies ADD COLUMN strategy_sl_value REAL;",
            "ALTER TABLE strategies ADD COLUMN is_paper INTEGER DEFAULT 0;",
            "ALTER TABLE strategy_legs ADD COLUMN is_paper INTEGER DEFAULT 0;",
            "ALTER TABLE kotak_config ADD COLUMN client_name TEXT;",
            "ALTER TABLE straddle_algo_config ADD COLUMN trade_mode TEXT DEFAULT 'PAPER';",
            "ALTER TABLE straddle_algo_config ADD COLUMN algo_id TEXT DEFAULT 'SEBI_STRADDLE_VWAP_V1';",
            "ALTER TABLE straddle_algo_config ADD COLUMN strike_offset INTEGER DEFAULT 0;",
            "ALTER TABLE straddle_algo_trades ADD COLUMN ce_strike REAL;",
            "ALTER TABLE straddle_algo_trades ADD COLUMN pe_strike REAL;",
            "ALTER TABLE straddle_algo_trades ADD COLUMN trade_mode TEXT DEFAULT 'PAPER';",
            "ALTER TABLE straddle_algo_trades ADD COLUMN algo_id TEXT DEFAULT 'SEBI_STRADDLE_VWAP_V1';",
            "ALTER TABLE straddle_algo_trades ADD COLUMN ce_entry_order_id TEXT;",
            "ALTER TABLE straddle_algo_trades ADD COLUMN pe_entry_order_id TEXT;",
            "ALTER TABLE straddle_algo_trades ADD COLUMN ce_exit_order_id TEXT;",
            "ALTER TABLE straddle_algo_trades ADD COLUMN pe_exit_order_id TEXT;"
        ]:
            try:
                cursor.execute(alter_sql)
            except Exception:
                pass  # Already exists

        # Historical backfill: Map recorded order IDs from order_logs to strategy_legs
        try:
            cursor.execute("""
                UPDATE strategy_legs
                SET order_id = (
                    SELECT ol.order_id FROM order_logs ol
                    WHERE ol.strategy_id = strategy_legs.strategy_id
                      AND ol.trading_symbol = strategy_legs.trading_symbol
                      AND ol.transaction_type = SUBSTR(strategy_legs.action, 1, 1)
                      AND ol.status = 'SUCCESS'
                    ORDER BY ol.id ASC LIMIT 1
                ),
                execution_status = 'SUCCESS',
                execution_message = 'Executed on Kotak Neo'
                WHERE order_id IS NULL AND EXISTS (
                    SELECT 1 FROM order_logs ol
                    WHERE ol.strategy_id = strategy_legs.strategy_id
                      AND ol.trading_symbol = strategy_legs.trading_symbol
                      AND ol.transaction_type = SUBSTR(strategy_legs.action, 1, 1)
                      AND ol.status = 'SUCCESS'
                );
            """)
            cursor.execute("""
                UPDATE strategy_legs
                SET exit_order_id = (
                    SELECT ol.order_id FROM order_logs ol
                    WHERE ol.strategy_id = strategy_legs.strategy_id
                      AND ol.trading_symbol = strategy_legs.trading_symbol
                      AND ol.transaction_type != SUBSTR(strategy_legs.action, 1, 1)
                      AND ol.status = 'SUCCESS'
                    ORDER BY ol.id DESC LIMIT 1
                )
                WHERE exit_order_id IS NULL AND EXISTS (
                    SELECT 1 FROM order_logs ol
                    WHERE ol.strategy_id = strategy_legs.strategy_id
                      AND ol.trading_symbol = strategy_legs.trading_symbol
                      AND ol.transaction_type != SUBSTR(strategy_legs.action, 1, 1)
                      AND ol.status = 'SUCCESS'
                );
            """)

            # Backfill exit_price from order_logs where price > 0
            cursor.execute("""
                UPDATE strategy_legs
                SET exit_price = (
                    SELECT ol.price FROM order_logs ol
                    WHERE ol.strategy_id = strategy_legs.strategy_id
                      AND ol.trading_symbol = strategy_legs.trading_symbol
                      AND ol.transaction_type != SUBSTR(strategy_legs.action, 1, 1)
                      AND ol.price > 0
                    ORDER BY ol.id DESC LIMIT 1
                )
                WHERE (exit_price IS NULL OR exit_price = 0) AND EXISTS (
                    SELECT 1 FROM order_logs ol
                    WHERE ol.strategy_id = strategy_legs.strategy_id
                      AND ol.trading_symbol = strategy_legs.trading_symbol
                      AND ol.transaction_type != SUBSTR(strategy_legs.action, 1, 1)
                      AND ol.price > 0
                );
            """)

            # Compute realized_pnl for all closed/triggered strategies that have exit prices
            cursor.execute("""
                UPDATE strategies
                SET realized_pnl = (
                    SELECT ROUND(SUM(
                        CASE 
                            WHEN sl.action = 'BUY' THEN (COALESCE(sl.exit_price, 0) - COALESCE(sl.entry_price, 0)) * sl.quantity
                            ELSE (COALESCE(sl.entry_price, 0) - COALESCE(sl.exit_price, 0)) * sl.quantity
                        END
                    ), 2)
                    FROM strategy_legs sl
                    WHERE sl.strategy_id = strategies.id AND sl.exit_price IS NOT NULL
                )
                WHERE status IN ('CLOSED', 'TRIGGERED_SL') AND (realized_pnl IS NULL OR realized_pnl = 0)
                  AND EXISTS (
                      SELECT 1 FROM strategy_legs sl WHERE sl.strategy_id = strategies.id AND sl.exit_price IS NOT NULL
                  );
            """)

            # Ensure BSE segment is accurately reflected on all SENSEX legs and strategies
            cursor.execute("UPDATE strategy_legs SET exchange_segment = 'bse_fo' WHERE UPPER(trading_symbol) LIKE '%SENSEX%';")
            cursor.execute("UPDATE strategies SET index_symbol = 'SENSEX' WHERE UPPER(name) LIKE '%SENSEX%';")
        except Exception:
            pass
        
        conn.commit()

if __name__ == "__main__":
    init_db()
    print("Database initialized successfully at:", DB_PATH)
