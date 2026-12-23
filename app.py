
import os
import re
import json
import hmac
import hashlib
import secrets
import logging
import threading
import time

from pathlib import Path
from datetime import datetime, timezone, timedelta
from contextlib import asynccontextmanager
from urllib.parse import urlencode
from typing import Optional

import requests

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from pydantic import BaseModel, Field, EmailStr

from sqlalchemy import (
    create_engine, Column, Integer, String, Boolean, Float,
    DateTime, Text, ForeignKey, distinct, inspect, text, or_
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session

from scanner import scan_all, PAIRS, TIMEFRAME
from trade_rules import MAX_TRADE_DURATION_SECONDS, trade_exit_deadline


# =====================================================
# FOREX AI PRO V5.1.2
# =====================================================

APP_VERSION = "5.1.2"
PRODUCT_NAME = "FOREX AI PRO V5"

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

TEMPLATES_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("forex_ai_pro")

SECRET_KEY = os.getenv("SECRET_KEY", "").strip()

if not SECRET_KEY:
    SECRET_KEY = secrets.token_urlsafe(48)
    logger.warning(
        "SECRET_KEY missing. Configure a permanent SECRET_KEY in Render."
    )

ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()

SCAN_INTERVAL_SECONDS = max(
    60, int(os.getenv("SCAN_INTERVAL_SECONDS", "60"))
)

SCANNER_ENABLED = os.getenv(
    "SCANNER_ENABLED", "true"
).lower() == "true"

COOKIE_SECURE = os.getenv(
    "COOKIE_SECURE", "true"
).lower() == "true"

FREE_TRIAL_DAYS = 3
FREE_ANALYSIS_PAIR_LIMIT = 3
OUTCOME_CHECK_MINUTES = 5

VIP_PRICES_NGN = {
    7: 7000,
    30: 25000,
    90: 65000,
    180: 120000,
    365: 220000
}

DATABASE_URL = os.getenv(
    "DATABASE_URL", "sqlite:///./forex_ai_pro.db"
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
    session_token = Column(String(128), nullable=True, index=True)

    first_name = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True)
    username = Column(String(40), nullable=True, index=True)
    google_sub = Column(String(255), nullable=True, index=True)
    referral_code = Column(String(32), nullable=True, index=True)
    referred_by = Column(String(32), nullable=True)

    trial_started_at = Column(DateTime, nullable=True)
    vip_expires_at = Column(DateTime, nullable=True)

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

    outcome = Column(String(20), default="PENDING", nullable=False)
    outcome_checked_at = Column(DateTime, nullable=True)
    outcome_note = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class OTCOptionContractRecord(Base):
    """Persistent identity and contract terms for verified OTC options."""
    __tablename__ = "otc_option_contracts"

    id = Column(Integer, primary_key=True, index=True)
    contract_id = Column(String(160), unique=True, nullable=False, index=True)
    provider = Column(String(100), nullable=False)
    underlying = Column(String(12), nullable=False, index=True)
    option_type = Column(String(8), nullable=False)
    strike = Column(Float, nullable=False)
    expiry = Column(DateTime(timezone=True), nullable=False, index=True)
    notional = Column(Float, nullable=False)
    quote_currency = Column(String(12), default="USD", nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class OTCOptionQuoteSnapshot(Base):
    """Immutable quote snapshots; never overwrite historical quote evidence."""
    __tablename__ = "otc_option_quote_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    contract_id = Column(
        String(160),
        ForeignKey("otc_option_contracts.contract_id"),
        nullable=False,
        index=True
    )
    bid = Column(Float, nullable=False)
    ask = Column(Float, nullable=False)
    source = Column(String(100), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class OTCOptionSignalRecord(Base):
    """Contract-specific signal with the exact quote and risk levels used."""
    __tablename__ = "otc_option_signals"

    id = Column(Integer, primary_key=True, index=True)
    signal_key = Column(String(200), unique=True, nullable=False, index=True)
    contract_id = Column(
        String(160),
        ForeignKey("otc_option_contracts.contract_id"),
        nullable=False,
        index=True
    )
    action = Column(String(20), nullable=False)  # BUY_CALL / BUY_PUT / WAIT
    confidence = Column(Float, nullable=True)
    quote_snapshot_id = Column(
        Integer,
        ForeignKey("otc_option_quote_snapshots.id"),
        nullable=True
    )
    entry_premium = Column(Float, nullable=True)
    target_premium = Column(Float, nullable=True)
    invalidation_premium = Column(Float, nullable=True)
    rationale = Column(Text, nullable=True)
    status = Column(String(20), default="PENDING", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class PaperOptionTrade(Base):
    """Paper-only trade ledger. No broker order fields or credentials."""
    __tablename__ = "paper_option_trades"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    signal_id = Column(
        Integer,
        ForeignKey("otc_option_signals.id"),
        nullable=True
    )
    contract_id = Column(
        String(160),
        ForeignKey("otc_option_contracts.contract_id"),
        nullable=False,
        index=True
    )
    side = Column(String(12), nullable=False)  # BUY only in initial paper mode
    quantity = Column(Float, nullable=False)
    entry_premium = Column(Float, nullable=False)
    exit_premium = Column(Float, nullable=True)
    estimated_pnl = Column(Float, nullable=True)
    state = Column(String(20), default="OPEN", nullable=False)
    opened_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    closed_at = Column(DateTime, nullable=True)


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
# DATABASE INITIALIZATION AND MIGRATIONS
# =====================================================

def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def add_missing_columns(table_name, columns):
    inspector = inspect(engine)

    if not inspector.has_table(table_name):
        return

    existing = {
        item["name"]
        for item in inspector.get_columns(table_name)
    }

    with engine.begin() as connection:
        for name, sql_type in columns.items():
            if name not in existing:
                connection.execute(text(
                    f"ALTER TABLE {table_name} "
                    f"ADD COLUMN {name} {sql_type}"
                ))


def generate_referral_code(db):
    for _ in range(30):
        code = secrets.token_hex(5).upper()

        exists = db.query(User).filter(
            User.referral_code == code
        ).first()

        if not exists:
            return code

    raise RuntimeError("Could not generate unique referral code")


def initialize_database():
    Base.metadata.create_all(bind=engine)

    # Add all fields used by the current models.
    add_missing_columns("users", {
        "email": "VARCHAR(255)",
        "password_hash": "VARCHAR(255)",
        "role": "VARCHAR(20) DEFAULT 'user'",
        "plan": "VARCHAR(20) DEFAULT 'FREE'",
        "active": "BOOLEAN DEFAULT TRUE",
        "session_token": "VARCHAR(128)",
        "first_name": "VARCHAR(100)",
        "last_name": "VARCHAR(100)",
        "username": "VARCHAR(40)",
        "google_sub": "VARCHAR(255)",
        "referral_code": "VARCHAR(32)",
        "referred_by": "VARCHAR(32)",
        "trial_started_at": "TIMESTAMP",
        "vip_expires_at": "TIMESTAMP",
        "whatsapp_phone": "VARCHAR(40)",
        "whatsapp_enabled": "BOOLEAN DEFAULT FALSE",
        "whatsapp_consent": "BOOLEAN DEFAULT FALSE",
        "telegram_chat_id": "VARCHAR(100)",
        "telegram_enabled": "BOOLEAN DEFAULT FALSE",
        "telegram_connect_token": "VARCHAR(100)",
        "created_at": "TIMESTAMP"
    })

    add_missing_columns("signals", {
        "signal_key": "VARCHAR(255)",
        "pair": "VARCHAR(30)",
        "direction": "VARCHAR(20)",
        "signal_type": "VARCHAR(30) DEFAULT 'CONFIRMED'",
        "entry": "VARCHAR(50)",
        "stop_loss": "VARCHAR(50)",
        "take_profit": "VARCHAR(50)",
        "timeframe": "VARCHAR(20)",
        "details": "TEXT",
        "outcome": "VARCHAR(20) DEFAULT 'PENDING'",
        "outcome_checked_at": "TIMESTAMP",
        "outcome_note": "TEXT",
        "created_at": "TIMESTAMP"
    })

    add_missing_columns("notification_logs", {
        "user_id": "INTEGER",
        "signal_key": "VARCHAR(255)",
        "channel": "VARCHAR(30)",
        "status": "VARCHAR(30)",
        "message": "TEXT",
        "created_at": "TIMESTAMP"
    })

    db = SessionLocal()

    try:
        users = db.query(User).all()

        for user in users:
            if not user.username:
                base = (
                    user.email.split("@")[0]
                    if user.email else "member"
                ).lower()

                base = re.sub(
                    r"[^a-z0-9_]", "", base
                )[:25] or "member"

                candidate = base
                suffix = 1

                while db.query(User).filter(
                    User.username == candidate,
                    User.id != user.id
                ).first():
                    suffix += 1
                    candidate = f"{base[:25]}{suffix}"

                user.username = candidate

            if not user.referral_code:
                user.referral_code = generate_referral_code(db)

            if not user.trial_started_at:
                user.trial_started_at = (
                    user.created_at or utc_now()
                )

            if ADMIN_EMAIL and user.email:
                if user.email.lower() == ADMIN_EMAIL:
                    user.role = "admin"
                    user.plan = "VIP"
                    user.vip_expires_at = None

        db.commit()

    except Exception:
        db.rollback()
        logger.exception("Database migration failed")
        raise

    finally:
        db.close()

    # Create indexes only after legacy data has been populated.
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE INDEX IF NOT EXISTS "
            "ix_users_username ON users (username)"
        ))

        connection.execute(text(
            "CREATE INDEX IF NOT EXISTS "
            "ix_users_referral ON users (referral_code)"
        ))

        connection.execute(text(
            "CREATE INDEX IF NOT EXISTS "
            "ix_signals_created_at ON signals (created_at)"
        ))


# =====================================================
# PASSWORDS AND GOOGLE IDENTITY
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


def verify_google_identity(id_token):
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=503,
            detail="Google verification is not configured. Set GOOGLE_CLIENT_ID."
        )

    try:
        response = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": id_token},
            timeout=12
        )

        response.raise_for_status()
        info = response.json()

        if info.get("aud") != GOOGLE_CLIENT_ID:
            raise ValueError("Google client ID mismatch")

        if info.get("iss") not in (
            "accounts.google.com",
            "https://accounts.google.com"
        ):
            raise ValueError("Invalid Google token issuer")

        if info.get("email_verified") not in (True, "true"):
            raise ValueError("Google email is not verified")

        if not info.get("email") or not info.get("sub"):
            raise ValueError("Incomplete Google identity")

        return {
            "email": info["email"].strip().lower(),
            "google_sub": info["sub"]
        }

    except HTTPException:
        raise

    except Exception:
        logger.exception("Google verification failed")
        raise HTTPException(
            status_code=401,
            detail="Google account verification failed."
        )


