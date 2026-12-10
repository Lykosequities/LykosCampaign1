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
