"""Almacén de retroalimentación: historial de ajustes y cierres de operaciones.

Persistencia en SQLite (stdlib): tabla de operaciones ejecutadas, con
contexto de mercado, señales activas, duración, PnL y motivo de cierre.
"""
import json
import logging
import sqlite3
import time
from datetime import date, datetime

log = logging.getLogger("bot.feedback")

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket INTEGER,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,          -- 'long' o 'short'
    entry_price REAL,
    sl_price REAL,
    tp_price REAL,
    lot REAL,
    duration_sec REAL,
    pnl_pips REAL,
    pnl_pct REAL,
    close_price REAL,
    close_reason TEXT,               -- 'stop_loss', 'take_profit', 'timeout', 'manual', 'unknown'
    entry_score REAL,
    signals TEXT,                    -- JSON de {sma_fast, sma_slow, rsi, spread, atr, ...}
    session TEXT,                    -- sesión del mercado ('london','ny','tokyo','asian_early','none')
    timeframe TEXT,
    executed_at TEXT,                -- ISO del momento de entrada
    closed_at TEXT,                  -- ISO del momento de cierre
    created_at REAL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note TEXT NOT NULL,
    created_at REAL
);
"""


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


class FeedbackStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        conn = self._connect()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def _connect(self):
        return sqlite3.connect(self.db_path, timeout=10)

    def record_trade(self, trade):
        """Inserta un registro de operación (a ejecutarse o cerrada)."""
        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT INTO trades
                   (ticket, symbol, direction, entry_price, sl_price, tp_price, lot,
                    duration_sec, pnl_pips, pnl_pct, close_price, close_reason, entry_score,
                    signals, session, timeframe, executed_at, closed_at, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (trade.get("ticket"), trade.get("symbol"), trade.get("direction"),
                 trade.get("entry_price"), trade.get("sl_price"), trade.get("tp_price"),
                 trade.get("lot"), trade.get("duration_sec"), trade.get("pnl_pips"),
                 trade.get("pnl_pct"), trade.get("close_price"), trade.get("close_reason"),
                 trade.get("entry_score"),
                 json.dumps(trade.get("signals") or {},
                            default=lambda o: o.item() if hasattr(o, "item") else str(o)),
                 trade.get("session"), trade.get("timeframe"),
                 trade.get("executed_at") or now_iso(), trade.get("closed_at"),
                 time.time()),
            )
            conn.commit()
            log.info("Registrado trade id=%s %s %s pnl=%.2fpips",
                     cur.lastrowid, trade.get("symbol"), trade.get("direction"),
                     trade.get("pnl_pips") or 0)
            return cur.lastrowid
        finally:
            conn.close()

    def get_trades(self, symbol=None, since_id=0, limit=200):
        """Retorna lista de diccionarios con los trades (desc por id)."""
        conn = self._connect()
        try:
            sql = "SELECT * FROM trades WHERE id > ? {} ORDER BY id DESC LIMIT ?"
            if symbol:
                sql = sql.format("AND symbol = ?")
                cur = conn.execute(sql, (since_id, symbol, limit))
            else:
                cur = conn.execute(sql.format(""), (since_id, limit))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            conn.close()

    def trades_today(self, symbol=None):
        """Retorna trades ejecutados hoy (según executed_at)."""
        today = date.today().isoformat()
        conn = self._connect()
        try:
            sql = "SELECT * FROM trades WHERE executed_at LIKE ? {} ORDER BY id"
            if symbol:
                cur = conn.execute(sql.format("AND symbol = ?"), (f"{today}%", symbol))
            else:
                cur = conn.execute(sql.format(""), (f"{today}%",))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            conn.close()

    def record_note(self, note):
        conn = self._connect()
        try:
            conn.execute("INSERT INTO notes (note, created_at) VALUES (?, ?)",
                         (note, time.time()))
            conn.commit()
        finally:
            conn.close()

    def last_trade_id(self):
        conn = self._connect()
        try:
            cur = conn.execute("SELECT COALESCE(MAX(id), 0) FROM trades")
            return cur.fetchone()[0]
        finally:
            conn.close()
