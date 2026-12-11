"""Hourly background work: pull new notes and emails, sort replies, send the daily Attio notice."""
import threading
import time

from sqlalchemy import select

from .feedback import send_digest, sort_replies
from .models import Deal
from .ranking import refresh_sources


def run_once(factory, services) -> None:
    with factory() as s:
        for deal_id in s.scalars(select(Deal.id)).all():
            try:
                deal = s.get(Deal, deal_id)
                if deal.rank_state != "running":
                    refresh_sources(s, services, deal)
                sort_replies(s, services, deal)
            except Exception:
                s.rollback()  # one deal's problem must not stop the others
        try:
            send_digest(s, services)
        except Exception:
            s.rollback()


def start(factory, services, every_seconds: int = 3600) -> None:
    def loop():
        time.sleep(60)
        while True:
            try:
                run_once(factory, services)
            except Exception:
                pass
            time.sleep(every_seconds)

    threading.Thread(target=loop, daemon=True).start()