# =====================================================
# MEMBERSHIP AND ACCESS
# =====================================================

def trial_expired(user):
    if user.role == "admin":
        return False

    if user.plan == "VIP":
        return bool(
            user.vip_expires_at
            and user.vip_expires_at <= utc_now()
        )

    started = user.trial_started_at or user.created_at

    if not started:
        return True

    return utc_now() >= started + timedelta(
        days=FREE_TRIAL_DAYS
    )


def has_signal_access(user):
    if user.role == "admin":
        return True

    if user.plan == "VIP":
        return (
            not user.vip_expires_at
            or user.vip_expires_at > utc_now()
        )

    return not trial_expired(user)


def require_signal_access(user):
    if not has_signal_access(user):
        raise HTTPException(
            status_code=403,
            detail="Your free trial has ended. Upgrade to VIP to access AI signals."
        )


def get_current_user(request, db):
    user_id = request.session.get("user_id")
    cookie_token = request.session.get("session_token")

    if not user_id or not cookie_token:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Please log in")

    user = db.query(User).filter(
        User.id == user_id
    ).first()

    if not user or not user.active:
        request.session.clear()
        raise HTTPException(
            status_code=401,
            detail="Account unavailable"
        )

    if not user.session_token or not hmac.compare_digest(
        str(cookie_token), str(user.session_token)
    ):
        request.session.clear()
        raise HTTPException(
            status_code=401,
            detail="Session expired. Please log in again."
        )

    return user


def establish_user_session(user, request, db):
    token = secrets.token_urlsafe(32)

    user.session_token = token
    db.commit()

    request.session.clear()
    request.session["user_id"] = user.id
    request.session["session_token"] = token


