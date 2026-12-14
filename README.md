# TT Bills Automation

TT Bills is a Windows desktop client and private API for the RDGN Tunis monthly Tunisie Telecom billing workflow. The desktop application is not a website and does not connect directly to PostgreSQL.

## Architecture

```text
Windows 11 desktop clients
       │ HTTPS + individual sign-in
       ▼
Private TT Bills API ───── Microsoft Graph / SMTP
       │                   Phonebilling mailbox
       ├── PostgreSQL on Neon
       └── Persistent server folder for source and extracted PDFs
```

The desktop client connects to the API. The API holds the Neon connection string and mailbox credentials. PDF files stay on the API host's persistent `/data` volume; the database stores records and file paths. Object storage is not required for this design. Back up the Neon database and `/data` together.

Development and Production must use separate Neon projects or branches and separate API environments. Do not put a Neon connection string in the desktop installer, the public repository, or user laptops. Prefer Neon pooled connection strings for the API; the driver enforces TLS and disables automatic prepared statements for Neon connections.

## Sign-in and permissions

On first API startup, the database creates the app account `MAD500279` with the Developer role and no password. Set a private `TTBILL_INITIAL_ADMIN_SETUP_KEY` in the API environment. In the desktop sign-in window, choose **First-time password setup**, enter `MAD500279`, that one-time setup key, and a password of at least 12 characters. The API stores a salted PBKDF2-HMAC-SHA256 hash; it does not store the password. After the first password is set, the bootstrap key cannot be used to set it again.

App login accounts are stored separately from the billed staff directory. The Administration tab lets permitted users create app accounts, assign roles, issue a one-time password setup code, disable accounts, create custom roles, and add per-account Allow/Deny permission overrides. The built-in Developer, Supervisor, and Backup roles have protected defaults. Permissions are checked by the API on every request. Session tokens stay in memory while the app is open and expire after eight hours. Sign-in attempts are rate-limited.

Only accounts granted `environment.development` can sign into the Development environment. The initial Developer account has this permission. Production users should receive only the permissions needed for their role.

## Development

Install Docker Desktop with the Linux container engine enabled. From this project folder, start the isolated local PostgreSQL database and API:

```powershell
docker compose -f compose.dev.yaml up -d --build
```

The Development API defaults to `http://127.0.0.1:8000`; local PostgreSQL is available on `127.0.0.1:5433`. To use a dedicated Neon Development branch instead, set `TTBILL_DEV_DATABASE_URL` in your ignored local `.env` file to that branch's pooled connection URL. Do not reuse the Production branch. The Compose PostgreSQL container can remain unused when a Neon URL is set.

Create a private setup key and Fernet encryption key for local development. Set them in `.env` before starting the API:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Use the first value for `TTBILL_INITIAL_ADMIN_SETUP_KEY` and the second for `TTBILL_MAIL_SETTINGS_ENCRYPTION_KEY`. Use a separate Fernet key in each environment. Back up the key securely and keep it stable; changing it makes previously saved mailbox credentials unreadable. Never commit `.env`.

To stop Development but retain its data:

```powershell
docker compose -f compose.dev.yaml down
```

Do not use `down -v` unless you intend to delete the local Development database and generated files.

## Desktop application and installer

The supported target is 64-bit Windows 11 23H2 or newer. The installer is per-user and does not require administrator rights. Its short wizard asks for the internal Production API URL, lets the user choose an install location and optional desktop shortcut, creates a Start menu shortcut, and offers to launch the app. Users can change service addresses from the sign-in screen. The icon uses the TT Bills phone-and-invoice logo in [assets/tt_bills_logo.svg](assets/tt_bills_logo.svg).

The app checks the public GitHub repository for the latest published release after sign-in and every 10 minutes while open. If there is a newer validated release, it displays an update notice; the user chooses whether to download and run the installer. The installer checksum is verified before it opens. This check requires the laptop to reach GitHub. A push to `main` runs CI but does not publish a Production release: a semantic version tag such as `v1.2.0` is required, and every validation/build job must pass first.

