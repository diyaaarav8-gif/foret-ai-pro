
import os
import re
import json
import hmac
import hashlib
import secrets
import logging
import threading

from pathlib import Path
from datetime import datetime, timezone
from contextlib import asynccontextmanager

import requests

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from pydantic import BaseModel, Field, EmailStr

from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    String,
    Boolean,
    DateTime,
    Text,
    ForeignKey,
    distinct,
    inspect as sqlalchemy_inspect
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session

from scanner import scan_all, PAIRS, TIMEFRAME


# =====================================================
# FOREX AI PRO V4.2.0
# =====================================================

APP_VERSION = "5.0.0"
PRODUCT_NAME = "FOREX AI PRO V5.0"

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

TEMPLATES_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)

SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
if not SECRET_KEY:
    SECRET_KEY = secrets.token_urlsafe(48)
    logging.warning(
        "SECRET_KEY is not configured. Sessions may be invalidated after restart. "
        "Set a permanent SECRET_KEY in your deployment environment."
    )

ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()

FREE_DAILY_ALERT_LIMIT = max(
    0, int(os.getenv("FREE_DAILY_ALERT_LIMIT", "3"))
)

SCAN_INTERVAL_SECONDS = max(
    60, int(os.getenv("SCAN_INTERVAL_SECONDS", "60"))
)

SCANNER_ENABLED = (
    os.getenv("SCANNER_ENABLED", "true").lower() == "true"
)

COOKIE_SECURE = (
    os.getenv("COOKIE_SECURE", "false").lower() == "true"
)

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "sqlite:///./forex_ai_pro.db"
)

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://", "postgresql+psycopg://", 1
    )
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )

engine_options = {"pool_pre_ping": True}

if DATABASE_URL.startswith("sqlite"):
    engine_options["connect_args"] = {
        "check_same_thread": False
    }

engine = create_engine(DATABASE_URL, **engine_options)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)

Base = declarative_base()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("forex_ai_pro")


# =====================================================
# DATABASE MODELS
# =====================================================

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), default="user", nullable=False)
    plan = Column(String(20), default="FREE", nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    # Server-side single-device session token; NULL means no active login.
    session_token = Column(String(128), nullable=True, index=True)

    whatsapp_phone = Column(String(40), nullable=True)
    whatsapp_enabled = Column(Boolean, default=False)
    whatsapp_consent = Column(Boolean, default=False)

    telegram_chat_id = Column(String(100), nullable=True)
    telegram_enabled = Column(Boolean, default=False)
    telegram_connect_token = Column(String(100), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)


class Signal(Base):
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True, index=True)
    signal_key = Column(String(255), unique=True, nullable=False, index=True)
    pair = Column(String(30), nullable=False)
    direction = Column(String(20), nullable=False)
    signal_type = Column(String(30), default="CONFIRMED")
    entry = Column(String(50), nullable=True)
    stop_loss = Column(String(50), nullable=True)
    take_profit = Column(String(50), nullable=True)
    timeframe = Column(String(20), nullable=True)
    details = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class NotificationLog(Base):
    __tablename__ = "notification_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    signal_key = Column(String(255), nullable=False)
    channel = Column(String(30), nullable=False)
    status = Column(String(30), nullable=False)
    message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


# =====================================================
# DATABASE HELPERS
# =====================================================

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def initialize_database():
    Base.metadata.create_all(bind=engine)

    # Safe additive migration for existing installations. This preserves all
    # existing users, password hashes, membership data, and other records.
    user_columns = {
        column["name"]
        for column in sqlalchemy_inspect(engine).get_columns("users")
    }
    if "session_token" not in user_columns:
        with engine.begin() as connection:
            connection.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE users ADD COLUMN session_token VARCHAR(128)"
                )
            )

    if ADMIN_EMAIL:
        db = SessionLocal()
        try:
            admin = db.query(User).filter(
                User.email == ADMIN_EMAIL
            ).first()

            if admin:
                admin.role = "admin"
                admin.plan = "VIP"
                db.commit()
        finally:
            db.close()


# =====================================================
# PASSWORD SECURITY
# =====================================================