def require_admin(request, db):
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
        "username": user.username or "member",
        "first_name": user.first_name,
        "last_name": user.last_name,
        "role": user.role,
        "plan": user.plan,
        "active": user.active,
        "status": "Active" if user.active else "Disabled",
        "trial_expired": trial_expired(user),
        "trial_days": FREE_TRIAL_DAYS,
        "signal_access": has_signal_access(user),
        "referral_code": user.referral_code,
        "referred_by": user.referred_by,
        "vip_expires_at": (
            user.vip_expires_at.isoformat()
            if user.vip_expires_at else None
        ),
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
        "outcome": item.outcome or "PENDING",
        "outcome_checked_at": (
            item.outcome_checked_at.isoformat()
            if item.outcome_checked_at else None
        ),
        "outcome_note": item.outcome_note,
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
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    username: str = Field(min_length=3, max_length=40)
    google_id_token: str = Field(min_length=20)
    referral_code: Optional[str] = None


class LoginRequest(BaseModel):
    email: Optional[EmailStr] = None
    username: Optional[str] = None
    password: str = Field(min_length=1, max_length=128)


class WhatsAppSettings(BaseModel):
    phone: str = Field(min_length=8, max_length=40)
    enabled: bool = False
    consent: bool = False


class NotificationSettings(BaseModel):
    whatsapp_enabled: bool = False
    telegram_enabled: bool = False


class PlanUpdate(BaseModel):
    plan: str
    days: Optional[int] = None


class ActiveUpdate(BaseModel):
    active: bool


class ScannerUpdate(BaseModel):
    enabled: bool


# =====================================================
# TELEGRAM AND WHATSAPP
# =====================================================

TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN", ""
).strip()

TELEGRAM_BOT_USERNAME = os.getenv(
    "TELEGRAM_BOT_USERNAME", ""
).strip().lstrip("@")

TELEGRAM_WEBHOOK_SECRET = os.getenv(
    "TELEGRAM_WEBHOOK_SECRET", ""
).strip()

WA_ACCESS_TOKEN = os.getenv("WA_ACCESS_TOKEN", "").strip()
WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID", "").strip()
WA_TEMPLATE_NAME = os.getenv("WA_TEMPLATE_NAME", "").strip()
WA_TEMPLATE_LANGUAGE = os.getenv(
    "WA_TEMPLATE_LANGUAGE", "en"
).strip()

WA_API_VERSION = os.getenv(
    "WA_API_VERSION", "v22.0"
).strip()


def send_telegram(chat_id, message):
    if not TELEGRAM_BOT_TOKEN:
        return False, "Telegram bot token is not configured"

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_BOT_TOKEN}/sendMessage"
    )

    try:
        response = requests.post(
            url,
            json={"chat_id": chat_id, "text": message},
            timeout=15
        )

        return (
            (True, "Sent")
            if response.ok
            else (False, response.text[:500])
        )

    except Exception as exc:
        return False, str(exc)


def send_whatsapp(phone, signal):
    if not all([
        WA_ACCESS_TOKEN,
        WA_PHONE_NUMBER_ID,
        WA_TEMPLATE_NAME
    ]):
        return False, "WhatsApp configuration is incomplete"

    url = (
        f"https://graph.facebook.com/{WA_API_VERSION}/"
        f"{WA_PHONE_NUMBER_ID}/messages"
    )

    values = [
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
                    for value in values
                ]
            }]
        }
    }

    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {WA_ACCESS_TOKEN}",
                "Content-Type": "application/json"
            },
            timeout=20
        )

        return (
            (True, "Sent")
            if response.ok
            else (False, response.text[:500])
        )

    except Exception as exc:
        return False, str(exc)


def format_signal_message(signal):
    kind = signal.get("signal_type", "CONFIRMED")

    heading = (
        "EARLY WARNING - NOT CONFIRMED"
        if kind == "EARLY_ENTRY"
        else "NEW FOREX SIGNAL"
    )

    return (
        "FOREX AI PRO V5\n\n"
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
# NOTIFICATION LOGGING
# =====================================================

def log_notification(db, user, signal_key, channel, success, message):
    db.add(NotificationLog(
        user_id=user.id,
        signal_key=signal_key,
        channel=channel,
        status="sent" if success else "failed",
        message=str(message)[:1000]
    ))

    db.commit()


def send_trial_expired_notice(db, user):
    notice_key = f"TRIAL_EXPIRED_NOTICE:{user.id}"

    already_attempted = db.query(NotificationLog).filter(
        NotificationLog.user_id == user.id,
        NotificationLog.signal_key == notice_key
    ).first()

    if already_attempted:
        return

    message = (
        "A signal is dropped. Upgrade to VIP to access AI signal details."
    )

    if user.telegram_enabled and user.telegram_chat_id:
        ok, result = send_telegram(
            user.telegram_chat_id, message
        )

        log_notification(
            db, user, notice_key, "telegram", ok, result
        )

    elif user.whatsapp_enabled and user.whatsapp_consent:
        log_notification(
            db, user, notice_key, "whatsapp", False,
            "Expiry notice requires an approved WhatsApp template."
        )


def dispatch_signal_notifications(db, signal, signal_key):
    users = db.query(User).filter(
        User.active.is_(True)
    ).all()

    message = format_signal_message(signal)

    for user in users:
        if not has_signal_access(user):
            send_trial_expired_notice(db, user)
            continue

        if (
            user.whatsapp_enabled
            and user.whatsapp_consent
            and user.whatsapp_phone
        ):
            ok, result = send_whatsapp(
                user.whatsapp_phone, signal
            )

            log_notification(
                db, user, signal_key, "whatsapp", ok, result
            )

        if user.telegram_enabled and user.telegram_chat_id:
            ok, result = send_telegram(
                user.telegram_chat_id, message
            )

            log_notification(
                db, user, signal_key, "telegram", ok, result
            )


# =====================================================
# SIGNAL STORAGE AND SCANNER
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
    ) or signal.get("entry_time_utc", "")

    if not timestamp:
        timestamp = signal.get("timestamp", "")

    signal_key = "|".join([
        signal_type,
        str(pair),
        str(direction),
        str(timestamp)
    ])

    if db.query(Signal).filter(
        Signal.signal_key == signal_key
    ).first():
        return False

    db.add(Signal(
        signal_key=signal_key,
        pair=str(pair),
        direction=str(direction),
        signal_type=signal_type,
        entry=str(signal.get("entry", "")),
        stop_loss=str(signal.get("stop_loss", "")),
        take_profit=str(signal.get("take_profit", "")),
        timeframe=str(
            signal.get("timeframe")
            or signal.get("main_timeframe")
            or TIMEFRAME
        ),
        details=json.dumps(signal, default=str),
        outcome="PENDING"
    ))

    try:
        db.commit()
        return True

    except Exception:
        db.rollback()
        logger.exception("Could not store signal")
        return False


