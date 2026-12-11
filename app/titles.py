"""Reads a job title to decide who escalation may contact, and in what order."""
import re

# Escalation order: deal-level people first, senior management last.
ORDER = ["Director", "VP/SVP", "Principal", "Associate", "Analyst", "Senior Management"]
SENIOR = re.compile(r"\b(chief|c[efoi]o|founder|co-founder|owner|partner|managing (director|principal|member)|"
                    r"head of|chairman|chair)\b|(?<!vice )\bpresident\b", re.I)
RULES = [("VP/SVP", re.compile(r"vice president|\b[se]?vp\b", re.I)), ("Director", re.compile(r"\bdirector\b", re.I)),
         ("Principal", re.compile(r"\bprincipal\b", re.I)), ("Associate", re.compile(r"\bassociate\b", re.I)),
         ("Analyst", re.compile(r"\banalyst\b", re.I))]
LEGAL = re.compile(r"\b(legal|counsel|attorney|lawyer|paralegal)\b", re.I)
ACCOUNTING = re.compile(r"\b(account(ing|ant)|controller|comptroller|tax|audit|bookkeep|payable|treasury)\b", re.I)
OTHER = re.compile(r"\b(hr|pr|it)\b|\b(human resources|talent|recruit|people ops|marketing|communications|brand|"
                   r"information technology|software|engineer|developer|data scien|operations|office manager|"
                   r"assistant|administrat|receptionist|compliance|investor relations|facilities|"
                   r"property manage|leasing|construction manage)", re.I)


def tier(title: str, label: str = "") -> str | None:
    if label in ORDER:
        return label
    if not title:
        return None
    if SENIOR.search(title):
        return "Senior Management"
    return next((name for name, rule in RULES if rule.search(title)), None)


def function(title: str, label: str = "") -> str | None:
    if label:
        return label
    if not title:
        return None
    if LEGAL.search(title):
        return "Legal"
    if ACCOUNTING.search(title):
        return "Accounting"
    if OTHER.search(title):
        return "Other"
    return "Real Estate/Investments"


def eligible(title: str, tier_label: str = "", function_label: str = "") -> bool:
    """Escalation only goes to people with a known seniority in a deal-making function."""
    return tier(title, tier_label) is not None and function(title, function_label) == "Real Estate/Investments"


def sort_key(title: str, tier_label: str = "") -> int:
    t = tier(title, tier_label)
    return ORDER.index(t) if t in ORDER else len(ORDER)
