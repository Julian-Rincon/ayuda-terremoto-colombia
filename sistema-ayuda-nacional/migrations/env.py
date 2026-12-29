from alembic import context
from sqlalchemy import pool

from app import models  # noqa: F401 — registra todas las tablas en Base.metadata
from app.database import Base, engine as app_engine

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=app_engine.url.render_as_string(hide_password=False),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _correr_migraciones(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        # La conexión (y su bloqueo consultivo) la maneja quien llama.
        _correr_migraciones(connection)
        return

    with app_engine.connect() as connection:
        _correr_migraciones(connection)
        connection.commit()


config = context.config

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
