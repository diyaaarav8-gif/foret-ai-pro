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
    distinct
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session

from scanner import scan_all, PAIRS, TIMEFRAME


# =====================================================
# FOREX AI PRO V4.3.0
# =====================================================

APP_VERSION = "4.3.0"
PRODUCT_NAME = "FOREX AI PRO V4.3"

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

TEMPLATES_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)

SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
SECRET_KEY_PERSISTENT = bool(SECRET_KEY)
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

# SQLITE_PATH lets you place the SQLite file on a Render persistent disk
# (for example /var/data/forex_ai_pro.db). DATABASE_URL (Postgres) wins.
SQLITE_PATH = os.getenv("SQLITE_PATH", "").strip()

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if not DATABASE_URL:
    DATABASE_URL = (
        f"sqlite:///{SQLITE_PATH}"
        if SQLITE_PATH
        else "sqlite:///./forex_ai_pro.db"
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
# STORAGE PERSISTENCE CHECK (no secrets are exposed)
# =====================================================

def _path_on_mounted_disk(path):
    """True if an ancestor of path (other than '/') is a mount point."""
    try:
        current = Path(path).resolve().parent
        while str(current) not in ("/", current.anchor):
            if os.path.ismount(str(current)):
                return True
            current = current.parent
    except Exception:
        pass
    return False


def storage_status():
    if not DATABASE_URL.startswith("sqlite"):
        backend, persistent = "postgresql", True
    else:
        backend = "sqlite"
        persistent = bool(SQLITE_PATH) and _path_on_mounted_disk(SQLITE_PATH)

    on_render = bool(os.getenv("RENDER"))
    warnings = []

    if backend == "sqlite" and not persistent:
        warnings.append(
            "Database is a local SQLite file on non-persistent storage. "
            "Accounts and signals will be LOST on redeploy/restart. "
            "Set DATABASE_URL (Render Postgres) or attach a disk and set SQLITE_PATH."
        )
    if not SECRET_KEY_PERSISTENT:
        warnings.append(
            "SECRET_KEY is not set. All users are logged out on every restart."
        )

    return {
        "database_backend": backend,
        "database_persistent": persistent,
        "secret_key_persistent": SECRET_KEY_PERSISTENT,
        "running_on_render": on_render,
        "warnings": warnings
    }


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


def ensure_columns(table, columns):
    """Additive-only migration: add missing columns, never drop/alter data.
    columns: {name: "SQL TYPE [DEFAULT x]"}"""
    from sqlalchemy import inspect, text
    inspector = inspect(engine)
    if table not in inspector.get_table_names():
        return
    existing = {c["name"] for c in inspector.get_columns(table)}
    for name, ddl in columns.items():
        if name not in existing:
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}'))
            logger.info("Migration: added %s.%s", table, name)


def initialize_database():
    Base.metadata.create_all(bind=engine)

    status = storage_status()
    for warning in status["warnings"]:
        logger.warning("PERSISTENCE WARNING: %s", warning)

    try:
        db = SessionLocal()
        try:
            logger.info(
                "Database ready (%s, persistent=%s): %d users, %d signals",
                status["database_backend"],
                status["database_persistent"],
                db.query(User).count(),
                db.query(Signal).count()
            )
        finally:
            db.close()
    except Exception:
        logger.exception("Could not count existing records at startup")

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

    if not user_id:
        raise HTTPException(status_code=401, detail="Please log in")

    user = db.query(User).filter(User.id == user_id).first()

    if not user or not user.active:
        request.session.clear()
        raise HTTPException(
            status_code=401,
            detail="Account unavailable"
        )

    return user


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


def b
