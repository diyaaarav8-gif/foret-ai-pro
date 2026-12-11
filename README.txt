FOREX AI PRO V4.2 - BUILD PACKAGE

Included:
- app.py (your existing FastAPI backend)
- scanner.py (your existing scanner; unchanged)
- requirements.txt
- templates/login.html (new login page)
- templates/dashboard.html (new responsive user dashboard)
- Existing admin dashboard is intentionally not replaced. Keep your current admin HTML at templates/admin.html.
- templates/users.html (admin users list)

Run locally:
1. Install Python 3.11+.
2. Run: pip install -r requirements.txt
3. Set ADMIN_EMAIL to the email address that should become admin.
4. Set a permanent SECRET_KEY in your hosting environment.
5. Run: uvicorn app:app --host 0.0.0.0 --port 8000

The app uses SQLite by default. Scanner execution is analysis-only; no broker orders are placed.

Note: Other page routes already present in app.py (/scanner, /early-entry, /notifications) still need their individual HTML templates in a later build stage. Keep your existing admin dashboard file unchanged at templates/admin.html.