To run from source with Python 3.12:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-desktop.txt
python desktop_app.py
```

CI builds `TT-Bills-Setup.exe` and a portable ZIP. The installer includes the same desktop version that is attached to the GitHub release. The API container image is also published as a release asset; the release does not deploy or restart the Production service automatically.

## Phonebilling email settings

An authorized user can open **Administration → Phonebilling mail settings** and configure Microsoft Graph for Production or SMTP for testing. Graph stores the tenant ID, application ID, mailbox sender, and client secret; SMTP stores the host, port, sender, username, and app password. Secret fields are write-only in the UI and encrypted in PostgreSQL using Fernet before saving. Set `TTBILL_MAIL_SETTINGS_ENCRYPTION_KEY` on the API host before saving mailbox settings. The key must be kept separate from the public repository and backed up securely.

Use **Save and send test** to send an explicit test message to a chosen address. Bill sending and 14-day reminders use the same saved mailbox configuration. The API updates a bill's transmission date only after the email provider confirms a successful send. A local Development API may instead use the environment-based SMTP settings in `.env`.

## Production

Production runs the API container and connects to Neon using `TTBILL_PROD_DATABASE_URL`. The app clients connect to the API over the datacenter's internal HTTPS address or approved VPN. Keep the API private and never expose the PostgreSQL port to staff laptops or the public internet. Store the Production environment file in an access-controlled secret location on the API host. The sample at [deploy/production.env.example](deploy/production.env.example) is a template and must not be used unchanged.

The Production environment must include:

- `TTBILL_API_IMAGE`: an approved API image tag from a validated GitHub release.
- `TTBILL_PROD_DATABASE_URL`: the Production Neon pooled connection string with TLS.
- `TTBILL_INITIAL_ADMIN_SETUP_KEY`: a private one-time key for first password setup.
- `TTBILL_MAIL_SETTINGS_ENCRYPTION_KEY`: a Fernet key used to encrypt mailbox credentials.
- `TTBILL_STORAGE_DIR` is set to `/data`; keep that mounted on durable storage.

Set the Production API URL to the internal HTTPS address in the install wizard. Users need access to that internal address or VPN. The Windows laptops do not need a PostgreSQL client or Neon credentials.

The API Docker image is Linux-based. Run it on a Linux host or an approved Linux container host/VM. On Windows Server, confirm that your IT team supports the required Linux container runtime before choosing that server as the API host. The desktop installer runs natively on Windows 11.

To update the API after approving a release, transfer the matching `rdgn-ttbill-api-v1.2.0.tar` asset from the GitHub release to the API host. Load it, set `TTBILL_API_IMAGE` to the same validated tag, then run:

```powershell
docker load --input C:\secure\ttbill\rdgn-ttbill-api-v1.2.0.tar
docker compose --env-file C:\secure\ttbill\production.env -f compose.prod.yaml up -d
```

The API and desktop installers share a release tag. Back up the Neon Production database and `/data` volume before an API upgrade.

## Validation and release gates

For local validation, create a disposable PostgreSQL database whose name contains `test`:

```powershell
python -m pip install -r requirements-dev.txt
docker run --rm --name ttbill-test-db -e POSTGRES_DB=ttbill_test -e POSTGRES_USER=ttbill_test_app -e POSTGRES_PASSWORD=test-pass -p 127.0.0.1:55432:5432 postgres:16
```

In another terminal:

```powershell
$env:TTBILL_TEST_DATABASE_URL = "postgresql://ttbill_test_app:test-pass@localhost:55432/ttbill_test"
ruff check .
python -m pytest -v --ignore=tests/test_desktop_client.py
python -m pytest -v tests/test_desktop_client.py
```

The CI workflow runs lint, unit and PostgreSQL integration tests, desktop-client tests, Windows packaging and installer compilation, API container build, and a container health check. The Production release job runs only for semantic version tags on commits already merged to `main`, and waits for every build and test job. It publishes the setup executable, portable ZIP, matching API image tar, and SHA-256 sums. The desktop update notice only appears for a published release with the installer asset.

The GitHub repository and its releases are public. Never put database URLs, mailbox passwords, invoice PDFs, personal data, or private `.env` files in a commit or release. GitHub distributes the installer and API image; the internal API and Neon database provide the application's runtime service and data.

## Project files

- `desktop_app.py` — Windows sign-in, dashboard, account administration, email settings, and bill workflow
- `ttbill/api.py` — API authentication, permissions, business endpoints, and reminder scheduler
- `ttbill/auth.py` — password hashing, sessions, built-in roles, and permissions
- `ttbill/db.py` — PostgreSQL schema, migrations, and Neon connection handling
- `ttbill/mailer.py` — Microsoft Graph and SMTP delivery
- `installer/TT-Bills.iss` — compact per-user Windows installer wizard
- `assets/tt_bills_logo.svg` — TT Bills application logo
- `tools/build_icon.ps1` — Windows installer and executable icon generation
- `.github/workflows/ci-release.yml` — test gates, Windows installer, API image, and validated releases
- `legacy/ttbill/` — preserved prototype code from the supplied ZIP
