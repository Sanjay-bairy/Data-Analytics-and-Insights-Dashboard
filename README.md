# MetricFlow

A local, multi-organization business analytics application for fictional retail companies. It combines role-specific dashboards, SQL analytics, data preparation, persisted live orders and reproducible machine learning. No external API or paid service is required.

## Run locally

Python 3.11–3.12 recommended. From the project directory on Windows:

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe seed.py --profile small
.venv\Scripts\python.exe train.py --org 1
.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

On Linux/macOS, substitute `python3 -m venv .venv` and `.venv/bin/python` for the Windows Python executable. Open http://127.0.0.1:8000. Training is optional before startup; the scientist can start it through the UI. Train the second organization with `train.py --org 2` when needed. OpenAPI schema: `/openapi.json` (local only). The interactive Swagger page requires separately hosted assets under the strict content security policy.

The seed command generates fresh random passwords in `runtime/demo_accounts.txt`. Use the file locally; do not share or commit it. The executive account `meridian.executive` is a good starting point. `meridian.scientist` has the model studio; `meridian.analyst` has the SQL and data library; `meridian.org_admin` controls the simulator. The second tenant uses `harbor.` accounts. The platform account is `platform`. All default roles are represented. Seed refuses to overwrite an existing organization database. Runtime contains private credentials, SQLite data and model artifacts, excluded from version control.

## Workspaces

| Role | Main capabilities |
|---|---|
| Super Admin | Platform organization names, account counts, health; no tenant sales |
| Organization Admin | Local employee activation/deactivation, audit, simulator |
| Executive | Sales, finance, marketing, inventory, support summaries, forecasts, regional CSV |
| Data Analyst | Sales, CSV/JSON upload, profiling, immutable cleaning versions, scoped SQL, CSV |
| Data Scientist | Dataset previews, training, model metrics and revenue forecast |
| Finance Manager | Paid revenue, gross and net profit, expenses, forecast, regional CSV |
| Sales Manager | South region sales and export |
| Marketing Manager | Campaign metrics and CSV |
| Inventory Manager | South regional stock, reorder levels, adjustments and CSV |
| Customer Support Executive | South regional tickets and resolution |
| Auditor | Organization audit trail, read-only |
| Viewer | Shared organization aggregate order and region counts |

Permissions are enforced server-side. The single role and region per account are fixed during seed; multi-role/custom policies and invitations are not implemented. Dataset permissions are tenant-wide for the analyst and scientist, not per-file grants. Dataset uploads should contain only approved synthetic data.

## Live operations

Sign in as organization admin and select **Live simulator**. Start at an interval of 1–60 seconds. Successful synthetic orders decrement stock in the same transaction. The WebSocket sends a refresh signal every five seconds; the browser requests current permission-scoped data. It falls back to polling for supported views. Stop the simulator when done. A server restart stops it. Single Uvicorn process only.

## Machine learning

`train.py` and the model studio run the same pipeline on one organization's synthetic order history. Seven capabilities: random forest revenue forecast, logistic regression churn, K-means RFM segmentation, isolation forest anomaly flags, random forest observed product demand, logistic regression payment failure and popularity-based recommendation baseline. Metrics are generated, not supplied by the UI. Revenue forecast is a recursive 30-day prediction; chronological holdout is one-step with observed previous days. Churn uses a 90-day future inactivity label and historical features. Synthetic results are not external validation. See `docs/evaluation.json` for one measured test run; local results differ as the date range and live orders change. No automatic business decisions or personalized recommendation endpoints are included.

## Database and SQL

SQLite, 16 tables, with composite tenant foreign keys for orders and indexes on sales scope. Monetary values are integer paise. The SQL workspace copies an authorized sales snapshot into an isolated in-memory database; an SQLite authorizer permits only read operations and selected functions, with a time limit and maximum result rows. The snapshot is capped at 200,000 rows. `database/queries.sql` contains 20 runnable examples; execute one at a time.

## Testing

```text
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --check static/app.js
```

Tests create a temporary database with synthetic records; they do not touch the running application database. See `docs/verification.md` for measured results.

## Optional Docker configuration (not executed here)

```text
docker compose build
docker compose run --rm app python seed.py --profile small
docker compose run --rm app cat runtime/demo_accounts.txt
docker compose run --rm app python train.py --org 1
docker compose up
```

The Compose file runs one local service with persistent SQLite storage, not a production cluster. Back up the runtime database with SQLite's backup API after stopping writers, and store model artifacts alongside it. Do not copy only the main database file while WAL writes are active.

## Scope and limitations

This is a tested local core, not the complete 51-section enterprise specification. SQLite and vanilla JavaScript were chosen because PostgreSQL, Redis, Docker and frontend dependencies were unavailable in the build environment. PostgreSQL RLS, React/TypeScript, Redis Streams, Celery, MLflow, MFA, email invitations, role management, department policies, full payment/order lifecycle, advanced EDA, custom dashboard builder, report sharing, PDF/Excel reports, alerts, model approvals, prediction endpoints for all models, and production infrastructure are not implemented. Do not expose this version to the public internet or use real personal/financial data without further review. No production security certification is implied.
