"""
FOREX AI PRO - MT5 bridge monitor (SAFE DRY-RUN ONLY)

This script is a connection/monitoring scaffold for a Windows VPS with MT5
desktop installed. It does NOT send orders. Do not add order_send() until
demo-only account checks, broker symbol mapping, risk limits and extensive
testing have been completed.
"""
import os
import time
import requests

API_BASE = os.getenv("FOREX_AI_API", "http://127.0.0.1:8000")
BRIDGE_TOKEN = os.getenv("BRIDGE_TOKEN", "")
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "60"))

def main():
    print("FOREX AI PRO MT5 bridge monitor — DRY RUN ONLY")
    print("No orders will be placed.")
    while True:
        try:
            response = requests.get(
                f"{API_BASE}/api/health",
                timeout=15
            )
            response.raise_for_status()
            print("API online:", response.json())
            scan = requests.get(f"{API_BASE}/api/scan", timeout=60)
            scan.raise_for_status()
            data = scan.json()
            for row in data.get("results", []):
                if row.get("direction") in ("BUY", "SELL"):
                    print(
                        "SIGNAL ONLY:",
                        row["pair"], row["direction"],
                        "entry", row.get("entry"),
                        "SL", row.get("stop_loss"),
                        "TP", row.get("take_profit")
                    )
            print("DRY RUN complete. No trade submitted.")
        except Exception as exc:
            print("Bridge monitor error:", exc)
        time.sleep(POLL_SECONDS)

if __name__ == "__main__":
    main()
