"""Conexión segura con MetaTrader 5.

Funciones: initialize, verificación de cuenta/símbolo, reconexión, shutdown.
Retorna valores bool para que el bucle del bot reaccione con logging claro.
"""
import logging
import time

import MetaTrader5 as mt5

# Marcas de tiempo de marco temporal → constantes de MT5
TIMEFRAMES = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
}


class MT5Connection:
    def __init__(self, terminal_path=None, server=None, login=None, password=None):
        self.terminal_path = terminal_path
        self.server = server
        self.login = login
        self.password = password
        self.log = logging.getLogger("bot.mt5")

    def connect(self, retries=5, delay=2.0):
        """Inicializa la terminal y verifica que el flag connected esté True."""
        for attempt in range(1, retries + 1):
            if self.terminal_path:
                ok = mt5.initialize(self.terminal_path)
            else:
                ok = mt5.initialize()
            if ok:
                if self.server and self.login and self.password:
                    ok = mt5.login(self.server, self.login, self.password)
            if ok:
                info = self.terminal_info()
                if info is not None and getattr(info, "connected", False):
                    self.log.info("Conectado a MetaTrader 5: build=%s path=%s",
                                  info.build, info.path)
                    return True
                ok = False
            err = mt5.last_error()
            self.log.warning("initialize() intento %d/%d -> %s", attempt, retries, err)
            time.sleep(delay)
        self.log.error("No se pudo conectar a MetaTrader 5: %s", mt5.last_error())
        return False

    def is_connected(self):
        try:
            info = mt5.terminal_info()
            return bool(info and getattr(info, "connected", True))
        except Exception:
            return False

    def close_position(self, pos):
        """Cierra una posición abierta: TRADE_ACTION_DEAL + campo position.

        Prueba varios modos de filling. No veta el envío porque order_check
        devuelva 10030 (filling inválido); se acepta cualquier order_send con
        retcode TRADE_RETCODE_DONE o 0. Retorna resultado o None si todos fallan.
        """
        symbol = pos.symbol
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            self.log.error("close_position: tick nulo para %s", symbol)
            return None
        # pos.type: 0 = Largo (Buy), 1 = Corto (Sell)
        if pos.type == 0:
            close_type, price = mt5.ORDER_TYPE_SELL, tick.bid
        else:
            close_type, price = mt5.ORDER_TYPE_BUY, tick.ask

        filling_modes = [
            mt5.ORDER_FILLING_FOK,
            mt5.ORDER_FILLING_IOC,
            mt5.ORDER_FILLING_RETURN,
            getattr(mt5, "ORDER_FILLING_BOC", mt5.ORDER_FILLING_RETURN),
        ]
        # Evita duplicados si algún modo no existe o es igual a otro.
        filling_modes = list(dict.fromkeys(filling_modes))

        base_request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": pos.volume,
            "type": close_type,
            "price": price,
            "position": pos.ticket,
            "deviation": 30,
            "magic": pos.magic or 20250921,
            "comment": "bot_scalping_close",
            "type_time": mt5.ORDER_TIME_GTC,
        }

        last_error = None
        for mode in filling_modes:
            request = dict(base_request)
            request["type_filling"] = mode

            # order_check es diagnóstico; no se usa para vetar ante 10030.
            try:
                check = mt5.order_check(request)
                if check.retcode not in (mt5.TRADE_RETCODE_DONE, 0):
                    self.log.debug("close_position order_check no bloquea: filling=%s retcode=%s comment=%s",
                                   mode, check.retcode, check.comment)
            except Exception as e:
                self.log.debug("close_position order_check excepción no bloquea: %s", e)

            try:
                res = mt5.order_send(request)
            except Exception as e:
                last_error = e
                self.log.warning("close_position order_send excepción: filling=%s error=%s", mode, e)
                continue

            if res is None:
                last_error = "order_send devolvió None"
                self.log.warning("close_position order_send falló: filling=%s res=None", mode)
                continue

            if res.retcode in (mt5.TRADE_RETCODE_DONE, 0):
                self.log.info("Cerrado posición ticket=%s vol=%s precio=%s retcode=%s filling=%s",
                              pos.ticket, pos.volume, res.price, res.retcode, mode)
                return res

            last_error = f"retcode={res.retcode} comment={res.comment}"
            self.log.warning("close_position order_send falló: filling=%s retcode=%s comment=%s",
                             mode, res.retcode, res.comment)

        self.log.error("close_position no pudo cerrar ticket=%s: %s", pos.ticket, last_error)
        return None

    def terminal_info(self):
        return mt5.terminal_info()

    def account_info(self):
        """Retorna AccountInfo (atributos: login, server, balance, equity, ...) o None."""
        return mt5.account_info()

    def verify_symbol(self, symbol):
        """Verifica que el símbolo sea negociable; retorna (ok, info).

        Nota: esta versión de MetaTrader5 no tiene mt5.symbol_exists; usamos
        mt5.symbol_info(), que devuelve None para símbolos no disponibles.
        """
        info = mt5.symbol_info(symbol)
        if info is None:
            return False, f"Símbolo '{symbol}' no está disponible/no es negociable en el mercado"
        return True, info

    def tick(self, symbol):
        return mt5.symbol_info_tick(symbol)

    def shutdown(self):
        mt5.shutdown()
        self.log.info("MetaTrader 5 desconectado (shutdown)")
