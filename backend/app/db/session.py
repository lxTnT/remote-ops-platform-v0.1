from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


def create_database_engine(database_url: str | None = None) -> Engine:
    url = database_url or get_settings().database_url.get_secret_value()
    engine = create_engine(url, pool_pre_ping=True)

    if engine.dialect.name == "mysql":

        @event.listens_for(engine, "connect")
        def set_mysql_session_time_zone(
            dbapi_connection: object, _connection_record: object
        ) -> None:
            cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
            try:
                cursor.execute("SET time_zone = '+00:00'")
            finally:
                cursor.close()

    return engine


engine = create_database_engine()
SessionLocal = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
