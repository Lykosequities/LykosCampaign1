"""Reads one Granola note, found from the link pasted on the deal."""
import re

import httpx

API = "https://public-api.granola.ai/v1"
NOTE_ID = re.compile(r"not_[A-Za-z0-9]{14}", re.I)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


class NoteNotFound(Exception):
    pass


class Granola:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=API, headers={"Authorization": f"Bearer {api_key}"}, timeout=60,
                                  transport=transport)

    def _find_id(self, link: str) -> str:
        """The API wants a not_ id; a pasted link carries a different id, so match it against the note list."""
        direct = NOTE_ID.search(link)
        if direct:
            return direct.group(0)
        wanted = UUID.search(link)
        if not wanted:
            raise NoteNotFound("That doesn't look like a Granola note link")
        cursor = None
        for _ in range(60):  # up to 60 pages of notes
            r = self._http.get("/notes", params={"cursor": cursor} if cursor else None)
            r.raise_for_status()
            page = r.json()
            for note in page.get("notes") or page.get("data") or []:
                if wanted.group(0).lower() in (note.get("web_url") or "").lower():
                    return note["id"]
            cursor = page.get("cursor")
            if not page.get("hasMore") or not cursor:
                break
        raise NoteNotFound("The Granola key can't see a note with that link")

    def note(self, link: str) -> tuple[str, str]:
        """Return (title, text) for the note behind a pasted link."""
        note_id = self._find_id(link)
        r = self._http.get(f"/notes/{note_id}", params={"include": "transcript"})
        if r.status_code == 413:  # transcript too large to inline; the summary is enough
            r = self._http.get(f"/notes/{note_id}")
        if r.status_code == 404:
            raise NoteNotFound("Granola has no summary for that note yet, or the key can't read it")
        r.raise_for_status()
        n = r.json()
        people = ", ".join(a.get("name") or a.get("email") or "" for a in n.get("attendees") or [])
        parts = [f"Meeting: {n.get('title') or 'Untitled'}", f"Date: {n.get('created_at', '')}", f"Attendees: {people}",
                 "", "Summary:", n.get("summary_markdown") or n.get("summary_text") or ""]
        if n.get("private_notes_markdown") or n.get("private_notes_text"):
            parts += ["", "Private notes:", n.get("private_notes_markdown") or n.get("private_notes_text")]
        if n.get("transcript"):
            lines = [f"{(t.get('speaker') or {}).get('name') or (t.get('speaker') or {}).get('attribution', '')}: "
                     f"{t.get('text', '')}" for t in n["transcript"]]
            parts += ["", "Transcript:", "\n".join(lines)[:60000]]
        return n.get("title") or "Untitled", "\n".join(parts)
