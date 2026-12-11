"""Entry point for the web server: `uvicorn app.server:app`."""
from sqlalchemy import update

from . import engine, jobs
from .main import create_app
from .models import Deal

app = create_app()

with app.state.factory() as s:
    # A ranking cut off by a restart would otherwise show as running forever.
    s.execute(update(Deal).where(Deal.rank_state == "running").values(
        rank_state="error", rank_message="Interrupted by a restart. Rank again."))
    s.commit()
    engine.recover_stuck(s)

jobs.start(app.state.factory, app.state.services)
