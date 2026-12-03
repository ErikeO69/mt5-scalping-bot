"""Bucle principal del bot: conecta a MT5, evalúa señales, abre/cierra operaciones.

Uso rápido:
    python bot/runner.py                # entrenado bajo config/bot_config.json
    python bot/runner.py --duration 120 # prueba por 120 s
    python bot/runner.py --dry-run      # solo muestra decisiones, sin ejecutar
    python bot/runner.py --selftest     # prueba rápida de feedback y learning
"""
import argparse
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import MetaTrader5 as mt5  # noqa: E402

from bot import feedback, learning, market_data, mt5_connection, strategy  # noqa: E402

LOG = logging.getLogger("bot.runner")


def setup_logging(cfg):
    log_dir = Path(ROOT) / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    fh = logging.FileHandler(log_dir / "bot.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logging.basicConfig(level=getattr(logging, str(cfg.get("log", {}).get("level", "INFO")).upper()),
                        handlers=[fh, sh])


def load_config(path):
    import json
    cfg_path = Path(path)
    with open(cfg_path, "r", encoding="utf-8") as f:
        return json.load(f)


def risk_checks(cfg, store, conn, symbol):
    """Devuelve (bool puedo_operar, string razón)."""
    r = cfg["risk"]
    try:
        acc = conn.account_info()
    except Exception as e:
        return False, f"account_info error: {e}"
    if not acc:
        return False, "account_info nula"
    equity = float(getattr(acc, "equity", 0) or 0)
    balance = float(getattr(acc, "balance", 0) or 0)
    today_trades = store.trades_today(symbol=symbol)
    today_pnl_pct = sum(t.get("pnl_pct") or 0 for t in today_trades)

    if equity < balance * (1 - r["equity_stop_loss_pct"] / 100):
        return False, f"stop equity: equity={equity:.2f} < {r['equity_stop_loss_pct']}% de balance={balance:.2f}"
    if today_pnl_pct <= -abs(r["daily_loss_limit_pct"]):
        return False, f"límite de pérdidas diarias alcanzado (pnl_hoy={today_pnl_pct:.2%} <= {r['daily_loss_limit_pct']}%)"
    if today_pnl_pct >= r["daily_profit_target_pct"]:
        return False, f"objetivo diario de ganancia alcanzado (pnl_hoy={today_pnl_pct:.2%} >= {r['daily_profit_target_pct']}%)"
    if len(today_trades) >= r["max_trades_per_day"]:
        return False, f"límite de operaciones diarias alcanzado ({len(today_trades)}/{r['max_trades_per_day']})"
    return True, ""


def compute_lot(cfg, state, symbol=None):
    """Lote para operar. Si risk.target_notional_usd está definido, ajusta el
    lote para que el notional del trade sea cercano a ese valor (USD)."""
    r = cfg["risk"]
    lot = state["params"]["max_lot"]
    target = r.get("target_notional_usd")
    if target:
        tick = mt5.symbol_info_tick(symbol or cfg["symbol"])
        if tick is not None:
            price = (tick.ask + tick.bid) / 2 if tick.ask and tick.bid else tick.ask
            if price:
                # Notional ≈ lot * precio (1 contrato por unidad)
                lot = target / price
    lot = min(lot, r["max_lot"])
    lot = max(lot, r["min_lot"])
    return round(lot, int(r.get("lot_digits", 2)))


