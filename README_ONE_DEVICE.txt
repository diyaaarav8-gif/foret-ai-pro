FOREX AI PRO V4.3.2 - ONE ACCOUNT / ONE ACTIVE DEVICE

Included: complete V4.3.1 repair package with server-enforced single-active-device sessions.

BEHAVIOUR
- Every successful login replaces the user's server-side session token.
- The previous browser/device is rejected on its next protected page or API request.
- Applies to FREE, VIP, and admin accounts alike.
- A stale device cannot log out or revoke the newer device's session.
- Registration also creates the initial active session.

DATA PRESERVATION
- Startup performs an additive users.session_token migration only.
- Existing user IDs, emails, password hashes, roles, plans, and records are not deleted or reset.
- Existing users receive a token the next time they log in.

DEPLOYMENT REQUIREMENTS
- Keep the existing production DATABASE_URL pointing to the same persistent database.
- Set a permanent SECRET_KEY in Render environment variables; do not generate a new value on each deploy.
- Use COOKIE_SECURE=true when the site is served over HTTPS.
- Deploy app.py together with the included files; keep all template and static paths.

Run: uvicorn app:app --host 0.0.0.0 --port 8000
