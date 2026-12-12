FOREX AI PRO V5.0 — BLACK & GOLD UI UPGRADE

PACKAGE CONTENTS
- app.py: existing FastAPI backend, updated product version; preserves existing endpoints and database models.
- scanner.py: existing scanner retained unchanged; broker trade execution remains disabled.
- requirements.txt: existing Python dependencies.
- templates/: separate responsive user/admin pages, restyled in luxury black and gold.

UPLOAD
1. Download and extract this ZIP.
2. Upload the CONTENTS to the root of your existing GitHub repository, preserving the templates/ folder.
3. Do not delete or replace your production database.
4. Keep your existing deployment environment variables. Set a permanent SECRET_KEY and ADMIN_EMAIL.
5. Commit and deploy.

IMPORTANT
This package is a safe visual/backend-foundation upgrade based on the latest saved V4.3.2 one-account-one-device build. It retains its existing one-active-session enforcement and scanner functionality. It does NOT yet implement every requested future feature. Face/liveness verification, email OTP password recovery, payment-provider integration, a full AI support agent, and verified WhatsApp/Telegram account-linking workflows require additional providers, credentials, and implementation/testing. Do not advertise these as active in this build.

Existing user records and signal history should be preserved by the app's additive database initialization. Back up your database before deployment.

Trading mode: ANALYSIS ONLY. Automatic broker execution is disabled.
