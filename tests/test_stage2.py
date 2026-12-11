import io

import httpx
from sqlalchemy import create_engine, inspect, select, text

from app import attio
from app.db import add_missing_columns
from app.extract import extract
from app.feedback import send_digest, sort_replies
from app.gmail import _body, sponsor_query
from app.granola import Granola
from app.llm import LLM
from app.models import AttioWrite, Company, Deal, DealFirm, Document, Person, Ranking
from app.ranking import MATERIALS_CAP, materials_text
from conftest import ATTIO_WRITES


def xlsx_bytes():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Units", 148])
    for i in range(40):
        wb.active.append([f"Line item {i}", i * 1000, "underwriting assumption text"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


_DOCX = None


def docx_bytes():
    """Built once: a .docx is a zip with timestamps, so two builds are not byte-identical."""
    global _DOCX
    if _DOCX is None:
        _DOCX = _build_docx()
    return _DOCX


def _build_docx():
    from docx import Document as Doc
    d = Doc()
    d.add_paragraph("Metairie Tower Residences offering memorandum. " * 20)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def pptx_bytes():
    from pptx import Presentation
    from pptx.util import Inches
    p = Presentation()
    slide = p.slides.add_slide(p.slide_layouts[5])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text_frame.text = "Sponsor track record " * 30
    buf = io.BytesIO()
    p.save(buf)
    return buf.getvalue()


def pdf_bytes():
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.save(buf) if hasattr(w, "save") else w.write(buf)
    return buf.getvalue()


def test_extract_reads_each_file_type():
    assert "148" in extract("model.xlsx", xlsx_bytes())[0]
    assert "offering memorandum" in extract("OM.docx", docx_bytes())[0] and extract("OM.docx", docx_bytes())[1] == ""
    assert "track record" in extract("deck.pptx", pptx_bytes())[0]
    assert "scanned" in extract("scan.pdf", pdf_bytes())[1]  # no text layer -> warned, not silently empty
    assert "can't be read" in extract("photo.png", b"x")[1]
    assert "Could not read" in extract("broken.docx", b"not a zip")[1]


def test_new_columns_are_added_to_an_existing_database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    with engine.begin() as c:  # a stage 1 table, before the new columns existed
        c.execute(text("CREATE TABLE deals (id INTEGER PRIMARY KEY, name VARCHAR)"))
        c.execute(text("INSERT INTO deals (id, name) VALUES (1, 'Old')"))
    add_missing_columns(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("deals")}
    assert {"sponsor_email", "brief", "ranked_at"} <= cols
    with engine.connect() as c:
        assert c.execute(text("SELECT name, brief FROM deals")).one() == ("Old", None)


def test_sponsor_query_rejects_anything_that_could_change_the_search():
    assert sponsor_query("a@b.com", "b.com") == "{from:a@b.com to:a@b.com cc:a@b.com from:b.com to:b.com cc:b.com}"
    assert sponsor_query("a@b.com} OR in:anywhere {", "") == ""


def test_gmail_body_drops_quoted_history():
    import base64
    raw = "Thanks, we will pass.\n\nOn Mon, Dec 7, 2026 at 9:00 AM Henry <h@x.com> wrote:\n> Teaser attached"
    payload = {"mimeType": "multipart/alternative", "parts": [
        {"mimeType": "text/plain", "body": {"data": base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")}}]}
    assert _body(payload) == "Thanks, we will pass."


def test_granola_finds_note_from_pasted_link(monkeypatch):
    """Granola's note lists carry no links, so the note is found by opening candidates and comparing web_url."""
    import app.granola as g
    monkeypatch.setattr(g.time, "sleep", lambda s: None)
    uuid, opened = "f3e45e0f-24cc-480b-9a6c-8b1f5e3d7a2c", []
    notes = {"not_aaaaaaaaaaaaaa": "https://notes.granola.ai/d/11111111-1111-1111-1111-111111111111",
             "not_1d3tmYTlCICgjy": f"https://notes.granola.ai/d/{uuid}"}

    def handler(req):
        import json
        path = req.url.path
        if path == "/v1/notes/search":
            body = json.loads(req.content)
            assert body.get("participant") == "sponsor.com" or body.get("keywords") == ["Metairie"]
            return httpx.Response(200, json={"notes": [{"id": "not_aaaaaaaaaaaaaa"}], "hasMore": False, "cursor": None})
        if path == "/v1/notes":
            if "cursor" not in req.url.params:
                return httpx.Response(200, json={"notes": [{"id": "not_aaaaaaaaaaaaaa"}], "hasMore": True, "cursor": "c2"})
            return httpx.Response(200, json={"notes": [{"id": "not_1d3tmYTlCICgjy"}], "hasMore": False, "cursor": None})
        note_id = path.rsplit("/", 1)[1]
        opened.append((note_id, req.url.params.get("include")))
        return httpx.Response(200, json={"title": "Intro", "web_url": notes[note_id], "summary_markdown": "148 units",
                                         "attendees": [{"name": "Ann"}],
                                         "transcript": [{"speaker": {"attribution": "them"}, "text": "We need 12 million"}]})

    client = Granola("k", transport=httpx.MockTransport(handler))
    title, body, note_id = client.note(f"https://notes.granola.ai/d/{uuid}?x=1", hints=["sponsor.com", "Metairie"])
    assert (title, note_id) == ("Intro", "not_1d3tmYTlCICgjy") and "148 units" in body and "them: We need 12 million" in body
    assert [o[0] for o in opened] == ["not_aaaaaaaaaaaaaa", "not_1d3tmYTlCICgjy", "not_1d3tmYTlCICgjy"]  # each candidate once
    opened.clear()
    client.note("ignored", note_id="not_1d3tmYTlCICgjy")  # later refreshes skip the search
    assert opened == [("not_1d3tmYTlCICgjy", "transcript")]
    try:
        client.note("https://notes.granola.ai/d/99999999-9999-9999-9999-999999999999")
        assert False
    except g.NoteNotFound as e:
        assert "2 most recent notes" in str(e)


def test_llm_uses_structured_output_and_reports_problems():
    import json
    seen = {}

    def ok(req):
        seen.update(json.loads(req.content))
        answer = {"rankings": [{"id": "c1", "tier": "Strong", "score": 80, "reason": "r"}]}
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [
            {"type": "thinking", "thinking": "..."}, {"type": "text", "text": json.dumps(answer)}]})

    out = LLM("k", "claude-sonnet-5-5", transport=httpx.MockTransport(ok)).rank("brief", [{"id": "c1"}])
    assert out[0]["tier"] == "strong"  # capitalisation normalised
    assert "tools" not in seen and "tool_choice" not in seen  # forced tool calls are rejected by current models
    fmt = seen["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    assert fmt["schema"]["properties"]["rankings"]["items"]["additionalProperties"] is False

    def fails(response):
        try:
            LLM("k", "m", transport=httpx.MockTransport(lambda r: response)).rank("b", [{"id": "c1"}])
        except RuntimeError as e:
            return str(e)

    assert "401" in fails(httpx.Response(401, json={"error": {"message": "invalid x-api-key"}}))
    assert "cut off" in fails(httpx.Response(200, json={"stop_reason": "max_tokens", "content": [{"type": "text", "text": "{"}]}))
    assert "expected format" in fails(httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": "sorry"}]}))


def make_deal(client, **extra):
    client.post("/sync")
    data = {"name": "Metairie", "asset_type": "Multifamily", "check_size": "12", "notes": "148-unit adaptive reuse",
            "sponsor_email": "ann@sponsor.com", "sponsor_domain": "sponsor.com",
            "granola_url": "https://notes.granola.ai/d/f3e45e0f-24cc-480b-9a6c-8b1f5e3d7a2c", **extra}
    r = client.post("/deals", data=data, files=[("files", ("OM.docx", docx_bytes())), ("files", ("model.xlsx", xlsx_bytes())),
                                                 ("files", ("photo.png", b"x"))])
    assert r.status_code == 303 and "photo.png" in r.headers["location"]


def test_materials_ranking_and_reranking(client, factory, fakes):
    fakes["gmail"].threads["t1"] = dict(match=["ann@sponsor.com"], subject="Metairie equity", key="m1", sender="ann@sponsor.com",
                                        text="We are raising $12MM of LP equity.")
    make_deal(client)
    s = factory()
    deal = s.get(Deal, 1)
    assert [d.filename for d in deal.documents] == ["OM.docx", "model.xlsx"]
    assert deal.granola_title == "Sponsor intro call" and len(deal.threads) == 1
    assert deal.granola_note_id == "not_1d3tmYTlCICgjy" and fakes["granola"].seen[1] == ["ann@sponsor.com", "sponsor.com", "Metairie"]
    text_sent = materials_text(deal)
    for expected in ["148-unit adaptive reuse", "offering memorandum", "Line item 3", "148 units, $12MM", "raising $12MM"]:
        assert expected in text_sent
    assert client.post("/deals/1/rank").status_code == 303
    s = factory()
    ranks = {r.company_id: r for r in s.scalars(select(Ranking))}
    assert set(ranks) == {"c1", "c2", "c4"}  # c3 is Do Not Contact and is never sent to Claude; made-up ids ignored
    assert ranks["c1"].tier == "strong" and s.get(Deal, 1).brief.startswith("BRIEF")
    page = client.get("/deals/1/select").text
    order = [page.index(n) for n in ["Alpha Capital", "Delta Empty", "Beta Partners", "Gamma Blocked"]]
    assert order == sorted(order) and "Multifamily LP equity in range." in page
    assert "Gamma Blocked" not in client.get("/deals/1/select?tier=strong").text
    # new material marks the ranking out of date; the document can be downloaded and removed
    assert "Out of date" not in client.get("/deals/1/materials").text
    client.post("/deals/1/documents", files=[("files", ("deck.pptx", pptx_bytes()))])
    assert "Out of date" in client.get("/deals/1/materials").text
    assert client.get("/deals/1/documents/1").content == docx_bytes()
    assert client.get("/deals/2/documents/1").status_code == 404
    client.post("/deals/1/documents/3/delete")
    assert factory().get(Document, 3) is None


def test_materials_are_capped_without_dropping_a_section(client, factory):
    make_deal(client, notes="D" * (MATERIALS_CAP * 2))
    out = materials_text(factory().get(Deal, 1))
    assert len(out) < MATERIALS_CAP * 1.1 and "[truncated]" in out and "offering memorandum" in out


def test_reply_sorting_writes_deal_history_and_respects_manual_status(client, factory, services, fakes):
    make_deal(client)
    client.post("/deals/1/select", data={"company": ["c1", "c2"]})
    s = factory()
    firms = {f.company_id: f for f in s.scalars(select(DealFirm))}
    fakes["gmail"].threads["r1"] = dict(match=["from:bob@alpha.com"], subject="Re: Metairie", key="k1",
                                        sender="Bob <bob@alpha.com>", text="Thanks but we will pass.")
    client.post(f"/deals/1/firms/{firms['c2'].id}/status", data={"status": "queued"})  # set by hand
    fakes["gmail"].threads["r2"] = dict(match=["from:dan@beta.com"], subject="Re", key="k2", sender="dan@beta.com", text="we pass")
    assert "Updated 1 firm" in client.post("/deals/1/sort-replies").headers["location"].replace("%20", " ")
    s = factory()
    alpha = s.get(DealFirm, firms["c1"].id)
    assert (alpha.status, alpha.status_source, alpha.feedback) == ("pass", "auto", "Not doing ground-up this year.")
    assert s.get(DealFirm, firms["c2"].id).status == "queued"
    path, values = ATTIO_WRITES[-1]
    assert path.endswith("/objects/companies/records/c1")
    assert values["deal_history"].startswith("Jan 2026, Old Deal: Passed.\n") and "Metairie: Passed. Not doing ground-up" in values["deal_history"]
    # same reply again: no second Claude call, no duplicate Attio line
    calls = len(fakes["llm"].calls)
    sort_replies(s, services, s.get(Deal, 1))
    assert len(fakes["llm"].calls) == calls and len(ATTIO_WRITES) == 1
    assert "Metairie: Passed" in client.get("/activity").text


def test_opt_out_reply_ticks_do_not_contact_on_the_person(client, factory, fakes):
    make_deal(client)
    client.post("/deals/1/select", data={"company": ["c1"]})
    fakes["gmail"].threads["r1"] = dict(match=["from:bob@alpha.com"], subject="Re", key="k1", sender="Bob <bob@alpha.com>",
                                        text="please unsubscribe me")
    client.post("/deals/1/sort-replies")
    s = factory()
    assert s.get(Person, "p2").do_not_contact is True and s.scalars(select(DealFirm)).one().status == "needs_review"
    assert ("/v2/objects/people/records/p2", {"do_not_contact": True}) in ATTIO_WRITES


def test_failed_attio_write_is_logged_not_hidden(client, factory, services):
    make_deal(client)
    client.post("/deals/1/select", data={"company": ["c1"]})
    services.attio = lambda: None
    client.post("/deals/1/firms/1/status", data={"status": "interested"})
    w = factory().scalars(select(AttioWrite)).one()
    assert "Not written to Attio" in w.error and "Not written to Attio" in client.get("/activity").text


def test_daily_digest_sends_once(client, factory, services, fakes, monkeypatch):
    import app.feedback as fb
    from datetime import datetime

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 18, 0, tzinfo=tz)

    monkeypatch.setattr(fb, "datetime", Clock)
    make_deal(client)
    client.post("/deals/1/select", data={"company": ["c1"]})
    client.post("/deals/1/firms/1/status", data={"status": "interested"})
    s = factory()
    assert send_digest(s, services) is True and send_digest(s, services) is False
    to, subject, body = fakes["gmail"].sent[0]
    assert to == "henry@lykosequities.com" and "1 Attio update" in subject and "Alpha Capital (Deal History)" in body


def test_status_report_export_and_delete(client, factory):
    from openpyxl import load_workbook
    make_deal(client)
    client.post("/deals/1/select", data={"company": ["c1", "c2", "c3"]})
    client.post("/deals/1/firms/1/status?to=report", data={"status": "pass"})
    client.post("/deals/1/firms/1/feedback", data={"feedback": "Too small for them."})
    r = client.get("/deals/1/report.xlsx")
    rows = [[c.value for c in row] for row in load_workbook(io.BytesIO(r.content)).active.iter_rows()]
    assert rows == [["Company", "Status", "Feedback"], ["Alpha Capital", "Passed", "Too small for them."],
                    ["Beta Partners", "Not yet contacted", None]]  # the Do Not Contact firm is left out
    assert "status report" in r.headers["content-disposition"]
    client.post("/deals/1/delete", data={"confirm": "wrong"})
    assert factory().get(Deal, 1) is not None
    client.post("/deals/1/delete", data={"confirm": "Metairie"})
    s = factory()
    assert s.get(Deal, 1) is None and s.query(Document).count() == 0 and s.query(DealFirm).count() == 0
    assert s.get(Company, "c1") is not None


def test_bad_sponsor_input_is_refused(client):
    client.post("/sync")
    assert client.post("/deals", data={"name": "X", "sponsor_email": "not-an-email"}).status_code == 400


def test_pages_render_without_any_connections(factory, attio_client):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.services import Services
    c = TestClient(create_app(factory, attio_client, Services(gmail=lambda s: None, granola=lambda: None, llm=lambda: None, background=False)), follow_redirects=False)
    c.post("/login", data={"password": "test-password"})
    c.post("/sync")
    c.post("/deals", data={"name": "Bare", "granola_url": "https://notes.granola.ai/d/x", "sponsor_domain": "s.com"})
    page = c.get("/deals/1/materials").text
    assert "add GRANOLA_API_KEY" in page and "connect the mailbox" in page and "Ranking needs ANTHROPIC_API_KEY" in page
    for path in ["/connections", "/activity", "/deals/1/report", "/deals/1/select", "/deals/1"]:
        assert c.get(path).status_code == 200
    assert "ANTHROPIC_API_KEY" in c.post("/deals/1/rank").headers["location"]