def hash_password(password):
    salt = secrets.token_hex(16)

    hashed = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        310000
    )

    return salt + "$" + hashed.hex()


def verify_password(password, stored_hash):
    try:
        salt, expected = stored_hash.split("$", 1)

        actual = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            310000
        ).hex()

        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# =====================================================
# AUTHENTICATION
# =====================================================

def get_current_user(request: Request, db: Session):
    user_id = request.session.get("user_id")
    cookie_token = request.session.get("session_token")

    if not user_id or not cookie_token:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Please log in")

    user = db.query(User).filter(User.id == user_id).first()

    if not user or not user.active:
        request.session.clear()
        raise HTTPException(
            status_code=401,
            detail="Account unavailable"
        )

    # The database token is authoritative. A login from any other browser or
    # device replaces it, invalidating every older signed session cookie.
    if not user.session_token or not hmac.compare_digest(
        str(cookie_token), str(user.session_token)
    ):
        request.session.clear()
        raise HTTPException(
            status_code=401,
            detail="Session expired because this account was signed in on another device. Please log in again."
        )

    return user


def establish_user_session(user: User, request: Request, db: Session):
    """Replace the account's active session and sign in this browser."""
    new_token = secrets.token_urlsafe(32)
    user.session_token = new_token
    db.commit()

    request.session.clear()
    request.session["user_id"] = user.id
    request.session["session_token"] = new_token


def require_admin(request: Request, db: Session):
    user = get_current_user(request, db)

    if user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Admin access required"
        )

    return user


def user_public_data(user):
    return {
        "id": user.id,
        "email": user.email,
        "role": user.role,
        "plan": user.plan,
        "active": user.active,
        "status": "Active" if user.active else "Disabled",
        "username": user.email,
        "whatsapp_enabled": bool(user.whatsapp_enabled),
        "whatsapp_phone": user.whatsapp_phone,
        "telegram_enabled": bool(user.telegram_enabled),
        "telegram_connected": bool(user.telegram_chat_id),
        "created_at": (
            user.created_at.isoformat()
            if user.created_at else None
        )
    }


def signal_public_data(item):
    return {
        "id": item.id,
        "pair": item.pair,
        "direction": item.direction,
        "signal_type": item.signal_type,
        "entry": item.entry,
        "stop_loss": item.stop_loss,
        "take_profit": item.take_profit,
        "timeframe": item.timeframe,
        "created_at": (
            item.created_at.isoformat()
            if item.created_at else None
        )
    }


# =====================================================
# REQUEST MODELS
# =====================================================

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class WhatsAppSettings(BaseModel):
    phone: str = Field(min_length=8, max_length=40)
    enabled: bool = False
    consent: bool = False


class NotificationSettings(BaseModel):
    whatsapp_enabled: bool = False
    telegram_enabled: bool = False


class PlanUpdate(BaseModel):
    plan: str


class ActiveUpdate(BaseModel):
    active: bool


# =====================================================
# TELEGRAM CONFIGURATION
# =====================================================

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_BOT_USERNAME = os.getenv(
    "TELEGRAM_BOT_USERNAME", ""
).strip().lstrip("@")
TELEGRAM_WEBHOOK_SECRET = os.getenv(
    "TELEGRAM_WEBHOOK_SECRET", ""
).strip()