def place_order(cfg, symbol, direction, lot):
    """Ejecuta la entrada con check de orden y SL/TP. Retorna result object o None."""
    r = cfg["risk"]
    info = mt5.symbol_info(symbol)
    if info is None:
        LOG.error("symbol_info nulo para %s", symbol)
        return None
    point = info.point or 1e-05
    digits = int(getattr(info, "digits", 5) or 5)
    tick_size = float(getattr(info, "trade_tick_size", point) or point or 1e-05)
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        LOG.error("tick nulo para %s", symbol)
        return None
    # Requisito 3: entrada con spread tomado en cuenta (ask para long, bid para short).
    entry = tick.ask if direction == "long" else tick.bid
    spread_points = float(getattr(info, "spread", 0) or 0)
    if not spread_points and tick.ask and tick.bid:
        spread_points = (tick.ask - tick.bid) / point
    spread_price = spread_points * point
    pip = point * 10
    sl_pips = float(r["stop_loss_pips"])
    tp_pips = float(r["take_profit_pips"])
    sl_dist = sl_pips * pip
    tp_dist = tp_pips * pip
    # Distancia mínima del broker (trade_stops_level en puntos) + 1 tick.
    stops_level = float(getattr(info, "trade_stops_level", 0) or getattr(info, "stops_level", 0) or 0)
    min_dist = max(stops_level * point, tick_size, point)
    sl_dist = max(sl_dist, min_dist)
    # Para scalping de 20 s el TP debe cubrir al menos el spread + distancia mínima.
    tp_dist = max(tp_dist, spread_price + min_dist)
    sl = round(entry - sl_dist if direction == "long" else entry + sl_dist, digits)
    tp = round(entry + tp_dist if direction == "long" else entry - tp_dist, digits)
    price = round(entry, digits)
    # Volumen válido: volume_step / volume_min / volume_max del broker.
    volume_min = float(getattr(info, "volume_min", r["min_lot"]) or r["min_lot"])
    volume_step = float(getattr(info, "volume_step", 0.01) or 0.01)
    volume_max = float(getattr(info, "volume_max", r["max_lot"]) or r["max_lot"])
    if volume_step > 0:
        lot = round(lot / volume_step) * volume_step
    lot = round(max(min(lot, volume_max), volume_min), int(r.get("lot_digits", 2)))
    LOG.info("REQUISITO3 %s %s spread=%.5f sl_dist=%.5f tp_dist=%.5f sl=%.*f tp=%.*f lot=%.2f",
             symbol, direction, spread_price, sl_dist, tp_dist, digits, sl, digits, tp, lot)

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": lot,
        "type": mt5.ORDER_TYPE_BUY if direction == "long" else mt5.ORDER_TYPE_SELL,
        "price": price,
        "sl": sl,
        "tp": tp,
        "deviation": 30,
        "magic": 20250921,
        "comment": "bot_scalping_m5",
        "type_time": mt5.ORDER_TIME_GTC,
    }
    filling_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC,
                     mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_BOC]

    def check_ok(r_):
        return r_ in (mt5.TRADE_RETCODE_DONE, 0)

    for mode in filling_modes:
        req = dict(request)
        req["type_filling"] = mode
        check = mt5.order_check(req)
        if not check_ok(check.retcode):
            LOG.debug("order_check filling=%s -> retcode=%s comment=%s",
                      mode, check.retcode, check.comment)
            continue
        res = mt5.order_send(req)
        if not check_ok(res.retcode):
            if res.retcode == mt5.TRADE_RETCODE_CLIENT_DISABLES_AT:
                LOG.error(
                    "AutoTrading desactivado en la terminal (retcode=10027). "
                    "Activa el botón 'AutoTrading' en la barra principal de MT5 y reejecuta el bot.")
            LOG.error("order_send falló (filling=%s): retcode=%s comment=%s",
                      mode, res.retcode, res.comment)
            return None
        LOG.info("ENTRADA %s %s lot=%.2f precio=%.8f SL=%.8f TP=%.8f ticket=%s filling=%s retcode=%s",
                 symbol, direction, lot, entry, sl, tp, res.order, mode, res.retcode)
        return res
    LOG.error("Todos los modos de filling fallaron; consulta DEBUG en log para detalles")
    return None


def close_reason(direction, entry, sl, tp, close_price):
    def near(b):
        return b is not None and abs(close_price - b) <= max(1e-5, abs(close_price - entry) * 0.05)
    if near(sl):
        return "stop_loss"
    if near(tp):
        return "take_profit"
    return "timeout"


def _native(v):
    """Convierte tipos NumPy (intc, float64, ...) a tipos nativos de Python."""
    return v.item() if hasattr(v, "item") else v


def _deal_position_id(deal):
    """Identificador de posición asociado a un TradeDeal de MT5."""
    for name in ("position_id", "position", "position_ticket"):
        value = getattr(deal, name, None)
        if value is not None:
            return value
    return None


def _closing_deal_for_position(ticket):
    """Devuelve el deal de cierre real para `ticket`, no el de apertura.

    MT5 history_deals_get(position=ticket) puede incluir deals de entrada y
    salida. Se exige DEAL_ENTRY_OUT/OUT_BY y se elige el último por tiempo.
    """
    if not ticket:
        return None
    try:
        deals = mt5.history_deals_get(position=ticket) or []
    except Exception as e:
        LOG.warning("history_deals_get(position=%s) falló: %s", ticket, e)
        return None

    out_values = {
        getattr(mt5, "DEAL_ENTRY_OUT", 1),
        getattr(mt5, "DEAL_ENTRY_OUT_BY", 3),
    }
    candidates = []
    try:
        ticket_int = int(ticket)
    except Exception:
        ticket_int = ticket

    for deal in deals:
        pos_id = _deal_position_id(deal)
        if pos_id is not None:
            try:
                if int(pos_id) != int(ticket_int):
                    continue
            except Exception:
                if pos_id != ticket:
                    continue

        entry = getattr(deal, "entry", None)
        # Si MT5 expone `entry`, sólo aceptamos salida; excluimos entrada.
        if entry is not None and entry not in out_values:
            continue
        candidates.append(deal)

    if not candidates:
        return None

    candidates.sort(key=lambda d: (
        getattr(d, "time_msc", 0) or 0,
        getattr(d, "time", 0) or 0,
        getattr(d, "ticket", 0) or 0,
    ))
    return candidates[-1]


