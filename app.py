import os
from datetime import datetime, timezone
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from scanner import scan_all

app = FastAPI(title="FOREX AI PRO V3.0", version="3.0.0")
app.mount("/static", StaticFiles(directory="static"), name="static")

BRIDGE_TOKEN = os.getenv("BRIDGE_TOKEN", "")

@app.get("/", response_class=HTMLResponse)
def home():
    with open("static/index.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/api/health")
def health():
    return {
        "status": "online",
        "name": "FOREX AI PRO V3.0",
        "utc": datetime.now(timezone.utc).isoformat(),
        "trading_execution": "DISABLED",
    }

@app.get("/api/scan")
def scan():
    return scan_all()

@app.get("/api/bridge/status")
def bridge_status(x_bridge_token: str = Header(default="")):
    if not BRIDGE_TOKEN or x_bridge_token != BRIDGE_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized bridge")
    return {
        "connected": True,
        "execution_enabled": False,
        "message": "Signal monitoring only. No orders can be placed by this build."
    }