def send_telegram(chat_id, message):
    if not TELEGRAM_BOT_TOKEN:
        return False, "Telegram bot token is not configured"

    url = (
        "https://api.telegram.org/"
        f"bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    )

    try:
        response = requests.post(
            url,
            json={"chat_id": chat_id, "text": message},
            timeout=15
        )

        if response.ok:
            return True, "Sent"

        return False, response.text[:500]

    except Exception as exc:
        return False, str(exc)


# =====================================================
# WHATSAPP CONFIGURATION
# =====================================================

WA_ACCESS_TOKEN = os.getenv("WA_ACCESS_TOKEN", "").strip()
WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID", "").strip()
WA_TEMPLATE_NAME = os.getenv("WA_TEMPLATE_NAME", "").strip()
WA_TEMPLATE_LANGUAGE = os.getenv("WA_TEMPLATE_LANGUAGE", "en").strip()
WA_API_VERSION = os.getenv("WA_API_VERSION", "v22.0").strip()


def send_whatsapp(phone, signal):
    if not all([
        WA_ACCESS_TOKEN,
        WA_PHONE_NUMBER_ID,
        WA_TEMPLATE_NAME
    ]):
        return False, "WhatsApp credentials or template are missing"

    url = (
        f"https://graph.facebook.com/{WA_API_VERSION}/"
        f"{WA_PHONE_NUMBER_ID}/messages"
    )

    body_parameters = [
        str(signal.get("pair", "Unknown")),
        str(signal.get("direction", "WAIT")),
        str(signal.get("entry", "N/A")),
        str(signal.get("stop_loss", "N/A")),
        str(signal.get("take_profit", "N/A"))
    ]

    payload = {
        "messaging_product": "whatsapp",
        "to": phone,
        "type": "template",
        "template": {
            "name": WA_TEMPLATE_NAME,
            "language": {"code": WA_TEMPLATE_LANGUAGE},
            "components": [{
                "type": "body",
                "parameters": [
                    {"type": "text", "text": value}
                    for value in body_parameters
                ]
            }]
        }
    }

    headers = {
        "Authorization": f"Bearer {WA_ACCESS_TOKEN}",
        "Content-Type": "application/json"
    }

    try:
        response = requests.post(
            url,
            json=payload,
            headers=headers,
            timeout=20
        )

        if response.ok:
            return True, "Sent"

        return False, response.text[:500]

    except Exception as exc:
        return False, str(exc)


# =====================================================
# SIGNAL MESSAGE FORMAT
# =====================================================

def format_signal_message(signal):
    kind = signal.get("signal_type", "CONFIRMED")

    heading = (
        "EARLY WARNING - NOT CONFIRMED"
        if kind == "EARLY_ENTRY"
        else "NEW FOREX SIGNAL"
    )

    return (
        "FOREX AI PRO V4.2\n\n"
        f"{heading}\n\n"
        f"Pair: {signal.get('pair', 'N/A')}\n"
        f"Direction: {signal.get('direction', 'WAIT')}\n"
        f"Type: {kind}\n"
        f"Timeframe: {signal.get('timeframe', TIMEFRAME)}\n"
        f"Entry: {signal.get('entry', 'N/A')}\n"
        f"Stop Loss: {signal.get('stop_loss', 'N/A')}\n"
        f"Take Profit: {signal.get('take_profit', 'N/A')}\n\n"
        "Analysis only. Verify broker prices and manage risk."
    )


# =====================================================
# SIGNAL STORAGE
# =====================================================

def store_signal(db, signal, signal_type="CONFIRMED"):
    pair = signal.get("pair")
    direction = signal.get("direction")

    if not pair or direction not in ("BUY", "SELL"):
        return False

    timestamp = (
        signal.get("expected_entry_time_utc")
        if signal_type == "EARLY_ENTRY"
        else signal.get("candle_time_utc")
    )

    if not timestamp:
        timestamp = signal.get("entry_time_utc", "")

    signal_key = "|".join([
        signal_type,
        str(pair),
        str(direction),
        str(timestamp)
    ])

    existing = db.query(Signal).filter(
        Signal.signal_key == signal_key
    ).first()

    if existing:
        return False

    record = Signal(
        signal_key=signal_key,
        pair=pair,
        direction=direction,
        signal_type=signal_type,
        entry=str(signal.get("entry", "")),
        stop_loss=str(signal.get("stop_loss", "")),
        take_profit=str(signal.get("take_profit", "")),
        timeframe=str(
            signal.get("timeframe")
            or signal.get("main_timeframe")
            or TIMEFRAME
        ),
        details=json.dumps(signal, default=str)
    )

    db.add(record)

    try:
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False


# =====================================================
# FREE MEMBERSHIP ALERT LIMIT
# =====================================================

def free_user_daily_count(db, user):
    midnight = utc_now().replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    return db.query(
        distinct(NotificationLog.signal_key)
    ).filter(
        NotificationLog.user_id == user.id,
        NotificationLog.status == "sent",
        NotificationLog.created_at >= midnight
    ).count()


# =====================================================
# NOTIFICATION LOGGING
# =====================================================

def log_notification(
    db, user, signal_key, channel, success, message
):
    db.add(NotificationLog(
        user_id=user.id,
        signal_key=signal_key,
        channel=channel,
        status="sent" if success else "failed",
        message=str(message)[:1000]
    ))
    db.commit()


# =====================================================
# NOTIFICATION DISPATCH
# =====================================================

def dispatch_signal_notifications(db, signal, signal_key):
    users = db.query(User).filter(User.active.is_(True)).all()
    message = format_signal_message(signal)

    for user in users:
        if (
            user.plan != "VIP"
            and user.role != "admin"
            and free_user_daily_count(db, user) >= FREE_DAILY_ALERT_LIMIT
        ):
            continue

        if (
            user.whatsapp_enabled
            and user.whatsapp_consent
            and user.whatsapp_phone
        ):
            success, result = send_whatsapp(
                user.whatsapp_phone, signal
            )
            log_notification(
                db, user, signal_key, "whatsapp", success, result
            )

        if user.telegram_enabled and user.telegram_chat_id:
            success, result = send_telegram(
                user.telegram_chat_id, message
            )
            log_notification(
                db, user, signal_key, "telegram", success, result
            )


# =====================================================
# PROCESS SCANNER RESULTS
# =====================================================

def process_scan_result(result):
    if not isinstance(result, dict):
        return

    db = SessionLocal()

    try:
        for signal in result.get("results", []):
            if signal.get("direction") not in ("BUY", "SELL"):
                continue

            if store_signal(db, signal, "CONFIRMED"):
                timestamp = signal.get("candle_time_utc", "")
                key = "|".join([
                    "CONFIRMED",
                    str(signal.get("pair")),
                    str(signal.get("direction")),
                    str(timestamp)
                ])
                dispatch_signal_notifications(db, signal, key)

        for signal in result.get("early_signals", []):
            if signal.get("direction") not in ("BUY", "SELL"):
                continue

            if store_signal(db, signal, "EARLY_ENTRY"):
                timestamp = signal.get(
                    "expected_entry_time_utc", ""
                )
                key = "|".join([
                    "EARLY_ENTRY",
                    str(signal.get("pair")),
                    str(signal.get("direction")),
                    str(timestamp)
                ])
                early_signal = dict(signal)
                early_signal["signal_type"] = "EARLY_ENTRY"
                dispatch_signal_notifications(
                    db, early_signal, key
                )

    except Exception:
        logger.exception("Signal processing failed")
        db.rollback()

    finally:
        db.close()


# =====================================================
# SCANNER CONTROL
# =====================================================

scanner_stop_event = threading.Event()
scan_execution_lock = threading.Lock()


def run_market_scan(force=False):
    if not scan_execution_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="A market scan is already running. Please try again shortly."
        )

    try:
        result = scan_all(force=force)
        process_scan_result(result)
        return result
    finally:
        scan_execution_lock.release()