def record_closed_trade(store, symbol, direction, open_time, entry, lot, ctx, sl, tp):
    """Registra la operación cerrada en el historial de retroalimentación.

    close_price/PnL se toman del deal de cierre real de MT5, nunca de la
    apertura. Si no existe deal de cierre, no se inventa un resultado.
    """
    ticket = ctx.get("ticket")
    close_deal = _closing_deal_for_position(ticket)
    if close_deal is None:
        raise RuntimeError(f"No se encontró deal de cierre para ticket={ticket}; no se registra trade")

    close_price = float(getattr(close_deal, "price"))
    duration = time.time() - open_time
    info = mt5.symbol_info(symbol)
    point = info.point if info else 1e-05
    pip = point * 10

    if direction == "long":
        pnl_pips = (close_price - entry) / pip
        pnl_pct = ((close_price - entry) / entry) if entry else 0.0
    else:
        pnl_pips = (entry - close_price) / pip
        pnl_pct = ((entry - close_price) / entry) if entry else 0.0

    reason = close_reason(direction, entry, sl, tp, close_price)
    closed_at = datetime.now().isoformat(timespec="seconds")
    executed_at = closed_at
    trade = {
        "ticket": ticket,
        "symbol": symbol,
        "direction": direction,
        "entry_price": entry,
        "sl_price": sl,
        "tp_price": tp,
        "lot": lot,
        "duration_sec": duration,
        "pnl_pips": round(pnl_pips, 4),
        "pnl_pct": round(pnl_pct, 6),
        "close_price": close_price,
        "close_reason": reason,
        "entry_score": ctx.get("entry_score_long" if direction == "long" else "entry_score_short"),
        "signals": {k: _native(ctx.get(k)) for k in ("close", "sma_fast", "sma_slow", "rsi", "atr", "spread", "reason")},
        "session": learning.session_of(datetime.now(), learning.DEFAULT_SESSIONS),
        "timeframe": ctx.get("timeframe", "M5"),
        "executed_at": executed_at,
        "closed_at": closed_at,
    }
    store.record_trade(trade)
    LOG.info("CIERRE %s %s dur=%.0fs pnl=%.2fpips pnl_pct=%.4f%% razón=%s close_price=%s",
             symbol, direction, duration, pnl_pips, pnl_pct * 100, reason, close_price)
    return trade


