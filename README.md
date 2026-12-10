# Lykos Campaigns

Email campaign app for Lykos Equities deals. Attio holds companies and people; deals, campaigns and statuses live here.

## What works now (stage 1)

- Password sign-in.
- Sync companies and people from Attio (read only).
- Create a deal, filter and pick companies, and see how each fits the deal.
- Review screen: the main contact and address chosen for each firm, flags, contact swap, and the per-firm "don't escalate" toggle.
- Deal board with one status per firm, changeable by hand.

Not built yet: sending, follow-ups, reply sorting, escalation through Apollo, call lists and reports.

## Settings

Set these as variables on the Railway service (see `.env.example`):

| Variable | Purpose |
| --- | --- |
| `APP_PASSWORD` | Password for signing in to the app |
| `SESSION_SECRET` | Long random string that protects the sign-in cookie |
| `ATTIO_API_KEY` | Attio API key with read access to records |
| `DATABASE_URL` | Set automatically by Railway when Postgres is attached |

## Run locally

```
pip install -r requirements.txt pytest
APP_PASSWORD=dev SESSION_SECRET=dev uvicorn app.server:app --reload
python -m pytest
```