def background_scanner():
    logger.info("FOREX AI PRO background scanner started")

    while not scanner_stop_event.is_set():
        if SCANNER_ENABLED:
            try:
                # scan_all has its own cache, avoiding unnecessary downloads.
                result = scan_all()
                process_scan_result(result)
            except Exception:
                logger.exception("Background scanner error")

        scanner_stop_event.wait(SCAN_INTERVAL_SECONDS)

    logger.info("FOREX AI PRO background scanner stopped")


# =====================================================
# APPLICATION LIFESPAN
# =====================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()

    scanner_thread = None

    if SCANNER_ENABLED:
        scanner_stop_event.clear()
        scanner_thread = threading.Thread(
            target=background_scanner,
            daemon=True,
            name="forex-ai-scanner"
        )
        scanner_thread.start()

    yield

    scanner_stop_event.set()

    if scanner_thread:
        scanner_thread.join(timeout=5)


# =====================================================
# FASTAPI APPLICATION
# =====================================================

app = FastAPI(
    title=PRODUCT_NAME,
    description="Multi-page Forex analysis, membership and notification platform",
    version=APP_VERSION,
    lifespan=lifespan
)

app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    session_cookie="forex_ai_session",
    max_age=60 * 60 * 24 * 7,
    same_site="lax",
    https_only=COOKIE_SECURE
)

