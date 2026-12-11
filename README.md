# Lykos Campaigns

Email campaign app for Lykos Equities deals. Attio holds companies and people; deals, campaigns and statuses live here.

## What works now (stage 1)

- Password sign-in.
- Sync companies and people from Attio (read only).
- Create a deal, filter and pick companies, and see how each fits the deal.
- Review screen: the main contact and address chosen for each firm, flags, contact swap, and the per-firm "don't escalate" toggle.
- Deal board with one status per firm, changeable by hand.

## Added in stage 2

- Deal description, document uploads (PDF, Excel, Word, PowerPoint), a linked Granola note, and all email threads with the sponsor.
- Claude reads those and ranks every Attio company as Strong, Possible or Unlikely, with a reason.
- Reply sorting from the mailbox sets each firm's status and feedback; statuses set by hand are never overwritten.
- Status report per deal, exportable to Excel (company, status, feedback).
- Outcomes are appended to each company's Deal History in Attio; opt-out replies tick Do Not Contact on the person. Every write is logged on the Activity page and emailed once a day.
- Deals can be deleted.

Not built yet: sending, follow-ups, escalation through Apollo and call lists.

## Settings

Set these as variables on the Railway service (see `.env.example`):

| Variable | Purpose |
| --- | --- |
| `APP_PASSWORD` | Password for signing in to the app |
| `SESSION_SECRET` | Long random string that protects the sign-in cookie |
| `ATTIO_API_KEY` | Attio API key with read and write access to records |
| `DATABASE_URL` | Set automatically by Railway when Postgres is attached |
| `ANTHROPIC_API_KEY` | Claude API key, for reading deals, ranking and reply sorting |
| `ANTHROPIC_MODEL` | Optional. Defaults to `claude-sonnet-5-5` |
| `GRANOLA_API_KEY` | Granola API key with access to your notes |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Google sign-in for the mailbox (see the Connections page for the redirect address) |
| `MAILBOX` | Optional. Defaults to `henry@lykosequities.com`; the only mailbox that can be connected |

## Run locally

```
pip install -r requirements.txt pytest
APP_PASSWORD=dev SESSION_SECRET=dev uvicorn app.server:app --reload
python -m pytest
```