def run_selftest():
    """Prueba rápida: historial sintético → estadísticas → ajustes del learning."""
    import shutil
    from datetime import datetime as dt
    db = Path("data/selftest_tmp.db")
    db.parent.mkdir(parents=True, exist_ok=True)
    store = feedback.FeedbackStore(db)
    for i in range(8):
        win = i >= 2
        store.record_trade({
            "symbol": "XAUUSD", "direction": "long", "entry_price": 2000.0,
            "sl_price": 1999.8, "tp_price": 2000.4, "lot": 0.01, "duration_sec": 120.0,
            "pnl_pips": 2.5 if win else -1.0, "pnl_pct": 2.5e-5 if win else -1e-5,
            "close_price": 2000.01 if win else 1999.99,
            "close_reason": "take_profit" if win else "stop_loss", "entry_score": 0.6,
            "signals": {}, "session": "london", "timeframe": "M5",
            "executed_at": dt.now().isoformat(timespec="seconds"),
        })
    trades = store.get_trades(symbol="XAUUSD")
    stats = learning.compute_stats(trades)
    state = learning.default_state()
    new_params, changes = learning.adjust_params(state["params"], stats,
                                                 learning.DEFAULT_BOUNDS, learning_rate=0.5)
    print("SELFTEST trades:", len(trades))
    print("SELFTEST stats:", stats)
    print("SELFTEST ajustes:", changes)
    print("SELFTEST params base:", state["params"], "-> ajustados:", new_params)
    db.unlink(missing_ok=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description='Bot scalping MT5 - retroalimentación prueba y error')
    parser.add_argument('--config', default='config/bot_config.json')
    parser.add_argument('--demo', action='store_true', help='forzar modo demo')
    parser.add_argument('--dry-run', dest='dry_run', action='store_true', help='solo mostrar decisiones')
    parser.add_argument('--duration', type=float, default=0, help='segundos de ejecución (0 = infinito)')
    parser.add_argument('--symbol', default=None)
    parser.add_argument('--selftest', action='store_true')
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.demo:
        cfg["demo_mode"] = True
    if args.symbol:
        cfg["symbol"] = args.symbol
    if args.dry_run:
        cfg["dry_run"] = True
    symbol = cfg.get("symbol", "XAUUSD")
    symbols = cfg.get("symbols") or ([symbol] if symbol else ["XAUUSD"])
    setup_logging(cfg)

    if args.selftest:
        return run_selftest()

    LOG.info("Bot iniciado: símbolos=%s timeframe=M%s modo=%s dry_run=%s",
             symbols, cfg["timeframe_min"], "DEMO" if cfg.get("demo_mode") else "REAL", cfg.get("dry_run"))

    conn = mt5_connection.MT5Connection(
        terminal_path=cfg.get("terminal_path"),
        server=cfg.get("server"),
        login=cfg.get("login"),
        password=cfg.get("password"),
    )
    if not conn.connect():
        LOG.error("No se pudo conectar a MT5. Verifica que la terminal esté abierta.")
        return 2
    for symbol in symbols:
        ok, info = conn.verify_symbol(symbol)
        if not ok:
            LOG.error("Símbolo no verificado: %s", info)
            return 2
        LOG.info("Símbolo verificado: %s digits=%s point=%s trade_mode=%s",
                 info.name, info.digits, info.point, getattr(info, "trade_mode", None))
    ti = mt5.terminal_info()
    if not (ti is not None and getattr(ti, "trade_allowed", False)):
        LOG.info("Aviso: AutoTrading desactivado en la terminal (trade_allowed=False): "
                 "las señales no ejecutarán. Activa el interruptor 'AutoTrading' de MT5.")

    store = feedback.FeedbackStore(Path("data/trades.db"))
    state = learning.load_state(Path("data/learn_state.json"))
    # Configura el umbral de entrada desde config (salvo que aprendizaje lo ajuste después)
    lc_thr = cfg.get("learning", {}).get("entry_score_threshold")
    if lc_thr is not None:
        state["params"]["entry_score_threshold"] = lc_thr
    total_hist = sum(len(store.get_trades(symbol=s, limit=500)) for s in symbols)
    LOG.info("Historial cargado: %d trades", total_hist)
    store.record_note(f"Bot iniciado {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} symbol={symbols}")

    tf_key = f"M{int(cfg['timeframe_min'])}"
    tf_const = mt5_connection.TIMEFRAMES.get(tf_key, mt5.TIMEFRAME_M5)
    interval = cfg["loop_interval_sec"]
    start = time.time()
    last_hb = start
    end = start + args.duration if args.duration > 0 else None

    sym_sec = cfg.get("loop_symbol_sec", 60)

    # Estado abierto global por ticket. No se resetea al rotar símbolos.
    open_ticket, open_dir, open_entry, open_time, open_lot = None, None, None, None, None
    open_ctx = {"ticket": None, "sl": None, "tp": None, "timeframe": tf_key, "reason": "inicio"}
    open_symbol = None

    try:
        while True:
            for symbol in symbols:
                if end and time.time() >= end:
                    LOG.info("Fin de prueba (--duration)")
                    return 0
                LOG.info("Bot: símbolo=%s", symbol)
                symbol_end = time.time() + sym_sec
                while True:
                    try:
                        if end and time.time() >= end:
                            LOG.info("Fin de prueba (--duration)")
                            return 0
                        # Rotar sólo si no hay posición propia abierta; no resetear open_ticket.
                        if end is None and time.time() >= symbol_end and not open_ticket:
                            LOG.info("Fin de sesión de símbolo=%s (rotando)", symbol)
                            break
                        if not conn.is_connected():
                            if cfg.get("auto_reconnect", True):
                                LOG.warning("Terminal desconectada; reconectando...")
                                if not conn.connect():
                                    time.sleep(5)
                                    continue
                            else:
                                LOG.warning("Terminal desconectada; auto_reconnect=False: no se reconectará.")
                                time.sleep(interval * 5)
                                continue

                        # --- Operación abierta: monitorear y cerrar antes de evaluar riesgo/entradas ---
                        if open_ticket:
                            positions = mt5.positions_get(ticket=open_ticket)
                            if positions:
                                pos = positions[0]
                                duration = time.time() - open_time
                                if duration > cfg["max_duration_sec"]:
                                    LOG.info("Cierre por timeout: dur=%.0fs > %ss",
                                             duration, cfg["max_duration_sec"])
                                    conn.close_position(pos)
                                else:
                                    LOG.debug("Posición abierta: dir=%s dur=%.0fs entry=%.5f sl=%s tp=%s",
                                              open_dir, duration, open_entry, pos.sl, pos.tp)
                                    open_ctx["sl"], open_ctx["tp"] = pos.sl, pos.tp
                                time.sleep(interval)
                                continue
                            # Cerrada: registrar resultado y aprender (limpieza en finally)
                            track_symbol = open_symbol or symbol
                            try:
                                record_closed_trade(store, track_symbol, open_dir, open_time, open_entry,
                                                    open_lot or compute_lot(cfg, state, track_symbol), open_ctx,
                                                    open_ctx.get("sl"), open_ctx.get("tp"))
                            except Exception as e:
                                LOG.error("Error registrando operación cerrada: %s", e)
                            finally:
                                # Limpia el estado aunque record_closed_trade falle; no se resetea en rotación.
                                open_ticket, open_dir, open_entry, open_time, open_lot = None, None, None, None, None
                                open_ctx = {"ticket": None, "sl": None, "tp": None, "timeframe": tf_key,
                                            "reason": "inicio"}
                                open_symbol = None
                            stats = learning.maybe_adjust(cfg, store, state)
                            if stats:
                                LOG.info("Estadísticas aprendizaje: n=%d win_rate=%s", stats["n"], stats["win_rate"])
                            time.sleep(interval)
                            continue

                        # --- Sin operación abierta: evaluar riesgo y señales ---
                        can, reason = risk_checks(cfg, store, conn, symbol)
                        if not can:
                            LOG.info("Riesgo bloqueado: %s", reason)
                            time.sleep(interval)
                            continue

                        df = market_data.get_bars(symbol, tf_const, cfg.get("bars", 200))
                        action, ctx = strategy.evaluate(symbol, df, state["params"], cfg["safety"])
                        # Heartbeat: muestra que el bot está vivo (cada ~30 s)
                        now_hb = time.time()
                        if now_hb - last_hb >= 30:
                            last_hb = now_hb
                            ti = mt5.terminal_info()
                            LOG.info("ALIVO %s close=%s rsi=%s atr=%s score_long=%s score_short=%s "
                                     "spread=%s ratio=%s trade_allowed=%s reason=%s",
                                     symbol, ctx.get("close"), ctx.get("rsi"), ctx.get("atr"),
                                     ctx.get("entry_score_long"), ctx.get("entry_score_short"),
                                     ctx.get("spread"), ctx.get("spread_atr_ratio"),
                                     getattr(ti, "trade_allowed", None), ctx.get("reason", ""))
                        if action != "none":
                            open_now = len(mt5.positions_get(symbol=symbol) or [])
                            max_open = int(r_max_open(cfg))
                            # No reabrir si MT5 ya tiene posición; evita acumular exposición.
                            if open_now > 0 or open_now >= max_open:
                                LOG.info("Posición abierta en MT5 (%s); sin entrada (máximo=%s)",
                                         open_now, max_open)
                            else:
                                lot = compute_lot(cfg, state, symbol)
                                LOG.info("SEÑAL %s %s | %s", symbol, action.upper(),
                                         " ".join(f"{k}={ctx[k]}" for k in ("close", "sma_fast", "sma_slow", "rsi", "spread") if k in ctx))
                                if cfg.get("dry_run"):
                                    LOG.info("[DRY-RUN] Decisión mostrada, sin ejecutar.")
                                else:
                                    res = place_order(cfg, symbol, action, lot)
                                    if res is not None:
                                        open_ticket = res.order
                                        open_dir, open_entry, open_time, open_lot = action, res.price, time.time(), lot
                                        open_ctx = dict(ctx)
                                        open_ctx["ticket"] = res.order
                                        open_ctx["timeframe"] = tf_key
                                        open_symbol = symbol
                                        store.record_note(
                                            f"{datetime.now().strftime('%H:%M:%S')} Entrada {symbol} {action} lot={lot}")
                        time.sleep(interval)
                    except Exception:
                        LOG.exception("Error en bucle principal")
                        time.sleep(5)
    except KeyboardInterrupt:
        LOG.info("Interrupción (Ctrl+C): cerrando...")
    finally:
        conn.shutdown()
    return 0


def r_max_open(cfg):
    return cfg.get("risk", {}).get("max_open_positions", 10)


if __name__ == "__main__":
    sys.exit(main())