app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static"
)


# =====================================================
# SEPARATE HTML PAGE ROUTING
# =====================================================

def page_response(filename):
    path = TEMPLATES_DIR / filename

    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"Page file not found: templates/{filename}"
        )

    return FileResponse(path, media_type="text/html")


def page_user(request, db):
    return get_current_user(request, db)


def page_admin(request, db):
    return require_admin(request, db)


@app.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    if request.session.get("user_id"):
        try:
            user = get_current_user(request, db)
            if user.role == "admin":
                return RedirectResponse("/admin", status_code=303)
            return RedirectResponse("/dashboard", status_code=303)
        except HTTPException:
            pass

    return RedirectResponse("/login", status_code=303)


@app.get("/login")
def login_page():
    return page_response("login.html")


@app.get("/dashboard")
def dashboard_page(request: Request, db: Session = Depends(get_db)):
    page_user(request, db)
    return page_response("dashboard.html")


@app.get("/scanner")
def scanner_page(request: Request, db: Session = Depends(get_db)):
    page_user(request, db)
    return page_response("scanner.html")


@app.get("/early-entry")
def early_entry_page(request: Request, db: Session = Depends(get_db)):
    page_user(request, db)
    return page_response("early_entry.html")


@app.get("/notifications")
def notifications_page(request: Request, db: Session = Depends(get_db)):
    page_user(request, db)
    return page_response("notifications.html")


@app.get("/history")
def history_page(request: Request, db: Session = Depends(get_db)):
    page_user(request, db)
    return page_response("history.html")


@app.get("/users")
def users_page(request: Request, db: Session = Depends(get_db)):
    page_admin(request, db)
    return page_response("users.html")


@app.get("/admin")
def admin_page(request: Request, db: Session = Depends(get_db)):
    page_admin(request, db)
    return RedirectResponse("/users", status_code=303)


# =====================================================
# PWA FILES
# =====================================================

@app.get("/manifest.json")
def web_app_manifest():
    path = BASE_DIR / "manifest.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Manifest not found")
    return FileResponse(
        path,
        media_type="application/manifest+json"
    )


@app.get("/service-worker.js")
def service_worker():
    path = BASE_DIR / "service-worker.js"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Service worker not found")
    return FileResponse(
        path,
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"}
    )


@app.get("/icon.svg")
def app_icon():
    path = BASE_DIR / "icon.svg"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Icon not found")
    return FileResponse(path, media_type="image/svg+xml")


# =====================================================
# REGISTRATION
# =====================================================

@app.post("/api/register")
def register(
    data: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db)
):
    email = str(data.email).strip().lower()

    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="Email already registered")

    role = (
        "admin"
        if ADMIN_EMAIL and email == ADMIN_EMAIL
        else "user"
    )

    user = User(
        email=email,
        password_hash=hash_password(data.password),
        role=role,
        plan="VIP" if role == "admin" else "FREE"
    )

    db.add(user)

    try:
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=409, detail="Could not create account")

    establish_user_session(user, request, db)

    return {
        "status": "registered",
        "user": user_public_data(user)
    }


# =====================================================
# LOGIN / LOGOUT / ACCOUNT
# =====================================================

@app.post("/api/login")
def login(
    data: LoginRequest,
    request: Request,
    db: Session = Depends(get_db)
):
    email = str(data.email).strip().lower()

    user = db.query(User).filter(User.email == email).first()

    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(
            status_code=401,
            detail="Incorrect email or password"
        )

    if not user.active:
        raise HTTPException(
            status_code=403,
            detail="Account is disabled"
        )

    establish_user_session(user, request, db)

    return {
        "status": "logged_in",
        "user": user_public_data(user)
    }


