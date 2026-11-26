"""Keep the latest verified browser certificate observation supplied by the host operator."""

import sys
from datetime import datetime, timezone

from sqlalchemy import Integer
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.db.base import Base
from app.db.models import table_args


class BrowserCertificateObservation(Base):
    __tablename__ = "browser_certificate_observations"
    __table_args__ = table_args()

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    observed_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)


def record(session: Session, observed_at: datetime, expires_at: datetime) -> None:
    """Keep the newest successful host-side chain and hostname verification."""
    if observed_at.tzinfo is None or expires_at.tzinfo is None or expires_at <= observed_at:
        raise ValueError("invalid certificate observation")
    observed = observed_at.astimezone(timezone.utc).replace(tzinfo=None)
    expires = expires_at.astimezone(timezone.utc).replace(tzinfo=None)
    row = session.get(BrowserCertificateObservation, 1, with_for_update=True)
    if row is None:
        try:
            with session.begin_nested():
                session.add(
                    BrowserCertificateObservation(id=1, observed_at=observed, expires_at=expires)
                )
                session.flush()
            return
        except IntegrityError:
            row = session.get(BrowserCertificateObservation, 1, with_for_update=True)
            if row is None:
                raise
    if observed >= row.observed_at:
        row.observed_at = observed
        row.expires_at = expires


if __name__ == "__main__":
    from app.db.session import SessionLocal

    observed_arg, expires_arg = sys.argv[1:]
    with SessionLocal.begin() as db:
        record(db, datetime.fromisoformat(observed_arg), datetime.fromisoformat(expires_arg))
