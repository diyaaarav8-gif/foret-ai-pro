FOREX AI PRO V4.3.0 — BUILD 02

This package completes the missing user-facing pages that the existing app.py routes already expect. It also adds the missing /history page route and a registration tab on the login page.

Included: app.py, scanner.py, requirements.txt, templates/login.html, dashboard.html, scanner.html, early_entry.html, history.html, notifications.html, users.html.

IMPORTANT PRESERVATION NOTES:
- Do not delete or replace your existing templates/admin.html. Keep your current admin dashboard file exactly as it is.
- Keep the existing production DATABASE_URL and its database. Do not create a new database or delete database files.
- Set a permanent SECRET_KEY in Render so login sessions survive restarts.
- Keep ADMIN_EMAIL set to the intended administrator email.
- Configure WhatsApp and Telegram environment credentials before expecting outbound notifications.
- No broker order execution is enabled. The scanner is analysis-only.

Deploy by uploading/replacing the listed files in the existing GitHub repository while preserving admin.html and the existing Render database/environment variables.
