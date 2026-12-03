"""Indicadores técnicos calculados sobre pandas Series/DataFrame.

SMA, RSI, ATR (Wilder smoothing), BBANDS. Documentado: k preguntas
"""
import pandas as pd


def sma(series, period):
    """Media móvil simple."""
    return series.rolling(window=int(period), min_periods=int(period)).mean()


def rsi(series, period=14):
    """RSI clásico (Wilder) sobre una Series de precios."""
    s = pd.to_numeric(series, errors="coerce")
    delta = s.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.rolling(window=int(period), min_periods=int(period)).mean()
    avg_loss = loss.rolling(window=int(period), min_periods=int(period)).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def atr(df, period=14):
    """ATR estándar (promedio rolling de True Range)."""
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.rolling(window=int(period), min_periods=int(period)).mean()


def bollinger(series, period=20, std=2):
    """Retorna (upper, middle, lower). Asume que ya está cacheado en el DF."""
    mid = sma(series, period)
    stdv = series.rolling(window=int(period), min_periods=int(period)).std()
    upper = mid + std * stdv
    lower = mid - std * stdv
    return upper, mid, lower
