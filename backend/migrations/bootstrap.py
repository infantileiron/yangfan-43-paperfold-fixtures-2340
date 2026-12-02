"""Initial schema for a fresh Compose volume."""
from sqlalchemy import inspect, text

from src.models.account import Account
from src.models.audit import Event
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run

SCHEMA = (Account, Dataset, Run, Review, Event)


def _ensure_columns(engine):
    """对旧库补列（create_all 不会修改已存在的表）。"""
    inspector = inspect(engine)
    if "runs" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("runs")}
    with engine.begin() as connection:
        if "supplement_quota" not in columns:
            connection.execute(text("ALTER TABLE runs ADD COLUMN supplement_quota INTEGER"))


def migrate(engine):
    tables = [model.__table__ for model in SCHEMA]
    Account.metadata.create_all(engine, tables=tables)
    _ensure_columns(engine)