def process_scan_result(result):
    if not isinstance(result, dict):
        logger.warning("Scanner returned an unexpected result")
        return

    db = SessionLocal()

    try:
        confirmed = (
            result.get("results")
            or result.get("confirmed_signals")
            or []
        )

        early = (
            result.get("early_signals")
            or result.get("early_entries")
            or []
        )

        for signal in confirmed:
            if not isinstance(signal, dict):
                continue

            if store_signal(db, signal, "CONFIRMED"):
                key = "|".join([
                    "CONFIRMED",
                    str(signal.get("pair")),
                    str(signal.get("direction")),
                    str(
                        signal.get("candle_time_utc")
                        or signal.get("entry_time_utc", "")
                    )
                ])

                dispatch_signal_notifications(
                    db, signal, key
                )

        for signal in early:
            if not isinstance(signal, dict):
                continue

            if store_signal(db, signal, "EARLY_ENTRY"):
                early_signal = dict(signal)
                early_signal["signal_type"] = "EARLY_ENTRY"

                key = "|".join([
                    "EARLY_ENTRY",
                    str(signal.get("pair")),
                    str(signal.get("direction")),
                    str(
                        signal.get("expected_entry_time_utc")
                        or signal.get("entry_time_utc", "")
                    )
                ])

                dispatch_signal_notifications(
                    db, early_signal, key
                )

    except Exception:
        logger.exception("Signal processing failed")
        db.rollback()

    finally:
        db.close()


scanner_stop_event = threading.Event()
scan_execution_lock = threading.Lock()
scanner_status_lock = threading.Lock()

scanner_enabled = SCANNER_ENABLED
last_scan_at = None
last_scan_error = None


def call_scanner(force=False):
    """
    Supports scanners that accept force=True and scanners
    whose scan_all() function has no force parameter.
    """
    if force:
        try:
            return scan_all(force=True)
        except TypeError as exc:
            if "force" not in str(exc):
                raise
            return scan_all()

    return scan_all()


def run_market_scan(force=False):
    global last_scan_at, last_scan_error

    if not scan_execution_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="A market scan is already running."
        )

    try:
        result = call_scanner(force=force)
        process_scan_result(result)

        last_scan_at = utc_now()
        last_scan_error = None

        return result

    except Exception as exc:
        last_scan_error = str(exc)
        logger.exception("Market scan failed")
        raise

    finally:
        scan_execution_lock.release()


def background_scanner():
    global last_scan_at, last_scan_error

    logger.info("FOREX AI PRO scanner started")

    while not scanner_stop_event.is_set():
        if scanner_enabled:
            try:
                if scan_execution_lock.acquire(blocking=False):
                    try:
                        result = call_scanner()
                        process_scan_result(result)

                        last_scan_at = utc_now()
                        last_scan_error = None

                    finally:
                        scan_execution_lock.release()

            except Exception as exc:
                last_scan_error = str(exc)
                logger.exception("Background scanner error")

        scanner_stop_event.wait(SCAN_INTERVAL_SECONDS)

    logger.info("FOREX AI PRO scanner stopped")


# =====================================================
# YAHOO FINANCE CANDLES
# =====================================================

def yahoo_candles(pair, start_time, end_time):
    if start_time.tzinfo is None:
        start_time = start_time.replace(tzinfo=timezone.utc)

    if end_time.tzinfo is None:
        end_time = end_time.replace(tzinfo=timezone.utc)

    query = urlencode({
        "period1": int(start_time.timestamp()),
        "period2": int(end_time.timestamp()),
        "interval": "1m",
        "events": "history"
    })

    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{pair}?{query}"
    )

    response = requests.get(
        url,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=15
    )

    response.raise_for_status()

    results = (
        response.json()
        .get("chart", {})
        .get("result") or []
    )

    if not results:
        return []

    data = results[0]
    timestamps = data.get("timestamp", [])

    quote = (
        data.get("indicators", {})
        .get("quote", [{}])[0]
    )

    candles = []

    for index, stamp in enumerate(timestamps):
        try:
            high = quote["high"][index]
            low = quote["low"][index]

            if high is None or low is None:
                continue

            candles.append({
                "time": datetime.fromtimestamp(
                    stamp, timezone.utc
                ),
                "high": float(high),
                "low": float(low)
            })

        except (TypeError, ValueError, KeyError, IndexError):
            continue

    return candles


# =====================================================
# FIVE-MINUTE OUTCOME EVALUATION
# =====================================================

def evaluate_signal_outcome(signal):
    try:
        entry = float(signal.entry)
        stop = float(signal.stop_loss)
        target = float(signal.take_profit)

        if entry <= 0 or stop <= 0 or target <= 0:
            raise ValueError("Invalid price")

    except (TypeError, ValueError):
        return (
            "UNVERIFIABLE",
            "Missing or invalid entry, stop-loss or take-profit."
        )

    created = signal.created_at or utc_now()

    if created.tzinfo is None:
        created_aware = created.replace(tzinfo=timezone.utc)
    else:
        created_aware = created.astimezone(timezone.utc)

    evaluation_end = created_aware + timedelta(
        minutes=OUTCOME_CHECK_MINUTES
    )

    now = datetime.now(timezone.utc)

    if now < evaluation_end:
        return (
            "PENDING",
            "Waiting for the five-minute evaluation window."
        )

    try:
        candles = yahoo_candles(
            signal.pair,
            created_aware,
            evaluation_end
        )

    except Exception as exc:
        logger.warning(
            "Yahoo outcome data unavailable for %s: %s",
            signal.pair, exc
        )

        return (
            "PENDING",
            "Market data unavailable; evaluation will retry."
        )

    candles = [
        candle for candle in candles
        if created_aware <= candle["time"] < evaluation_end
    ]

    if not candles:
        return (
            "PENDING",
            "No usable market candles yet; evaluation will retry."
        )

    stop_hit = False
    target_hit = False

    for candle in candles:
        if signal.direction == "BUY":
            stop_hit = stop_hit or candle["low"] <= stop
            target_hit = target_hit or candle["high"] >= target

        elif signal.direction == "SELL":
            stop_hit = stop_hit or candle["high"] >= stop
            target_hit = target_hit or candle["low"] <= target

        else:
            return (
                "UNVERIFIABLE",
                "Signal direction is invalid."
            )

    if stop_hit and target_hit:
        return (
            "AMBIGUOUS",
            "Both stop-loss and take-profit were touched. "
            "Available candle data cannot establish which happened first."
        )

    if target_hit:
        return (
            "WIN",
            "Take-profit level was reached within five minutes."
        )

    if stop_hit:
        return (
            "LOSS",
            "Stop-loss level was reached within five minutes."
        )

    return (
        "NO_HIT",
        "Neither take-profit nor stop-loss was reached within five minutes."
    )


