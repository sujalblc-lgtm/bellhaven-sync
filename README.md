# Bellhaven Senior Living — CRM Ownership & Directory Sync

Automated data pipeline and human-in-the-loop Streamlit review app that synchronizes Bellhaven Senior Living's public facility directory with Meridian CRM.

## Architecture
- **`pipeline.py`**: Scrapes all 34 communities across paginated `/communities` pages and individual facility detail pages, normalizes street addresses and facility names, scores matches against CRM accounts, enforces CHOW billing rules, and stores idempotent proposals in SQLite (`bellhaven_sync.db`).
- **`app.py`**: Local Streamlit review dashboard displaying side-by-side Website vs. CRM evidence, exact API payloads, and one-click **Approve** / **Reject** actions. Nothing writes to the CRM without explicit human approval.
- **`.github/workflows/daily_sync.yml`**: Scheduled daily GitHub Actions workflow (`cron: '0 11 * * *'`) for automated daily runs.

## Key Business Logic & SOPs
- **CHOW (Change of Ownership) Billing Protection**: Before re-parenting an account to Bellhaven (`0015QAPLGS3FVYEEEM`), the pipeline checks `lifetime_revenue` and `outstanding_ar`. If both are `> 0`, the original account is preserved untouched (except linking `chow_current_account`), and a new child account is created under Bellhaven. If either is `0`, the account is re-parented directly.
- **Deduplication**: When multiple CRM records match one physical facility, the surviving record is retained and losing copies are marked `Inactive` with `duplicate_of_account` pointing to the surviving ID.
- **Divestiture / Missing Detection**: Active CRM accounts under Bellhaven that no longer appear on the website are flagged `Needs Review` with explanatory notes.
- **Idempotency**: Proposals are keyed by `(action_type, target_account_id / slug)` in SQLite so re-running the daily pipeline never re-proposes already approved or rejected decisions.

## Running Locally
```bash
pip install -r requirements.txt
python pipeline.py
streamlit run app.py
```
