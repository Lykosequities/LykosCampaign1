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

## Added in stage 3

- Campaign page per deal: a subject and three emails with `{first_name}`, `{firm}` and `{deal}` merge fields, a preview, launch, pause and a per-campaign escalation switch.
- Sending from the connected mailbox, 9am to 5pm Eastern on business days, at most `DAILY_CAP` a day, spread through the day. Follow-ups reply in the same thread two business days apart.
- **Test mode is the default**: every email goes to the app's own mailbox with the real recipient named in the subject. Live sending is switched on in Settings by typing a confirmation.
- Replies and bounces are read every ten minutes. Any reply stops the firm; a bounce or three unanswered emails escalates to the next deal-level contact (Attio first, then Apollo), up to four people per firm, then the firm goes on the call list.
- Out-of-office replies pause the sequence; referrals move it to the named colleague; opt-outs are remembered and block every later send.
- Deals that have sent email are archived instead of deleted. Attio is synced hourly.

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
| `APOLLO_API_KEY` | Apollo API key, for finding the next contact when escalating |
| `DAILY_CAP` | Optional. Most emails sent per day. Defaults to 50 |
| `MAILBOX` | Optional. Defaults to `henry@lykosequities.com`; the only mailbox that can be connected |

## Run locally

```
pip install -r requirements.txt pytest
APP_PASSWORD=dev SESSION_SECRET=dev uvicorn app.server:app --reload
python -m pytest
```
