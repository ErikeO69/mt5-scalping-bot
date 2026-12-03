"""Ajuste de parámetros controlado por retroalimentación (prueba y error).

Estrategia de aprendizaje:
- Cada N trades cerrados, se calculan estadísticas (win rate, duración, PnL).
- Los parámetros se mueven solo dentro de rangos acotados (bounds).
- El movimiento se escala por win_rate: si el win rate sube, se puede aumentar
  el tamaño de entrada/stop; si baja, se reduce. El learning_rate empuja
  gradualmente para que el bot evolucione su probabilidad de acierto.
- Todo movimiento se loguea con antes/después y se guarda en learn_state.json.
"""
import json
import logging
import time

log = logging.getLogger("bot.learning")

PARAMS_TO_ADJUST = ("stop_loss_pips", "take_profit_pips",
                    "entry_score_threshold", "max_lot")

# Sesiones comunes del mercado (hora_inicio, hora_fin; puede cruzar medianoche)
DEFAULT_SESSIONS = {
    "london": (7, 11),
    "ny": (12, 17),
    "tokyo": (19, 4),
}

DEFAULT_BOUNDS = {
    "stop_loss_pips": [10.0, 40.0],
    "take_profit_pips": [12.0, 40.0],
    "entry_score_threshold": [0.30, 0.80],
    "max_lot": [0.02, 0.25],
}


def session_of(dt, session_hours):
    """Devuelve la sesión del mercado ('london','ny','tokyo','asian_early','none')."""
    try:
        weekday_map = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
                       "friday": 4, "saturday": 5, "sunday": 6}
        day = weekday_map[dt.strftime("%A").lower()]
    except Exception:
        day = 0
    hour = dt.hour
    for name, (start, end) in session_hours.items():
        # Función de distancia mínima al rango (tolerante a horarios que cruzan medianoche)
        s, e = int(start), int(end)
        if s <= e:
            # Rango normal dentro del mismo día
            if s <= hour < e:
                return name
        else:
            # Cruza medianoche (ej. tokyo 20-5)
            if hour >= s or hour < e:
                return name
    return "none"


def compute_stats(trades):
    """Calcula estadísticas de un historial de trades (lista de diccionarios)."""
    if not trades:
        return {"n": 0, "wins": 0, "losses": 0, "win_rate": None,
                "avg_duration": None, "avg_pnl_pct": None, "total_pnl_pct": 0.0}
    n = len(trades)
    wins = sum(1 for t in trades if (t.get("pnl_pips") or 0) > 0)
    losses = sum(1 for t in trades if (t.get("pnl_pips") or 0) <= 0)
    durations = [t.get("duration_sec") for t in trades if t.get("duration_sec")]
    pnl = [t.get("pnl_pct") or 0 for t in trades]
    return {
        "n": n,
        "wins": wins,
        "losses": losses,
        "win_rate": (wins / n) if n else None,
        "avg_duration": (sum(durations) / len(durations)) if durations else None,
        "avg_pnl_pct": (sum(pnl) / len(pnl)) if pnl else None,
        "total_pnl_pct": sum(pnl),
    }


def adjust_params(params, stats, bounds=None, learning_rate=0.5):
    """Ajusta parámetros dentro de los bounds usando la win rate.

    Retorna (nuevos_params, lista_de_cambios).
    """
    bounds = bounds or DEFAULT_BOUNDS
    new_params = dict(params)
    changes = []
    wr = stats.get("win_rate")
    for key in PARAMS_TO_ADJUST:
        if key not in new_params:
            continue
        lo, hi = bounds.get(key, [new_params[key] * 0.8, new_params[key] * 1.2])
        lo, hi = float(lo), float(hi)
        if hi <= lo:
            continue
        cur = float(new_params[key])
        if key == "max_lot":
            # Tamaño de posición: crece con la rentabilidad, decae si hubo pérdidas
            if wr is None or wr <= 0.5:
                direction = -1
            elif wr >= 0.6:
                direction = +1
            else:
                direction = 0
        else:
            # Stops y umbrales: más éxito =>Stop más grande/tolerante, menos => más ajustado
            direction = 0
            if wr is not None:
                if wr > 0.55:
                    direction = +1
                elif wr < 0.45:
                    direction = -1
        if direction == 0 and key != "max_lot":
            continue
        step = (hi - lo) * float(learning_rate) * 0.3
        target = min(max(cur + (direction * step), lo), hi)
        # suavizar el cambio con el learning_rate
        target = cur + (target - cur) * float(learning_rate)
        target = min(max(target, lo), hi)
        if abs(target - cur) > 1e-9:
            new_params[key] = round(target, 6)
            changes.append({"key": key, "before": cur, "after": new_params[key],
                            "win_rate": wr})
        else:
            log.info("Ajuste sin movimiento (bounds aplicados) para %s=%.4f", key, cur)
    return new_params, changes


def default_state():
    """Estado inicial: parámetros base y marcas para el ciclo de aprendizaje."""
    return {
        "params": {
            "stop_loss_pips": 20,
            "take_profit_pips": 24,
            "entry_score_threshold": 0.30,
            "max_lot": 0.10,
        },
        "bounds": dict(DEFAULT_BOUNDS),
        "last_adjust": 0.0,
        "notes": [],
    }


def load_state(path):
    base = default_state()
    try:
        with open(path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return base
    saved_params = state.get("params") or {}
    base["params"].update({k: v for k, v in saved_params.items() if v is not None})
    base["bounds"] = state.get("bounds") or base["bounds"]
    base["last_adjust"] = state.get("last_adjust", 0.0)
    base["notes"] = state.get("notes", [])
    return base


def save_state(path, state):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    log.info("Estado aprendido guardado en %s", path)


def maybe_adjust(cfg, store, state):
    """Si hay suficientes trades y pasó el tiempo mínimo, ajusta parámetros."""
    lc = cfg.get("learning", {})
    if not lc.get("enabled", True):
        return None
    now = time.time()
    if now - state.get("last_adjust", 0.0) < lc.get("update_min_sec", 300):
        return None
    sym_list = cfg.get("symbols") or ([cfg["symbol"]] if cfg.get("symbol") else [])
    trades = []
    for sym in sym_list:
        trades.extend(store.get_trades(symbol=sym, limit=200))
    min_t = lc.get("min_trades_for_adjust", 6)
    if len(trades) < min_t:
        log.info("Ajuste bloqueado: %d trades < mínimo %d", len(trades), min_t)
        return None
    stats = compute_stats(trades)
    new_params, changes = adjust_params(state["params"], stats,
                                        bounds=lc.get("bounds", DEFAULT_BOUNDS),
                                        learning_rate=0.5)
    if changes:
        state["params"] = new_params
        state["last_adjust"] = now
        store.record_note(
            f"Ajuste al {time.strftime('%Y-%m-%d %H:%M:%S')}: "
            + ", ".join(f"{c['key']} {c['before']:.4g}->{c['after']:.4g}" for c in changes)
            + f" | win_rate={stats['win_rate'] if stats['win_rate'] is None else round(stats['win_rate'],3)}"
        )
        log.info("Ajuste de aprendizaje: %s", changes)
        save_state_of(cfg, state)
    else:
        log.info("Sin cambios de parámetros (win_rate=%s, n=%d)",
                 stats["win_rate"], len(trades))
    return stats


def save_state_of(cfg, state):
    from pathlib import Path
    Path("data").mkdir(exist_ok=True)
    save_state(Path("data") / "learn_state.json", state)
