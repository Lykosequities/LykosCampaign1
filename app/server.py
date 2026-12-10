"""Entry point for the web server: `uvicorn app.server:app`."""
from .main import create_app

app = create_app()
