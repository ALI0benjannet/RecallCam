"""Isolated integration test database. Roll back all synthetic rows after each case."""

import os

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def database():
    url = os.environ.get("RECALLCAM_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set RECALLCAM_TEST_DATABASE_URL to an isolated migrated PostgreSQL database.")
    engine = create_engine(url)
    with engine.connect() as connection:
        transaction = connection.begin()
        factory = sessionmaker(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield factory
        finally:
            transaction.rollback()
    engine.dispose()
