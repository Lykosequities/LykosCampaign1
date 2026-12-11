"""Background work. Every ten minutes: read replies and send what is due. Every hour: sync Attio, pull
new notes and sponsor emails, look for replies outside the campaign threads, send the daily Attio notice."""
import threading
import time

from sqlalchemy import select

from . import attio, engine
from .feedback import send_digest, sort_replies
from .models import Deal
from .ranking import refresh_sources


def run_hourly(factory, services) -> None:
    with factory() as s:
        try:
            client = services.attio()
            if client:
                attio.sync(s, client)  # picks up new contacts and Do Not Contact ticks
        except Exception:
            s.rollback()
        for deal_id in s.scalars(select(Deal.id).where(Deal.archived.isnot(True))).all():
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


run_once = run_hourly  # earlier name


def start(factory, services, tick_seconds: int = 600) -> None:
    def loop():
        time.sleep(60)
        n = 0
        while True:
            try:
                engine.tick(factory, services)
                if n % 6 == 0:
                    run_hourly(factory, services)
            except Exception:
                pass
            n += 1
            time.sleep(tick_seconds)

    threading.Thread(target=loop, daemon=True).start()
