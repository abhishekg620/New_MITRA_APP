# Mitra AI Workspace

Mitra is a Python WSGI app with a browser UI. It keeps the existing Hindi voice assistant, reminder list, floating robo pet, work review, wake phrase and optional hand gestures, and adds account-based AI chat, history, assistant building, private uploads, usage reporting, BYOK encryption, Razorpay subscriptions, admin controls and a glass-style responsive interface.

## Run locally on Windows

1. Open PowerShell in the project folder (`Assistant`, the folder containing `main.py`).
2. `start.bat` checks Python 3.10+ and starts the app without waiting for the optional PDF/DOCX downloads. Install all packages when your connection is available:

   ```powershell
   python -m pip install --timeout 60 --retries 2 -r requirements.txt
   ```

3. Keep your existing `assistant/.env` file. If this is a new checkout, run `assistant/start.bat` once to create it from `.env.example`, then add your values.
4. Set `OPENAI_API_KEY` to your platform OpenAI key. Set `ADMIN_EMAIL` to the email that should become the admin account **before** creating that account.
5. Create two separate random secrets for `APP_SECRET_KEY` and `DATA_ENCRYPTION_KEY`. PowerShell can generate each value with:

   ```powershell
   [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
   ```

   Save each generated value directly in `.env`; never put a real value in `.env.example` or source control. Losing `DATA_ENCRYPTION_KEY` makes previously saved user API keys unreadable.
6. Double-click `assistant/start.bat`, or from the project folder run:

   ```powershell
   python main.py
   ```

7. Open the URL printed by the launcher (normally `http://localhost:3002`). If that port is occupied, Mitra checks for an existing Mitra server and then tries the next free port. Register with the email configured in `ADMIN_EMAIL` to get the first admin account. New users get the Free plan.

### Start from VS Code

Open the `Assistant` workspace folder, then choose **Terminal → Run Task → Mitra: Start app**. Open the local URL printed in the terminal. VS Code Live Server only serves static files; it does not run this Python backend or its `/api` endpoints, so use the Mitra task for signup and chat.

The app uses SQLite at `assistant/data/mitra.sqlite3` by default and applies numbered SQL migrations on startup. The database and environment files are gitignored and excluded from Docker build context.

## Third-party credentials

- **OpenAI:** `OPENAI_API_KEY` powers platform-managed requests. A user can instead add their own OpenAI key from **API key**; the backend validates it, encrypts it, and never returns the secret to the browser. If an OpenAI project has no available quota, requests will fail until its billing/limits are fixed.
- **Razorpay:** set `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET`. Configure a webhook at `/api/webhooks/razorpay` and enable subscription lifecycle plus payment success/failure events. Checkout signatures are checked on the server; paid access is granted only for an active verified subscription, and webhook event IDs are deduplicated.
- **Admin and encryption:** `ADMIN_EMAIL`, `APP_SECRET_KEY`, and `DATA_ENCRYPTION_KEY` must be set before public deployment. The admin email should be registered only by the project owner.

Razorpay test keys should be used before switching to live credentials. A real payment flow cannot be verified without a configured Razorpay account and its webhook secret.

## Deploy to Render

The included `render.yaml` creates a single-instance Docker web service with a persistent disk mounted at `/app/data`, where the SQLite database lives. Set the secret environment variables in Render before inviting users. The first account matching `ADMIN_EMAIL` becomes admin. The service runs one Gunicorn worker with threaded requests so SQLite remains on one process.

Render persistent disks require a paid web service and keep this SQLite deployment single-instance. Check [Render Blueprint configuration](https://render.com/docs/blueprint-spec) and [persistent disk behavior](https://render.com/docs/disks) before provisioning. For horizontal scaling, move the database and uploaded binary storage to managed PostgreSQL and object storage first.

## Included routes

- `/api/auth/*` — account registration, login, logout and current session.
- `/api/chat/stream` — streaming AI responses; `/api/conversations/*` — private chat history, rename, delete and message edits.
- `/api/assistants/*` and `/api/files/*` — custom assistants and private document/image uploads.
- `/api/usage`, `/api/keys/*`, `/api/billing/*` — usage limits, encrypted BYOK and subscriptions.
- `/api/admin/*` — admin-only user, plan, model and spend controls.
- `/api/webhooks/razorpay` — raw-body HMAC-verified Razorpay webhook intake.
- `/healthz` — deployment health check.

The camera is requested only after the user starts gesture mode. Wake-word listening and speech recognition also require an explicit user action and browser support. Gesture frames stay on-device. The robo pet floats inside the Mitra page; browsers do not let this web app draw over other applications while its tab is in the background.

## Operational notes

- Production needs HTTPS for secure session cookies and browser media APIs.
- Keep OpenAI and Razorpay secrets in the host environment, never in frontend files.
- Keep a backup of the SQLite disk and both encryption secrets. Back up files before schema changes.
- Configure Razorpay plans and test subscription lifecycle events in test mode before accepting payments.
- The app tracks estimated OpenAI token costs from the model rates in the database; administrators can update these rates. They are estimates and may differ from invoices.
- Voice, browser reminders and the robo pet run in the user's browser. The app does not watch or read other open applications; the user must paste work for review.
- Accounts have strict per-user data isolation. Shared company workspaces/team memberships, email verification, password reset and semantic vector search are not implemented in this version; uploaded document text is included directly in an assistant's model context.
