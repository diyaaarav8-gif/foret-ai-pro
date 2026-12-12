FOREX AI PRO V5.0 — LUXURY BLACK & GOLD UPGRADE

This ZIP is the coordinated upload package. Extract it and upload its contents to the root of your existing GitHub repository. Keep the templates/ folder structure.

Included:
- app.py — existing FastAPI backend, updated V5.0 product version.
- scanner.py — existing Forex scanner retained unchanged.
- requirements.txt — existing dependencies.
- templates/ — separate login, dashboard, scanner, early-entry, history, notifications, users, and admin pages, restyled black and gold.
- README_V5_BLACK_GOLD.txt — deployment notes and feature limitations.

Before deploying, back up your database. Do not delete or reset it. Keep your existing environment variables and configure a permanent SECRET_KEY and ADMIN_EMAIL.

The existing one-account-one-active-session rule and analysis-only scanner are retained. This package does not yet activate face/liveness verification, email OTP password recovery, payment processing, a full AI support agent, or complete WhatsApp/Telegram onboarding. Those require provider configuration and further implementation/testing. Automatic broker trade execution remains disabled.