def evaluate_pending_signals():
    db = SessionLocal()

    try:
        cutoff = utc_now() - timedelta(
            minutes=OUTCOME_CHECK_MINUTES
        )

        records = db.query(Signal).filter(
            Signal.signal_type == "CONFIRMED",
            Signal.outcome == "PENDING",
            Signal.created_at <= cutoff
        ).order_by(
            Signal.created_at.asc()
        ).limit(100).all()

        for item in records:
            outcome, note = evaluate_signal_outcome(item)

            if outcome != "PENDING":
                item.outcome = outcome
                item.outcome_note = note
                item.outcome_checked_at = utc_now()

        db.commit()

    except Exception:
        db.rollback()
        logger.exception("Outcome evaluation failed")

    finally:
        db.close()


def outcome_worker():
    while not scanner_stop_event.is_set():
        try:
            evaluate_pending_signals()
        except Exception:
            logger.exception("Outcome worker error")

        scanner_stop_event.wait(60)


# =====================================================
# APPLICATION LIFESPAN
# =====================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()

    scanner_stop_event.clear()

    scanner_thread = threading.Thread(
        target=background_scanner,
        daemon=True,
        name="forex-scanner"
    )

    outcome_thread = threading.Thread(
        target=outcome_worker,
        daemon=True,
        name="signal-outcomes"
    )

    scanner_thread.start()
    outcome_thread.start()

    try:
        yield

    finally:
        scanner_stop_event.set()
        scanner_thread.join(timeout=5)
        outcome_thread.join(timeout=5)


# =====================================================
# FASTAPI APPLICATION
# =====================================================

app = FastAPI(
    title=PRODUCT_NAME,
    description="Forex analysis, memberships, signals and notifications",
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

templates = Jinja2Templates(
    directory=str(TEMPLATES_DIR)
)


# =====================================================
# PAGE ROUTING
# =====================================================

def page_response(filename, request, context=None):
    path = TEMPLATES_DIR / filename

    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"Page file not found: templates/{filename}"
        )

    page_context = {"request": request}

    if context:
        page_context.update(context)

    return templates.TemplateResponse(
        name=filename,
        request=request,
        context=page_context
    )


@app.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    if request.session.get("user_id"):
        try:
            user = get_current_user(request, db)

            return RedirectResponse(
                "/admin" if user.role == "admin" else "/dashboard",
                status_code=303
            )

        except HTTPException:
            pass

    return RedirectResponse("/login", status_code=303)


@app.get("/login")
def login_page(request: Request):
    return page_response("login.html", request)


@app.get("/dashboard")
def dashboard_page(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    query = db.query(Signal)

    if has_signal_access(user):
        signals = get_visible_signals(
            query, user, 20
        )
    else:
        signals = []

    return page_response(
        "dashboard.html",
        request,
        {
            "user": user_public_data(user),
            "signals": [
                signal_public_data(item)
                for item in signals
            ],
            "total_signals": (
                len(signals)
                if user.role != "admin"
                else db.query(Signal).count()
            ),
            "scanner_enabled": scanner_enabled
        }
    )


@app.get("/scanner")
def scanner_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)

    return page_response(
        "scanner.html",
        request,
        {"user": user_public_data(user)}
    )


@app.get("/early-entry")
def early_entry_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)

    return page_response(
        "early_entry.html",
        request,
        {"user": user_public_data(user)}
    )


@app.get("/notifications")
def notifications_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)

    return page_response(
        "notifications.html",
        request,
        {"user": user_public_data(user)}
    )


@app.get("/history")
def history_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)

    return page_response(
        "history.html",
        request,
        {"user": user_public_data(user)}
    )


@app.get("/users")
def users_page(request: Request, db: Session = Depends(get_db)):
    admin = require_admin(request, db)

    users = db.query(User).order_by(
        User.created_at.desc()
    ).limit(500).all()

    return page_response(
        "users.html",
        request,
        {
            "user": user_public_data(admin),
            "users": [
                user_public_data(item)
                for item in users
            ]
        }
    )


@app.get("/admin")
def admin_page(request: Request, db: Session = Depends(get_db)):
    admin = require_admin(request, db)

    recent_signals = db.query(Signal).order_by(
        Signal.created_at.desc()
    ).limit(20).all()

    scanner_status = {
        "enabled": scanner_enabled,
        "running": scan_execution_lock.locked(),
        "last_scan_at": (
            last_scan_at.isoformat()
            if last_scan_at else None
        ),
        "last_error": last_scan_error
    }

    return page_response(
        "admin.html",
        request,
        {
            "user": user_public_data(admin),
            "scanner_status": scanner_status,
            "total_users": db.query(User).count(),
            "total_signals": db.query(Signal).count(),
            "vip_users": db.query(User).filter(
                User.plan == "VIP"
            ).count(),
            "signals": [
                signal_public_data(item)
                for item in recent_signals
            ]
        }
    )


# =====================================================
# LOGOUT
# =====================================================

@app.get("/logout")
def logout_page(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get("user_id")
    cookie_token = request.session.get("session_token")

    if user_id and cookie_token:
        user = db.query(User).filter(
            User.id == user_id
        ).first()

        if user and user.session_token and hmac.compare_digest(
            str(cookie_token), str(user.session_token)
        ):
            user.session_token = None
            db.commit()

    request.session.clear()

    return RedirectResponse("/login", status_code=303)


@app.post("/api/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get("user_id")
    cookie_token = request.session.get("session_token")

    if user_id and cookie_token:
        user = db.query(User).filter(
            User.id == user_id
        ).first()

        if user and user.session_token and hmac.compare_digest(
            str(cookie_token), str(user.session_token)
        ):
            user.session_token = None
            db.commit()

    request.session.clear()

    return {"status": "logged_out"}


# =====================================================
# PWA
# =====================================================

@app.get("/manifest.json")
def web_app_manifest():
    path = BASE_DIR / "manifest.json"

    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Manifest not found"
        )

    return FileResponse(
        path,
        media_type="application/manifest+json"
    )


@app.get("/service-worker.js")
def service_worker():
    path = BASE_DIR / "service-worker.js"

    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Service worker not found"
        )

    return FileResponse(
        path,
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"}
    )


