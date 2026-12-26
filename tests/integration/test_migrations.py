from alembic import command

from tests.shared.database import alembic_config


def test_an_empty_database_migrates_to_head_and_matches_the_models():
    # The database is a copy of the template: an empty database after `upgrade head`.
    # `check` raises if it is not at head or if a model differs from the migrations.
    command.check(alembic_config())
