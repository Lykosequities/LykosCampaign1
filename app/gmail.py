"""Google sign-in and the few Gmail calls the app needs: search threads, read them, send a notice."""
import base64
import html
import re
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx

from . import config

SCOPES = "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send"
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
DOMAIN_RE = re.compile(r"^[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def auth_url(redirect_uri: str, state: str) -> str:
    return AUTH + "?" + urlencode(dict(
        client_id=config.google_client_id(), redirect_uri=redirect_uri, response_type="code", scope=SCOPES,
        access_type="offline", prompt="consent", state=state, login_hint=config.mailbox()))


def exchange_code(code: str, redirect_uri: str) -> str:
    r = httpx.post(TOKEN, data=dict(code=code, client_id=config.google_client_id(),
                                    client_secret=config.google_client_secret(), redirect_uri=redirect_uri,
                                    grant_type="authorization_code"), timeout=30)
    r.raise_for_status()
    token = r.json().get("refresh_token")
    if not token:
        raise ValueError("Google did not return a refresh token")
    return token


def sponsor_query(email: str, domain: str) -> str:
    """Gmail search for every thread with the sponsor. Inputs are validated so they can't alter the query."""
    terms = []
    for value, ok in ((email.strip(), EMAIL_RE), (domain.strip().lstrip("@"), DOMAIN_RE)):
        if value and ok.match(value):
            terms += [f"from:{value}", f"to:{value}", f"cc:{value}"]
    return "{" + " ".join(terms) + "}" if terms else ""


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _body(payload: dict) -> str:
    plain, rich = [], []

    def walk(part):
        data = (part.get("body") or {}).get("data")
        if data and part.get("mimeType") == "text/plain":
            plain.append(_decode(data))
        elif data and part.get("mimeType") == "text/html":
            rich.append(_decode(data))
        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    if plain:
        text = "\n".join(plain)
    else:
        text = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(style|script).*?</\1>", " ", "\n".join(rich))))
    # Drop quoted earlier messages so each message is read once.
    text = re.split(r"\nOn .{10,120} wrote:\s*\n", text, maxsplit=1)[0]
    lines = [l for l in text.splitlines() if not l.lstrip().startswith(">")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).replace("\x00", "").strip()[:6000]


class Gmail:
    def __init__(self, refresh_token: str, transport: httpx.BaseTransport | None = None):
        self._refresh = refresh_token
        self._http = httpx.Client(timeout=60, transport=transport)
        self._access = None

    def _headers(self) -> dict:
        if not self._access:
            r = self._http.post(TOKEN, data=dict(refresh_token=self._refresh, client_id=config.google_client_id(),
                                                 client_secret=config.google_client_secret(),
                                                 grant_type="refresh_token"))
            r.raise_for_status()
            self._access = r.json()["access_token"]
        return {"Authorization": f"Bearer {self._access}"}

    def _get(self, path: str, **params) -> dict:
        r = self._http.get(API + path, params=params, headers=self._headers())
        r.raise_for_status()
        return r.json()

    def address(self) -> str:
        return self._get("/profile").get("emailAddress", "").lower()

    def search_threads(self, query: str, limit: int = 50) -> list[str]:
        if not query:
            return []
        return [t["id"] for t in self._get("/threads", q=query, maxResults=limit).get("threads", [])]

    def thread(self, thread_id: str) -> dict:
        """Return {subject, last_key, messages:[{sender, date, body}], text}."""
        data = self._get(f"/threads/{thread_id}", format="full")
        messages, subject = [], ""
        for m in data.get("messages", []):
            head = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
            subject = subject or head.get("subject", "")
            messages.append(dict(id=m["id"], sender=head.get("from", ""), to=head.get("to", ""),
                                 date=head.get("date", ""), body=_body(m.get("payload", {}))))
        text = f"Subject: {subject}\n\n" + "\n\n".join(
            f"From: {m['sender']}\nTo: {m['to']}\nDate: {m['date']}\n{m['body']}" for m in messages)
        return dict(subject=subject, last_key=messages[-1]["id"] if messages else "", messages=messages,
                    text=text[:20000])

    def send_message(self, to: str, subject: str, body: str, thread_id: str | None = None,
                     reply_to: str | None = None) -> dict:
        """Send a plain-text email. Pass thread_id and reply_to (the first email's Message-ID) to keep a
        follow-up in the same thread. Returns {id, thread_id, rfc_id}."""
        msg = EmailMessage()
        msg["To"], msg["Subject"] = to, subject
        if reply_to:
            msg["In-Reply-To"], msg["References"] = reply_to, reply_to
        msg.set_content(body)
        payload = {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}
        if thread_id:
            payload["threadId"] = thread_id
        r = self._http.post(API + "/messages/send", json=payload, headers=self._headers())
        r.raise_for_status()
        sent = r.json()
        rfc_id = ""
        try:  # the Message-ID is only needed for threading; never fail a completed send over it
            meta = self._get(f"/messages/{sent['id']}", format="metadata", metadataHeaders="Message-Id")
            rfc_id = next((h["value"] for h in meta.get("payload", {}).get("headers", [])
                           if h["name"].lower() == "message-id"), "")
        except Exception:
            pass
        return dict(id=sent["id"], thread_id=sent.get("threadId", ""), rfc_id=rfc_id)

    def send(self, to: str, subject: str, body: str) -> None:
        self.send_message(to, subject, body)
