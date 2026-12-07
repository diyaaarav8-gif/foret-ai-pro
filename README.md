# FOREX AI PRO V3.0 — Dashboard starter

This project builds on the uploaded `Untitled0.ipynb` notebook's seven-pair
scanner and its EMA20/EMA50, RSI, MACD, ATR and ADX calculations.

## Included
- Responsive mobile-first website dashboard.
- Seven major forex pairs, scanned on 15-minute candles.
- Completed-candle analysis, signal scores, entry/SL/TP calculations.
- FastAPI backend and JSON scan endpoint.
- MT5 bridge monitor scaffold that is **dry-run only**.

## Important limitations
- Market data comes from Yahoo Finance (`yfinance`). It may be delayed,
  incomplete, unavailable, or different from HFM's executable bid/ask prices.
- The dashboard is analysis-only. It does not connect to your HFM account and
  cannot place trades.
- `mt5_bridge_monitor.py` only prints signals. It contains no order-submission
  code by design.
- MT5 automated execution requires the MT5 desktop terminal on Windows (local
  computer or Windows VPS). The Android MT5 app cannot host Expert Advisors or
  the MetaTrader5 Python terminal integration.
- Do not put an MT5 password, broker credentials, or API secret into this
  website or notebook.

## Run locally (Windows, Mac, Linux)
1. Install Python 3.10 or newer.
2. In this folder run: `pip install -r requirements.txt`
3. Run: `uvicorn app:app --host 0.0.0.0 --port 8000`
4. Open `http://127.0.0.1:8000` in a browser.

## Deploy
Deploy this folder as a Python web service on a host that supports FastAPI.
Use the start command:
`uvicorn app:app --host 0.0.0.0 --port $PORT`

A free/sleeping web host may pause between requests and is not suitable for
continuous trading. This dashboard is not an always-on trading service.

## Manual trade workflow
1. Refresh the dashboard and review a pair's BUY/SELL/WAIT signal.
2. Review the indicator score, reference price, entry idea, stop loss and take
   profit. The score measures how many indicator conditions agree; it is not a
   backtested/calibrated probability of profit.
3. Use the Copy plan button if useful.
4. Open MT5 on Android, select the matching HFM symbol, and independently
   verify the current bid/ask, spread, contract size and price. Yahoo Finance
   reference prices may differ from HFM executable quotes.
5. Decide yourself whether to place the order. Enter and verify SL/TP in MT5.
6. Do not treat a BUY/SELL label as a command or guaranteed outcome.

## Next safe development stage
1. Compare the scanner's symbols/prices against HFM demo quotes.
2. Add broker-native price data and symbol mapping for the exact HFM server.
3. Add authenticated bridge communication.
4. Test signal delivery and demo account status without placing orders.
5. Only after extensive testing, separately implement demo-only order execution
   with strict position sizing, max daily loss, max open positions, spread
   checks, duplicate-order prevention and a hard emergency stop.

No live trading is enabled in this release.
