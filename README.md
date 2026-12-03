# MT5 Scalping Bot

Bot de scalping/intradia para **MetaTrader 5** escrito en Python. Conecta con la terminal, genera operaciones en marcos cortos (M5) y ajusta sus parametros con un sistema de memoria y retroalimentacion.

> **Aviso de riesgo:** operar en mercados financieros implica riesgo de perdida. Este software se entrega con fines educativos y de investigacion. Empieza siempre en cuenta demo y no lo uses con dinero que no puedas permitirte perder. El autor no se responsabiliza de perdidas.

## Caracteristicas

- Conexion y verificacion con MetaTrader 5.
- Indicadores SMA, RSI, ATR y Bollinger.
- Estrategia de entrada con filtro de spread.
- Gestion de riesgo: stop loss, take profit, limites diarios y equidad.
- Historial de operaciones en SQLite y aprendizaje acotado de parametros.
- Modo `--dry-run` para ver senales sin operar.

## Requisitos

- Windows con MetaTrader 5 instalado y abierto.
- Python 3.11 o superior.
- Dependencias: `MetaTrader5`, `pandas`.

## Instalacion y uso

```bash
pip install -r requirements.txt
python -u bot\runner.py --dry-run
python -u bot\runner.py --duration 120
```

Tambien puedes usar `run_bot_mt5.bat`.

La configuracion esta en `config/bot_config.json`. Las credenciales, si las necesitas, van en un archivo `.env` local (ver `.env.example`); nunca las subas al repositorio.

## Estructura

```
bot/                 logica del bot
config/              configuracion de ejemplo
data/                historial y logs (se crea al ejecutar, ignorado por git)
run_bot_mt5.bat      lanzador para Windows
```

## Licencia

Propietaria. Consulta `LICENSE`.