@app.get("/icon.svg")
def app_icon():
    path = BASE_DIR / "icon.svg"

    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Icon not found"
        )

    return FileResponse(
        path,
        media_type="image/svg+xml"
    )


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
    username = data.username.strip().lower()

    if not re.fullmatch(r"[a-z0-9_]{3,40}", username):
        raise HTTPException(
            status_code=400,
            detail="Username must contain 3-40 letters, numbers or underscores."
        )

    if db.query(User).filter(
        User.email == email
    ).first():
        raise HTTPException(
            status_code=409,
            detail="Email already registered."
        )

    if db.query(User).filter(
        User.username == username
    ).first():
        raise HTTPException(
            status_code=409,
            detail="Username already taken. Choose another username."
        )

    identity = verify_google_identity(
        data.google_id_token
    )

    if identity["email"] != email:
        raise HTTPException(
            status_code=400,
            detail="Google account email does not match submitted email."
        )

    if db.query(User).filter(
        User.google_sub == identity["google_sub"]
    ).first():
        raise HTTPException(
            status_code=409,
            detail="This Google account is already registered."
        )

    role = (
        "admin"
        if ADMIN_EMAIL and email == ADMIN_EMAIL
        else "user"
    )

    referred_by = None

    if data.referral_code:
        referral = data.referral_code.strip().upper()

        referrer = db.query(User).filter(
            User.referral_code == referral
        ).first()

        if not referrer:
            raise HTTPException(
                status_code=400,
                detail="Referral code does not exist."
            )

        referred_by = referral

    user = User(
        email=email,
        password_hash=hash_password(data.password),
        first_name=data.first_name.strip(),
        last_name=data.last_name.strip(),
        username=username,
        google_sub=identity["google_sub"],
        referral_code=generate_referral_code(db),
        referred_by=referred_by,
        role=role,
        plan="VIP" if role == "admin" else "FREE",
        trial_started_at=utc_now()
    )

    db.add(user)

    try:
        db.commit()
        db.refresh(user)

    except Exception:
        db.rollback()
        logger.exception("Registration database error")

        raise HTTPException(
            status_code=409,
            detail="Account could not be created. Check the details and try again."
        )

    establish_user_session(user, request, db)

    return {
        "status": "registered",
        "message": "Your 3-day free trial has started.",
        "user": user_public_data(user)
    }


# =====================================================
# LOGIN
# =====================================================

@app.post("/api/login")
def login(
    data: LoginRequest,
    request: Request,
    db: Session = Depends(get_db)
):
    identifier = (
        data.username or str(data.email or "")
    ).strip().lower()

    if not identifier:
        raise HTTPException(
            status_code=400,
            detail="Enter your username or registered email."
        )

    user = db.query(User).filter(
        or_(
            User.username == identifier,
            User.email == identifier
        )
    ).first()

    if not user or not verify_password(
        data.password, user.password_hash
    ):
        raise HTTPException(
            status_code=401,
            detail="Incorrect username/email or password."
        )

    if not user.active:
        raise HTTPException(
            status_code=403,
            detail="Account is disabled."
        )

    establish_user_session(user, request, db)

    return {
        "status": "logged_in",
        "user": user_public_data(user)
    }


@app.get("/api/me")
def my_account(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)

    return {"user": user_public_data(user)}


# =====================================================
# DASHBOARD OVERVIEW
# =====================================================

@app.get("/api/dashboard/overview")
def dashboard_overview(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    return {
        "user": user_public_data(user),
        "total_signals": (
            db.query(Signal).count()
            if has_signal_access(user)
            else 0
        ),
        "confirmed_signals": (
            db.query(Signal).filter(
                Signal.signal_type == "CONFIRMED"
            ).count()
            if has_signal_access(user)
            else 0
        ),
        "early_signals": (
            db.query(Signal).filter(
                Signal.signal_type == "EARLY_ENTRY"
            ).count()
            if has_signal_access(user)
            else 0
        ),
        "timeframe": TIMEFRAME,
        "pairs_monitored": len(PAIRS),
        "scanner_enabled": scanner_enabled,
        "execution_enabled": False,
        "mode": "ANALYSIS ONLY",
        "vip_prices_ngn": VIP_PRICES_NGN
    }


# =====================================================
# NOTIFICATION SETTINGS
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

    return {"status": "updated"}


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
            detail="Use an international phone number, e.g. +2348012345678"
        )

    if data.enabled and not data.consent:
        raise HTTPException(
            status_code=400,
            detail="Consent is required before WhatsApp alerts can be enabled."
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
            detail="Telegram bot username is not configured."
        )

    token = secrets.token_urlsafe(24)

    user.telegram_connect_token = token
    db.commit()

    return {
        "status": "waiting_for_telegram",
        "bot_link": (
            f"https://t.me/{TELEGRAM_BOT_USERNAME}?start={token}"
        ),
        "instructions": "Open the bot link and press Start."
    }


@app.post("/api/telegram/webhook")
async def telegram_webhook(request: Request):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_WEBHOOK_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Telegram webhook is not configured."
        )

    supplied = request.headers.get(
        "x-telegram-bot-api-secret-token", ""
    )

    if not hmac.compare_digest(
        supplied, TELEGRAM_WEBHOOK_SECRET
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid webhook secret."
        )

    update = await request.json()

    message = update.get("message", {})
    message_text = message.get("text", "")
    chat_id = message.get("chat", {}).get("id")

    if not message_text.startswith("/start ") or not chat_id:
        return {"ok": True}

    token = message_text.split(" ", 1)[1].strip()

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
# SCANNER API
# =====================================================

@app.get("/api/scan")
def scan(
    request: Request,
    force: bool = False,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    if force and user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Only an administrator can force a market scan."
        )

    try:
        return run_market_scan(force=force)

    except HTTPException:
        raise

    except Exception as exc:
        logger.exception("Manual scan failed")

        raise HTTPException(
            status_code=500,
            detail="Scanner error. Check the Render service logs."
        )


