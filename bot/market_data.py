"""Obtención de datos de mercado desde MetaTrader 5 (OHLCV + spread + volumen)."""
import pandas as pd

import MetaTrader5 as mt5


def get_bars(symbol, timeframe, count=200):
    """Retorna DataFrame con columnas: time, open, high, low, close, tick_volume, spread."""
    rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, count)
    if rates is None or len(rates) == 0:
        return pd.DataFrame()
    df = pd.DataFrame(rates, columns=["time", "open", "high", "low", "close",
                                      "tick_volume", "spread", "real_volume"])
    df["time"] = pd.to_datetime(df["time"], unit="s", errors="coerce")
    df = df.dropna(subset=["close"])
    info = mt5.symbol_info(symbol)
    df["point"] = info.point if info is not None else 1e-5
    return df


def timeframe_constant(name):
    """Convierte nombre como 'M5' en la constante de MT5 (mapeo básico)."""
    key = str(name).upper()
    return mt5.TIMEFRAME_M15 if key == "M15" else mt5.TIMEFRAME_M5 if key == "M5" else mt5.TIMEFRAME_M1