@app.post("/api/logout")
def logout(
    request: Request,
    db: Session = Depends(get_db)
):
    user_id = request.session.get("user_id")
    cookie_token = request.session.get("session_token")

    # A stale device must never be able to revoke the newer device's session.
    if user_id and cookie_token:
        user = db.query(User).filter(User.id == user_id).first()
        if user and user.session_token and hmac.compare_digest(
            str(cookie_token), str(user.session_token)
        ):
            user.session_token = None
            db.commit()

    request.session.clear()
    return {"status": "logged_out"}


@app.get("/api/me")
def my_account(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    return {"user": user_public_data(user)}


# =====================================================
# USER DASHBOARD DATA
# =====================================================

@app.get("/api/dashboard/overview")
def dashboard_overview(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    total_signals = db.query(Signal).count()
    confirmed = db.query(Signal).filter(
        Signal.signal_type == "CONFIRMED"
    ).count()
    early = db.query(Signal).filter(
        Signal.signal_type == "EARLY_ENTRY"
    ).count()

    return {
        "user": user_public_data(user),
        "total_signals": total_signals,
        "confirmed_signals": confirmed,
        "early_signals": early,
        "timeframe": TIMEFRAME,
        "pairs_monitored": len(PAIRS),
        "scanner_enabled": SCANNER_ENABLED,
        "execution_enabled": False,
        "mode": "ANALYSIS ONLY"
    }


# =====================================================
# NOTIFICATION PREFERENCES
# =====================================================

@app.put("/api/notifications/preferences")
def update_notification_preferences(
    data: NotificationSettings,
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    user.whatsapp_enabled = data.whatsapp_enabled
    user.telegram_enabled = data.telegram_enabled

    db.commit()

    return {
        "status": "updated",
        "whatsapp_enabled": user.whatsapp_enabled,
        "telegram_enabled": user.telegram_enabled
    }


@app.put("/api/notifications/whatsapp")
def update_whatsapp(
    data: WhatsAppSettings,
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    phone = (
        data.phone.strip()
        .replace(" ", "")
        .replace("-", "")
    )

    if not re.fullmatch(r"\+?[1-9]\d{7,14}", phone):
        raise HTTPException(
            status_code=400,
            detail="Use an international phone number, for example +2348012345678"
        )

    if data.enabled and not data.consent:
        raise HTTPException(
            status_code=400,
            detail="Consent is required before WhatsApp alerts can be enabled"
        )

    user.whatsapp_phone = phone
    user.whatsapp_enabled = data.enabled
    user.whatsapp_consent = data.consent

    db.commit()

    return {
        "status": "updated",
        "whatsapp_enabled": user.whatsapp_enabled
    }


# =====================================================
# TELEGRAM CONNECTION
# =====================================================

@app.post("/api/notifications/telegram/connect")
def telegram_connect(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    if not TELEGRAM_BOT_USERNAME:
        raise HTTPException(
            status_code=503,
            detail="Telegram bot username is not configured"
        )

    token = secrets.token_urlsafe(24)
    user.telegram_connect_token = token
    db.commit()

    return {
        "status": "waiting_for_telegram",
        "bot_link": f"https://t.me/{TELEGRAM_BOT_USERNAME}?start={token}",
        "instructions": "Open the bot link and press Start."
    }


@app.post("/api/telegram/webhook")
async def telegram_webhook(request: Request):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_WEBHOOK_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Telegram webhook not configured"
        )

    supplied_secret = request.headers.get(
        "x-telegram-bot-api-secret-token", ""
    )

    if not hmac.compare_digest(
        supplied_secret, TELEGRAM_WEBHOOK_SECRET
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid webhook secret"
        )

    update = await request.json()
    message = update.get("message", {})
    text_message = message.get("text", "")
    chat_id = message.get("chat", {}).get("id")

    if not text_message.startswith("/start ") or not chat_id:
        return {"ok": True}

    token = text_message.split(" ", 1)[1].strip()
    db = SessionLocal()

    try:
        user = db.query(User).filter(
            User.telegram_connect_token == token
        ).first()

        if user:
            user.telegram_chat_id = str(chat_id)
            user.telegram_connect_token = None
            user.telegram_enabled = True
            db.commit()

            send_telegram(
                str(chat_id),
                "Your FOREX AI PRO Telegram alerts are now connected."
            )
    finally:
        db.close()

    return {"ok": True}


# =====================================================
# LIVE SCANNER
# Authenticated users can view scans; admin is not required.
# =====================================================

@app.get("/api/scan")
def scan(
    request: Request,
    force: bool = False,
    db: Session = Depends(get_db)
):
    get_current_user(request, db)

    try:
        return run_market_scan(force=force)
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Manual scan failed")
        raise HTTPException(
            status_code=500,
            detail=f"Scanner error: {str(error)}"
        )


# =====================================================
# LIVE SIGNALS
# =====================================================

@app.get("/api/signals")
def live_signals(
    request: Request,
    limit: int = 50,
    signal_type: str = "",
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    limit = max(1, min(limit, 100))

    if user.plan != "VIP" and user.role != "admin":
        limit = min(limit, 3)

    query = db.query(Signal)

    if signal_type:
        normalized_type = signal_type.upper()
        if normalized_type not in ("CONFIRMED", "EARLY_ENTRY"):
            raise HTTPException(
                status_code=400,
                detail="Invalid signal_type"
            )
        query = query.filter(Signal.signal_type == normalized_type)

    signals = query.order_by(
        Signal.created_at.desc()
    ).limit(limit).all()

    return {
        "plan": user.plan,
        "limit": limit,
        "signals": [signal_public_data(item) for item in signals]
    }


@app.get("/api/early-entry")
def early_entry_signals(
    request: Request,
    limit: int = 50,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    limit = max(1, min(limit, 100))

    if user.plan != "VIP" and user.role != "admin":
        limit = min(limit, 3)

    records = db.query(Signal).filter(
        Signal.signal_type == "EARLY_ENTRY"
    ).order_by(
        Signal.created_at.desc()
    ).limit(limit).all()

    return {
        "plan": user.plan,
        "signals": [signal_public_data(item) for item in records]
    }


# =====================================================
# SIGNAL HISTORY
# =====================================================

@app.get("/api/history")
def signal_history(
    request: Request,
    limit: int = 100,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    limit = max(1, min(limit, 200))

    if user.plan != "VIP" and user.role != "admin":
        limit = min(limit, 3)

    records = db.query(Signal).order_by(
        Signal.created_at.desc()
    ).limit(limit).all()

    return {
        "plan": user.plan,
        "history": [signal_public_data(item) for item in records]
    }


# =====================================================
# NOTIFICATION HISTORY
# =====================================================

@app.get("/api/notifications/history")
def notification_history(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    records = db.query(NotificationLog).filter(
        NotificationLog.user_id == user.id
    ).order_by(
        NotificationLog.created_at.desc()
    ).limit(100).all()

    return {
        "notifications": [
            {
                "channel": item.channel,
                "status": item.status,
                "message": item.message,
                "created_at": (
                    item.created_at.isoformat()
                    if item.created_at else None
                )
            }
            for item in records
        ]
    }


# =====================================================
# ADMIN DASHBOARD OVERVIEW
# =====================================================

@app.get("/api/admin/overview")
def admin_overview(
    request: Request,
    db: Session = Depends(get_db)
):
    require_admin(request, db)

    total_users = db.query(User).count()
    active_users = db.query(User).filter(
        User.active.is_(True)
    ).count()
    vip_users = db.query(User).filter(
        User.plan == "VIP"
    ).count()
    total_admins = db.query(User).filter(
        User.role == "admin"
    ).count()
    total_signals = db.query(Signal).count()
    total_notifications = db.query(NotificationLog).count()

    return {
        "total_users": total_users,
        "active_users": active_users,
        "free_users": total_users - vip_users,
        "vip_users": vip_users,
        "total_admins": total_admins,
        "total_signals": total_signals,
        "total_notifications": total_notifications,
        "scanner_enabled": SCANNER_ENABLED,
        "system_status": "ONLINE",
        "execution_enabled": False
    }


# =====================================================
# ADMIN USER MANAGEMENT
# =====================================================

@app.get("/api/admin/users")
def admin_users(
    request: Request,
    db: Session = Depends(get_db)
):
    require_admin(request, db)

    users = db.query(User).order_by(
        User.created_at.desc()
    ).limit(500).all()

    return {
        "users": [user_public_data(user) for user in users]
    }


@app.put("/api/admin/users/{user_id}/plan")
def admin_update_plan(
    user_id: int,
    data: PlanUpdate,
    request: Request,
    db: Session = Depends(get_db)
):
    require_admin(request, db)

    plan = data.plan.upper()

    if plan not in ("FREE", "VIP"):
        raise HTTPException(
            status_code=400,
            detail="Plan must be FREE or VIP"
        )

    user = db.query(User).filter(User.id == user_id).first()

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if user.role == "admin" and plan != "VIP":
        raise HTTPException(
            status_code=400,
            detail="Admin accounts must retain VIP access"
        )

    user.plan = plan
    db.commit()

    return {
        "status": "updated",
        "user": user_public_data(user)
    }


@app.put("/api/admin/users/{user_id}/active")
def admin_update_active(
    user_id: int,
    data: ActiveUpdate,
    request: Request,
    db: Session = Depends(get_db)
):
    admin = require_admin(request, db)

    user = db.query(User).filter(User.id == user_id).first()

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if user.id == admin.id:
        raise HTTPException(
            status_code=400,
            detail="You cannot disable your own admin account"
        )

    user.active = data.active
    db.commit()

    return {
        "status": "updated",
        "user": user_public_data(user)
    }


# =====================================================
# ADMIN NOTIFICATION LOGS
# =====================================================

@app.get("/api/admin/logs")
def admin_logs(
    request: Request,
    limit: int = 100,
    db: Session = Depends(get_db)
):
    require_admin(request, db)

    limit = max(1, min(limit, 500))

    records = db.query(NotificationLog).order_by(
        NotificationLog.created_at.desc()
    ).limit(limit).all()

    return {
        "logs": [
            {
                "id": item.id,
                "user_id": item.user_id,
                "signal_key": item.signal_key,
                "channel": item.channel,
                "status": item.status,
                "message": item.message,
                "created_at": (
                    item.created_at.isoformat()
                    if item.created_at else None
                )
            }
            for item in records
        ]
    }


# =====================================================
# SYSTEM HEALTH
# =====================================================

@app.get("/api/health")
def health():
    now = datetime.now(timezone.utc)

    return {
        "status": "online",
        "name": PRODUCT_NAME,
        "version": APP_VERSION,
        "utc": now.isoformat(),
        "timeframe": TIMEFRAME,
        "pairs_monitored": len(PAIRS),
        "execution_enabled": False,
        "trading_execution": "DISABLED",
        "mode": "ANALYSIS ONLY",
        "data_source": "Yahoo Finance",
        "scanner_enabled": SCANNER_ENABLED
    }


@app.get("/api/info")
def system_info():
    return {
        "product": PRODUCT_NAME,
        "version": APP_VERSION,
        "pairs": list(PAIRS),
        "total_pairs": len(PAIRS),
        "timeframe": TIMEFRAME,
        "scanner": "ACTIVE" if SCANNER_ENABLED else "DISABLED",
        "execution": "DISABLED",
        "mode": "INDEPENDENT SIGNAL GENERATION",
        "market_data": "Yahoo Finance",
        "timezone": "Africa/Lagos",
        "membership": ["FREE", "VIP"],
        "notifications": ["WHATSAPP", "TELEGRAM"],
        "pages": [
            "/login",
            "/dashboard",
            "/scanner",
            "/early-entry",
            "/notifications",
            "/history",
            "/users",
            "/admin"
        ]
    }


@app.get("/api")
def api_status():
    return {
        "message": f"{PRODUCT_NAME} API is running",
        "status": "online",
        "version": APP_VERSION,
        "execution_enabled": False
    }
