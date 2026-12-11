"""Pulls a deal's outside material (Granola note, sponsor emails) and ranks every Attio company against it."""
import threading

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .gmail import sponsor_query
from .models import STATUS_LABELS, Company, Deal, DealFirm, Ranking, SponsorThread, now

MATERIALS_CAP = 300_000  # characters sent to Claude for the deal brief
BATCH = 20


def refresh_sources(s, services, deal: Deal) -> bool:
    """Pull the Granola note and sponsor threads. Returns True when anything new arrived."""
    changed, problems = False, []
    if deal.granola_url:
        client = services.granola()
        if not client:
            problems.append("Granola: add GRANOLA_API_KEY in Railway")
        else:
            try:
                hints = [deal.sponsor_email or "", deal.sponsor_domain or "", deal.name]
                title, text, deal.granola_note_id = client.note(deal.granola_url, deal.granola_note_id, hints)
                if text != (deal.granola_text or ""):
                    deal.granola_title, deal.granola_text, changed = title, text, True
            except Exception as e:
                problems.append(f"Granola: {e}"[:200])
    query = sponsor_query(deal.sponsor_email or "", deal.sponsor_domain or "")
    if query:
        mail = services.gmail(s)
        if not mail:
            problems.append("Email: connect the mailbox on the Connections page")
        else:
            try:
                have = {t.thread_id: t for t in deal.threads}
                for tid in mail.search_threads(query):
                    data = mail.thread(tid)
                    row = have.get(tid)
                    if row and row.last_key == data["last_key"]:
                        continue
                    if not row:
                        row = SponsorThread(deal_id=deal.id, thread_id=tid)
                        deal.threads.append(row)
                    row.subject, row.last_key, row.text, changed = data["subject"], data["last_key"], data["text"], True
            except Exception as e:
                problems.append(f"Email: {type(e).__name__}: {e}"[:200])
    deal.source_error = "; ".join(problems) or None
    deal.sources_checked_at = now()
    if changed:
        deal.materials_at = now()
    s.commit()
    return changed


def materials_text(deal: Deal) -> str:
    sections = [("Deal name", deal.name)]
    facts = [f"Asset type: {deal.asset_type}", f"Equity check: ${deal.check_size:g}MM" if deal.check_size else "",
             f"Location: {deal.location}", f"Market: {deal.market}", f"Capital: {deal.capital_type}",
             f"Build: {deal.build_type}"]
    sections.append(("Deal facts entered by the broker", "\n".join(f for f in facts if f and not f.endswith(": "))))
    if deal.notes:
        sections.append(("Broker's description", deal.notes))
    for d in deal.documents:
        if d.text:
            sections.append((f"Document: {d.filename}", d.text))
    if deal.granola_text:
        sections.append(("Meeting note (Granola)", deal.granola_text))
    for t in deal.threads:
        sections.append((f"Email thread with sponsor: {t.subject}", t.text))
    total = sum(len(t) for _, t in sections)
    out = []
    for label, text in sections:
        if total > MATERIALS_CAP:  # shrink every section in proportion so nothing is dropped whole
            keep = max(500, int(len(text) * MATERIALS_CAP / total))
            if len(text) > keep:
                text = text[:keep] + "\n[truncated]"
        out.append(f"### {label}\n{text}")
    return "\n\n".join(out)


def _profile(c: Company, past: list[str]) -> dict:
    p = {"id": c.id, "name": c.name}
    for key, value in [
        ("description", (c.description or "")[:600]), ("capital_strategy", c.capital_strategies),
        ("asset_types", c.asset_types), ("target_locations", c.target_locations), ("markets", c.markets),
        ("check_size_min_mm", c.check_min), ("check_size_max_mm", c.check_max), ("lp_equity", c.lp_equity),
        ("pref_mezz", c.pref_mezz), ("ground_up", c.ground_up), ("existing_asset", c.existing_asset),
        ("broker_notes", (c.raw_notes or "")[:2500]), ("summary", (c.ai_summary or "")[:1200]),
        ("deal_history", (c.deal_history or "")[:1500]), ("history_in_app", past),
    ]:
        if value not in (None, "", []):
            p[key] = value
    return p


def run_ranking(factory, services, deal_id: int) -> None:
    """Summarise the deal, then rank every company that is not Do Not Contact. Safe to run in a thread."""
    with factory() as s:
        deal = s.get(Deal, deal_id)
        if not deal:
            return
        try:
            llm = services.llm()
            if not llm:
                raise RuntimeError("Add ANTHROPIC_API_KEY in Railway to rank companies")
            started = now()
            refresh_sources(s, services, deal)
            deal.rank_message = "Reading the deal materials"
            s.commit()
            deal.brief = llm.brief(materials_text(deal))
            s.commit()
            companies = s.scalars(select(Company).where(Company.do_not_contact.is_(False)).order_by(Company.name)).all()
            past = {}
            for f in s.scalars(select(DealFirm).options(selectinload(DealFirm.deal)).where(DealFirm.deal_id != deal.id)):
                if f.status in ("interested", "pass", "no_response"):
                    line = f"{f.deal.name}: {STATUS_LABELS[f.status]}" + (f". {f.feedback}" if f.feedback else "")
                    past.setdefault(f.company_id, []).append(line[:300])
            results = {}
            for i in range(0, len(companies), BATCH):
                batch = companies[i:i + BATCH]
                deal.rank_message = f"Ranking companies {i + 1} to {i + len(batch)} of {len(companies)}"
                s.commit()
                ids = {c.id for c in batch}
                for attempt in range(2):  # second pass covers anything Claude skipped
                    todo = [c for c in batch if c.id not in results]
                    if not todo:
                        break
                    for r in llm.rank(deal.brief, [_profile(c, past.get(c.id, [])) for c in todo]):
                        if r.get("id") in ids and r.get("tier") in ("strong", "possible", "unlikely"):
                            results[r["id"]] = r
            for old in list(deal.rankings):
                s.delete(old)
            s.flush()
            for c in companies:
                r = results.get(c.id)
                s.add(Ranking(deal_id=deal.id, company_id=c.id, tier=r["tier"] if r else "unranked",
                              score=max(0, min(100, int(r.get("score", 0)))) if r else 0,
                              reason=(r.get("reason") or "")[:600] if r else "Claude returned no result; rank again."))
            deal.ranked_at, deal.rank_state, deal.rank_message = started, None, None
            s.commit()
        except Exception as e:
            s.rollback()
            deal = s.get(Deal, deal_id)
            deal.rank_state, deal.rank_message = "error", str(e)[:300]
            s.commit()


def start_ranking(factory, services, deal_id: int) -> None:
    with factory() as s:
        deal = s.get(Deal, deal_id)
        if deal.rank_state == "running":
            return
        deal.rank_state, deal.rank_message = "running", "Starting"
        s.commit()
    if services.background:
        threading.Thread(target=run_ranking, args=(factory, services, deal_id), daemon=True).start()
    else:
        run_ranking(factory, services, deal_id)