@app.get("/api/admin/scanner")
def admin_scanner_status(
    request: Request,
    db: Session = Depends(get_db)
):
    require_admin(request, db)

    return {
        "enabled": scanner_enabled,
        "scan_interval_seconds": SCAN_INTERVAL_SECONDS,
        "last_scan_at": (
            last_scan_at.isoformat()
            if last_scan_at else None
        ),
        "last_error": last_scan_error,
        "scan_running": scan_execution_lock.locked()
    }


@app.put("/api/admin/scanner")
def admin_scanner_control(
    data: ScannerUpdate,
    request: Request,
    db: Session = Depends(get_db)
):
    global scanner_enabled

    require_admin(request, db)

    with scanner_status_lock:
        scanner_enabled = data.enabled

    return {
        "status": "updated",
        "scanner_enabled": scanner_enabled
    }


# =====================================================
# SIGNAL ACCESS
# =====================================================

def permitted_signal_limit(user, requested, maximum=200):
    requested = max(1, min(requested, maximum))

    if user.role == "admin":
        return requested

    require_signal_access(user)

    if user.plan == "VIP":
        return requested

    # Fetch enough records to select three distinct pairs.
    return maximum


def get_visible_signals(query, user, limit):
    records = query.order_by(
        Signal.created_at.desc()
    ).limit(500).all()

    if user.role == "admin":
        return records[:limit]

    if user.plan == "VIP" and has_signal_access(user):
        return records[:limit]

    require_signal_access(user)

    selected_pairs = set()
    visible = []

    for item in records:
        if item.pair not in selected_pairs:
            if len(selected_pairs) >= FREE_ANALYSIS_PAIR_LIMIT:
                continue

            selected_pairs.add(item.pair)

        if item.pair in selected_pairs:
            visible.append(item)

        if len(visible) >= limit:
            break

    return visible


