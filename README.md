# TT Bills Automation

TT Bills is a Windows desktop application for the RDGN Tunis monthly Tunisie Telecom billing workflow. In the single-laptop setup, the desktop app and its private API run on the same computer; the API connects to the Neon Production PostgreSQL database.

## Architecture

```text
Windows 11 desktop app ── localhost ── Local API container ── Neon Production
                                          │
                                          ├── Gmail SMTP (optional)
                                          └── Local persistent folder for PDFs
```

The API holds the Neon connection string and PDF files live in its persistent Docker `/data` volume. The database stores records and file paths. Back up the Neon database and the local Docker volume together. Use the Neon pooled connection string with `sslmode=require`; keep it in the ignored local `production.env` file, never in GitHub or the installer.

## Sign-in and permissions

On first API startup, the database creates the app account `MAD500279` with the Developer role and no password. Set a private `TTBILL_INITIAL_ADMIN_SETUP_KEY` in the API environment. In the desktop sign-in window, choose **First-time password setup**, enter `MAD500279`, that one-time setup key, and a password of at least 12 characters. The API stores a salted PBKDF2-HMAC-SHA256 hash; it does not store the password. After the first password is set, the bootstrap key cannot be used to set it again.

App login accounts are stored separately from the billed staff directory. The Administration tab lets permitted users create app accounts, assign roles, issue a one-time password setup code, disable accounts, create custom roles, and add per-account Allow/Deny permission overrides. The built-in Developer, Supervisor, and Backup roles have protected defaults. Permissions are checked by the API on every request. Session tokens stay in memory while the app is open and expire after eight hours. Sign-in attempts are rate-limited.

The desktop app exposes only Production. The CI workflow still uses a disposable test database to validate changes; it is not an app environment and does not contain Production data.

## Desktop application and installer

The supported target is 64-bit Windows 11 23H2 or newer. The installer is per-user and does not require administrator rights. Its short wizard uses the local API address `http://127.0.0.1:8000`, lets the user choose an install location and optional desktop shortcut, creates a Start menu shortcut, and offers to launch the app. Users can change the address from the sign-in screen. The icon uses the TT Bills phone-and-invoice logo in [assets/tt_bills_logo.svg](assets/tt_bills_logo.svg).

The app checks the public GitHub repository for the latest published release after sign-in and every 10 minutes while open. If there is a newer validated release, it displays an update notice; the user chooses whether to download and run the installer. The installer checksum is verified before it opens. This check requires the laptop to reach GitHub. Every push to `main` runs CI; after all validation and build jobs pass, the workflow automatically creates the next patch release (for example, `v1.0.2` becomes `v1.0.3`). Major or minor releases can still be created with an explicit semantic version tag.

To run from source with Python 3.12:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-desktop.txt
python desktop_app.py
```

CI builds `TT-Bills-Setup.exe` and a portable ZIP. The installer includes the same desktop version that is attached to the GitHub release. The API container image is also published as a release asset; the release does not deploy or restart the Production service automatically.

## Gmail sending settings

An authorized user can open **Administration → Gmail sending settings** and enter the Gmail address, `smtp.gmail.com`, port `587`, the same Gmail address as the SMTP username, and a Google App Password. Gmail requires 2-Step Verification before an App Password can be created. Use an App Password, never your normal Google password. Secret fields are write-only in the UI and encrypted in Neon using Fernet before saving. The encryption key is in the local API environment file; keep it private and stable.

Use **Save and send test** and send a test only to your own address first. After confirming it works and receiving approval to use a personal Gmail account for company billing, send bills to the company email addresses on the staff directory. Bill sending and reminders use the same saved Gmail settings. The API records transmission only after Gmail confirms successful delivery. Gmail personal accounts have daily sending limits, so keep each monthly batch within Google's current limits.

## Production

The local Production API container connects to Neon using `TTBILL_PROD_DATABASE_URL` and binds only to `127.0.0.1`, so it is not exposed to the LAN. The sample at [deploy/production.env.example](deploy/production.env.example) is a template and must not be used unchanged. Keep the completed file private and excluded from Git.

The Production environment must include:

- `TTBILL_API_IMAGE`: an approved API image tag from a validated GitHub release.
- `TTBILL_PROD_DATABASE_URL`: the Production Neon pooled connection string with TLS.
- `TTBILL_INITIAL_ADMIN_SETUP_KEY`: a private one-time key for first password setup.
- `TTBILL_MAIL_SETTINGS_ENCRYPTION_KEY`: a Fernet key used to encrypt Gmail credentials.
- `TTBILL_STORAGE_DIR` is set to `/data`; keep that mounted on durable storage.

Set the Production API URL to `http://127.0.0.1:8000` in the installer and sign-in screen. Docker Desktop must be running the local API container for the desktop app to connect.

The API Docker image is Linux-based and runs through Docker Desktop's Linux container engine on Windows 11. The desktop installer itself runs natively on Windows 11.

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

The CI workflow runs lint, unit and PostgreSQL integration tests, desktop-client tests, Windows packaging and installer compilation, API container build, and a container health check. The release job waits for every validation and build job before creating a tag and publishing the setup executable, portable ZIP, matching API image tar, and SHA-256 sums. Explicit semantic version tags are also supported, but must point to a commit already merged to `main`. The desktop update notice only appears for a published release with the installer asset.

The GitHub repository and its releases are public. Never put database URLs, mailbox passwords, invoice PDFs, personal data, or private environment files in a commit or release. GitHub distributes the installer and API image; the local API and Neon Production database provide the runtime service and data.

## Project files

- `desktop_app.py` — Windows sign-in, dashboard, account administration, email settings, and bill workflow
- `ttbill/api.py` — API authentication, permissions, business endpoints, and reminder scheduler
- `ttbill/auth.py` — password hashing, sessions, built-in roles, and permissions
- `ttbill/db.py` — PostgreSQL schema, migrations, and Neon connection handling
- `ttbill/mailer.py` — SMTP bill and reminder delivery
- `installer/TT-Bills.iss` — compact per-user Windows installer wizard
- `assets/tt_bills_logo.svg` — TT Bills application logo
- `tools/build_icon.ps1` — Windows installer and executable icon generation
- `.github/workflows/ci-release.yml` — test gates, Windows installer, API image, and validated releases
- `legacy/ttbill/` — preserved prototype code from the supplied ZIP
