"""Who gets the first email at a firm, which address, and how well the firm fits a deal."""
from .models import Company, Deal, Person


def pick_email(person: Person, company: Company | None) -> tuple[str, str]:
    """Return (address, warning). Stage 1 rule: with several addresses, prefer the one on
    the company's own domain. Per-address reply history arrives with the mailbox in stage 2."""
    emails = person.emails or []
    if not emails:
        return "", "No email address on file"
    if len(emails) == 1:
        return emails[0], ""
    domains = {d.lower() for d in (company.domains if company else [])}
    for e in emails:
        if e.split("@")[-1].lower() in domains:
            return e, ""
    return emails[0], "Several addresses and none match the firm's domain"


def pick_main_contact(company: Company) -> tuple[Person | None, str]:
    """Main contact = the person at the firm with the most recent email interaction."""
    usable = [p for p in company.people if p.emails and not p.do_not_contact]
    if not usable:
        return None, "No usable contact at this firm"
    with_history = [p for p in usable if p.last_email_at]
    if with_history:
        return max(with_history, key=lambda p: p.last_email_at), ""
    return sorted(usable, key=lambda p: p.name)[0], "No email history with anyone here; check the pick"


def fit_issues(deal: Deal, c: Company) -> list[str]:
    """Mismatches between a deal and what the firm says it invests in. Blank Attio fields never count."""
    out = []
    if deal.asset_type and c.asset_types and deal.asset_type not in c.asset_types:
        out.append(f"Asset type: firm does not list {deal.asset_type}")
    if deal.check_size is not None:
        if c.check_min is not None and deal.check_size < c.check_min:
            out.append(f"Check ${deal.check_size:g}MM is below the firm's ${c.check_min:g}MM minimum")
        if c.check_max is not None and deal.check_size > c.check_max:
            out.append(f"Check ${deal.check_size:g}MM is above the firm's ${c.check_max:g}MM maximum")
    if deal.location and c.target_locations and deal.location not in c.target_locations:
        out.append(f"Location: firm does not target {deal.location}")
    if deal.market and c.markets and deal.market not in c.markets:
        out.append(f"Market: firm does not list {deal.market}")
    capital = {"LP Equity": c.lp_equity, "Pref/Mezz": c.pref_mezz}
    if deal.capital_type in capital and any(capital.values()) and not capital[deal.capital_type]:
        out.append(f"Capital: firm is not marked for {deal.capital_type}")
    build = {"Ground Up": c.ground_up, "Existing Asset": c.existing_asset}
    if deal.build_type in build and any(build.values()) and not build[deal.build_type]:
        out.append(f"Firm is not marked for {deal.build_type}")
    return out