@app.get("/api/signals")
def live_signals(
    request: Request,
    limit: int = 50,
    signal_type: str = "",
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    if not has_signal_access(user):
        raise HTTPException(
            status_code=403,
            detail="Your trial has ended. Upgrade to VIP to access signals."
        )

    requested = max(1, min(limit, 200))

    query = db.query(Signal)

    if signal_type:
        normalized = signal_type.upper()

        if normalized not in ("CONFIRMED", "EARLY_ENTRY"):
            raise HTTPException(
                status_code=400,
                detail="Invalid signal_type."
            )

        query = query.filter(
            Signal.signal_type == normalized
        )

    fetch_limit = permitted_signal_limit(
        user, requested
    )

    records = get_visible_signals(
        query, user, fetch_limit
    )

    return {
        "plan": user.plan,
        "trial_expired": trial_expired(user),
        "limit": requested,
        "free_pair_limit": (
            FREE_ANALYSIS_PAIR_LIMIT
            if user.plan != "VIP" and user.role != "admin"
            else None
        ),
        "signals": [
            signal_public_data(item)
            for item in records[:requested]
        ]
    }


@app.get("/api/early-entry")
def early_entry_signals(
    request: Request,
    limit: int = 50,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    if not has_signal_access(user):
        raise HTTPException(
            status_code=403,
            detail="Your trial has ended. Upgrade to VIP."
        )

    requested = max(1, min(limit, 200))

    query = db.query(Signal).filter(
        Signal.signal_type == "EARLY_ENTRY"
    )

    records = get_visible_signals(
        query,
        user,
        permitted_signal_limit(user, requested)
    )

    return {
        "plan": user.plan,
        "signals": [
            signal_public_data(item)
            for item in records[:requested]
        ]
    }


@app.get("/api/history")
def signal_history(
    request: Request,
    limit: int = 100,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    if not has_signal_access(user):
        raise HTTPException(
            status_code=403,
            detail="Your trial has ended. Upgrade to VIP."
        )

    requested = max(1, min(limit, 200))

    records = get_visible_signals(
        db.query(Signal),
        user,
        permitted_signal_limit(user, requested)
    )

    return {
        "plan": user.plan,
        "history": [
            signal_public_data(item)
            for item in records[:requested]
        ]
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
# MEMBERSHIP
# =====================================================

@app.get("/api/membership")
def membership_info(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)

    return {
        "user": user_public_data(user),
        "trial_days": FREE_TRIAL_DAYS,
        "vip_prices_ngn": [
            {
                "days": days,
                "price_ngn": price
            }
            for days, price in VIP_PRICES_NGN.items()
        ],
        "note": (
            "Payments are not collected by this endpoint. "
            "An administrator must confirm payment and activate VIP."
        )
    }


# =====================================================
# ADMIN OVERVIEW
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

    return {
        "total_users": total_users,
        "active_users": active_users,
        "free_users": total_users - vip_users,
        "vip_users": vip_users,
        "total_admins": total_admins,
        "total_signals": db.query(Signal).count(),
        "total_notifications": db.query(
            NotificationLog
        ).count(),
        "scanner_enabled": scanner_enabled,
        "scanner_running": scan_execution_lock.locked(),
        "last_scan_at": (
            last_scan_at.isoformat()
            if last_scan_at else None
        ),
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
        "users": [
            user_public_data(user)
            for user in users
        ]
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
            detail="Plan must be FREE or VIP."
        )

    user = db.query(User).filter(
        User.id == user_id
    ).first()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User not found."
        )

    if user.role == "admin":
        if plan != "VIP":
            raise HTTPException(
                status_code=400,
                detail="Admin accounts must retain VIP access."
            )

        user.plan = "VIP"
        user.vip_expires_at = None

    elif plan == "VIP":
        days = data.days or 30

        if days not in VIP_PRICES_NGN:
            raise HTTPException(
                status_code=400,
                detail="VIP duration must be 7, 30, 90, 180 or 365 days."
            )

        now = utc_now()

        base = (
            user.vip_expires_at
            if user.vip_expires_at
            and user.vip_expires_at > now
            else now
        )

        user.plan = "VIP"
        user.vip_expires_at = base + timedelta(days=days)

    else:
        user.plan = "FREE"
        user.vip_expires_at = None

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

    user = db.query(User).filter(
        User.id == user_id
    ).first()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User not found."
        )

    if user.id == admin.id:
        raise HTTPException(
            status_code=400,
            detail="You cannot disable your own admin account."
        )

    user.active = data.active

    if not data.active:
        user.session_token = None

    db.commit()

    return {
        "status": "updated",
        "user": user_public_data(user)
    }


# =====================================================
# ADMIN SIGNALS AND LOGS
# =====================================================

@app.get("/api/admin/signals")
def admin_signals(
    request: Request,
    limit: int = 100,
    db: Session = Depends(get_db)
):
    require_admin(request, db)

    limit = max(1, min(limit, 500))

    records = db.query(Signal).order_by(
        Signal.created_at.desc()
    ).limit(limit).all()

    return {
        "signals": [
            signal_public_data(item)
            for item in records
        ]
    }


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
# HEALTH AND SYSTEM INFORMATION
# =====================================================

@app.get("/api/health")
def health():
    return {
        "status": "online",
        "name": PRODUCT_NAME,
        "version": APP_VERSION,
        "utc": datetime.now(timezone.utc).isoformat(),
        "timeframe": TIMEFRAME,
        "pairs_monitored": len(PAIRS),
        "execution_enabled": False,
        "trading_execution": "DISABLED",
        "mode": "ANALYSIS ONLY",
        "data_source": "Yahoo Finance",
        "scanner_enabled": scanner_enabled
    }


@app.get("/api/info")
def system_info():
    return {
        "product": PRODUCT_NAME,
        "version": APP_VERSION,
        "pairs": list(PAIRS),
        "total_pairs": len(PAIRS),
        "timeframe": TIMEFRAME,
        "scanner": (
            "ACTIVE" if scanner_enabled else "DISABLED"
        ),
        "execution": "DISABLED",
        "mode": "INDEPENDENT SIGNAL GENERATION",
        "market_data": "Yahoo Finance",
        "timezone": "Africa/Lagos",
        "membership": ["FREE", "VIP"],
        "vip_prices_ngn": VIP_PRICES_NGN,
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


# =====================================================
# OTC FX OPTIONS FOUNDATION ROUTES
# =====================================================
# These routes intentionally expose no live option prices and no order
# submission. They keep the existing account/session controls in force.
from execution_control import status as otc_execution_status
from execution_control import emergency_disconnect as otc_emergency_disconnect
from otc_provider import provider_readiness as otc_provider_readiness


@app.get("/otc-options")
def otc_options_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    return page_response(
        "otc_options.html",
        request,
        {"user": user_public_data(user)}
    )


@app.get("/api/otc/status")
def otc_options_status(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    return {
        "product": "FOREX OPTIONS AI PRO — OTC",
        "market": "OTC FX vanilla options",
        "user": user_public_data(user),
        "provider": otc_provider_readiness(),
        "contracts_available": db.query(OTCOptionContractRecord).filter(
            OTCOptionContractRecord.active == True
        ).count(),
        "stored_quote_snapshots": db.query(OTCOptionQuoteSnapshot).count(),
        "stored_signals": db.query(OTCOptionSignalRecord).count(),
        "signals": {
            "available": False,
            "reason": "Signal generation stays disabled until an approved provider supplies fresh, real contract-level quotes and the options strategy passes validation."
        },
        "execution": otc_execution_status(),
        "trade_limits": {
            "maximum_holding_seconds": MAX_TRADE_DURATION_SECONDS,
            "maximum_holding_minutes": MAX_TRADE_DURATION_SECONDS // 60,
            "note": "Every trade must be exited no later than five minutes after entry, or earlier if the option contract expires first. A live broker close scheduler is not yet connected."
        },
        "mode": "FOUNDATION_ONLY"
    }


@app.get("/api/otc/contracts")
def otc_contracts(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    records = db.query(OTCOptionContractRecord).filter(
        OTCOptionContractRecord.active == True
    ).order_by(OTCOptionContractRecord.expiry.asc()).limit(200).all()
    return {
        "contracts": [
            {
                "contract_id": item.contract_id,
                "provider": item.provider,
                "underlying": item.underlying,
                "option_type": item.option_type,
                "strike": item.strike,
                "expiry": item.expiry.isoformat() if item.expiry else None,
                "notional": item.notional,
                "quote_currency": item.quote_currency,
            }
            for item in records
        ],
        "count": len(records),
        "live_data_connected": False,
        "note": "Only verified provider contracts may be stored here."
    }


@app.get("/api/otc/signals")
def otc_signal_history(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    records = db.query(OTCOptionSignalRecord).order_by(
        OTCOptionSignalRecord.created_at.desc()
    ).limit(100).all()
    return {
        "signals": [
            {
                "signal_key": item.signal_key,
                "contract_id": item.contract_id,
                "action": item.action,
                "confidence": item.confidence,
                "entry_premium": item.entry_premium,
                "target_premium": item.target_premium,
                "invalidation_premium": item.invalidation_premium,
                "status": item.status,
                "created_at": item.created_at.isoformat() if item.created_at else None,
            }
            for item in records
        ],
        "count": len(records),
        "note": "No signal is published until live contract quotes pass validation."
    }


@app.get("/api/otc/paper-trades")
def otc_paper_trades(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    records = db.query(PaperOptionTrade).filter(
        PaperOptionTrade.user_id == user.id
    ).order_by(PaperOptionTrade.opened_at.desc()).limit(100).all()
    return {
        "trades": [
            {
                "id": item.id,
                "contract_id": item.contract_id,
                "side": item.side,
                "quantity": item.quantity,
                "entry_premium": item.entry_premium,
                "exit_premium": item.exit_premium,
                "estimated_pnl": item.estimated_pnl,
                "state": item.state,
                "opened_at": item.opened_at.isoformat() if item.opened_at else None,
                "closed_at": item.closed_at.isoformat() if item.closed_at else None,
            }
            for item in records
        ],
        "count": len(records),
        "note": "Paper-trade records only; no real broker orders are placed."
    }


@app.post("/api/otc/execution/disconnect")
def otc_execution_disconnect(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    state = otc_emergency_disconnect(
        actor=f"user:{user.id}:{user.role}"
    )
    return {
        "status": "disconnected",
        "message": "Automatic broker execution is blocked.",
        "execution": state
    }


@app.post("/api/otc/execution/enable")
def otc_execution_enable(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    raise HTTPException(
        status_code=409,
        detail="Automatic execution is unavailable. A verified, approved OTC broker adapter has not been installed. Manual trading and signal-only mode remain separate."
    )
