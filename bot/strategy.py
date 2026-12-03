"""Estrategia de entrada/salida para escalping de corto plazo (M5).

Evalúa SMA rápida/lenta, RSI y filtro de spread; devuelve acción
'long'/'short'/'none' con contexto para logging y retroalimentación.
"""
from .indicators import sma, rsi, atr


def _last(series, df_index=-1):
    s = series.dropna()
    return s.iloc[df_index] if len(s) else None


def evaluate(symbol, df, params, safety=None):
    """Devuelve (action, context): action ∈ {'long','short','none'}."""
    safety = safety or {}
    if df is None or len(df) < 40:
        return "none", {"reason": "dato_insuficiente"}

    sma_fast = sma(df["close"], params.get("sma_fast", 5))
    sma_slow = sma(df["close"], params.get("sma_slow", 13))
    rsi_v = rsi(df["close"], params.get("rsi_period", 14))
    atr_v = atr(df, 14)

    close = df["close"].iloc[-1]
    sf, ss, rv, av, spread = (_last(x) for x in (sma_fast, sma_slow, rsi_v, atr_v, df["spread"]))
    point = float(df["point"].iloc[-1]) if "point" in df.columns else 1e-5
    if None in (sf, ss, rv, av):
        return "none", {"reason": "indicadores_nan"}
    # spread (en puntos) → precio; ratio de spread a ATR
    spread_price = float(spread) * point if spread is not None else None
    spread_atr_ratio = (spread_price / av) if (spread_price is not None and av) else None
    min_ratio = safety.get("min_spread_atr_ratio", 0.20)
    spread_ok = (spread_atr_ratio is None) or (spread_atr_ratio <= min_ratio)

    # Ruido de mercado: si ATR es 0 no hacemos nada
    if av <= 0:
        return "none", {"reason": "atr_cero", "spread": spread}

    context = {
        "close": round(close, 8),
        "sma_fast": round(sf, 8),
        "sma_slow": round(ss, 8),
        "rsi": round(rv, 2),
        "atr": round(av, 8),
        "spread": spread,
        "spread_atr_ratio": round(spread_atr_ratio or 0, 4) if spread_atr_ratio is not None else None,
        "entry_score_threshold": params.get("entry_score_threshold"),
    }

    threshold = params.get("entry_score_threshold", 0.55)
    # Score de entrada: cuánto más se aleja del SMA rápido (en ATR), más fuerte
    score_long = (sf - close) / av if close < sf else -((close - sf) / av)
    score_short = (close - sf) / av if close > sf else -((sf - close) / av)
    context["entry_score_long"] = round(score_long, 4)
    context["entry_score_short"] = round(score_short, 4)

    if not spread_ok:
        return "none", {**context, "reason": "spread_alto"}

    # Señales de corto plazo: cruce de SMAs + RSI en zona de entrada
    if sf > ss and close > sf and 30 <= rv <= 70 and abs(score_long) >= threshold:
        return "long", context
    if sf < ss and close < sf and 30 <= rv <= 70 and abs(score_short) >= threshold:
        return "short", context

    return "none", {**context, "reason": "sin_señal"}
