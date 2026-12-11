import os


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "sqlite:///./local.db")
    # Railway hands out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver named.
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def app_password() -> str:
    return os.environ.get("APP_PASSWORD", "")


def session_secret() -> str:
    return os.environ.get("SESSION_SECRET", "")


def attio_api_key() -> str:
    return os.environ.get("ATTIO_API_KEY", "")


def anthropic_api_key() -> str:
    return os.environ.get("ANTHROPIC_API_KEY", "")


def anthropic_model() -> str:
    return os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")


def granola_api_key() -> str:
    return os.environ.get("GRANOLA_API_KEY", "")


def google_client_id() -> str:
    return os.environ.get("GOOGLE_CLIENT_ID", "")


def google_client_secret() -> str:
    return os.environ.get("GOOGLE_CLIENT_SECRET", "")


def mailbox() -> str:
    """The only mailbox the app may connect to."""
    return os.environ.get("MAILBOX", "henry@lykosequities.com").lower()


def apollo_api_key() -> str:
    return os.environ.get("APOLLO_API_KEY", "")


def daily_cap() -> int:
    """Most emails the app will send in one day."""
    return int(os.environ.get("DAILY_CAP", "50"))
