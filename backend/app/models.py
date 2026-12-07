"""Tables of the backend: none yet -- the base only, the target of migrations."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base of every ORM model; its metadata is the target of migrations."""
