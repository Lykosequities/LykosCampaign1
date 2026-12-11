"""Reads one Granola note, found from the link pasted on the deal."""
import re
import time

import httpx

API = "https://public-api.granola.ai/v1"
NOTE_ID = re.compile(r"not_[A-Za-z0-9]{14}", re.I)
SCAN_PAGES = 5  # 150 newest notes
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


class NoteNotFound(Exception):
    pass


class Granola:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=API, headers={"Authorization": f"Bearer {api_key}"}, timeout=60,
                                  transport=transport)

    def _candidates(self, hints: list[str]):
        """Note ids to try, most likely first: searches built from the deal, then the newest notes."""
        seen = set()

        def page_through(method, path, pages, **kwargs):
            cursor = None
            for _ in range(pages):
                if method == "POST":
                    r = self._http.post(path, json={**kwargs, "page_size": 30, **({"cursor": cursor} if cursor else {})})
                else:
                    r = self._http.get(path, params={"page_size": 30, **({"cursor": cursor} if cursor else {})})
                r.raise_for_status()
                page = r.json()
                for note in page.get("notes") or []:
                    if note.get("id") and note["id"] not in seen:
                        seen.add(note["id"])
                        yield note["id"]
                cursor = page.get("cursor")
                if not page.get("hasMore") or not cursor:
                    return

        for hint in hints:
            if "." in hint and " " not in hint:  # an email address or domain
                yield from page_through("POST", "/notes/search", 1, participant=hint)
            else:
                yield from page_through("POST", "/notes/search", 1, keywords=[hint[:200]])
        yield from page_through("GET", "/notes", SCAN_PAGES)

    def _find(self, link: str, hints: list[str]) -> str:
        """The API uses its own not_ ids and its note lists carry no links, so open candidates one by
        one until a note's own link matches the pasted one."""
        direct = NOTE_ID.search(link)
        if direct:
            return direct.group(0)
        wanted = UUID.search(link)
        if not wanted:
            raise NoteNotFound("That doesn't look like a Granola note link")
        checked = 0
        for note_id in self._candidates(hints):
            r = self._http.get(f"/notes/{note_id}")
            time.sleep(0.25)  # stay under Granola's 5 requests a second
            checked += 1
            if r.status_code == 200 and wanted.group(0).lower() in (r.json().get("web_url") or "").lower():
                return note_id
        raise NoteNotFound(f"No match among the {checked} most recent notes this Granola key can read. Check the "
                           "key covers your personal notes and that the note has a summary")

    def note(self, link: str, note_id: str | None = None, hints: list[str] | None = None) -> tuple[str, str, str]:
        """Return (title, text, note id) for the note behind a pasted link. Pass the id once known to skip the search."""
        note_id = note_id or self._find(link, [h for h in (hints or []) if h])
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
        return n.get("title") or "Untitled", "\n".join(parts), note_id
