"""
Aplicación programática de las migraciones de Alembic.

Se ejecuta al arrancar, en segundo plano, para que una base vacía (Neon) o una
base vieja creada con `create_all` queden en el esquema actual sin depender de
un paso manual. En Postgres se toma un bloqueo consultivo de transacción para
que dos instancias que arrancan a la vez no migren en paralelo.
"""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

RAIZ_BACKEND = Path(__file__).resolve().parent.parent
RUTA_ALEMBIC_INI = RAIZ_BACKEND / "alembic.ini"
RUTA_MIGRACIONES = RAIZ_BACKEND / "migrations"

# Clave fija (cualquier entero de 64 bits) para el bloqueo consultivo de
# migraciones. Distinta de la que usa la semilla.
CLAVE_BLOQUEO_MIGRACIONES = 744126001

# Esquema que dejaba `create_all` antes de adoptar Alembic (versión 0.1.0).
REVISION_PREVIA_A_ALEMBIC = "0001_inicial"


def _configuracion() -> Config:
    config = Config(str(RUTA_ALEMBIC_INI))
    config.set_main_option("script_location", str(RUTA_MIGRACIONES))
    return config


def bloquear_migraciones(connection) -> None:
    """Serializa migraciones concurrentes en Postgres con un lock de transacción."""
    if connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT pg_advisory_xact_lock(:clave)"),
            {"clave": CLAVE_BLOQUEO_MIGRACIONES},
        )


def limitar_esperas(connection) -> None:
    """
    Un bloqueo ajeno o una sentencia colgada debe terminar en error (que se
    registra y se reintenta), no en un arranque detenido sin explicación.
    SET LOCAL dura solo esta transacción, así que es seguro con PgBouncer.
    """
    if connection.dialect.name == "postgresql":
        connection.execute(text("SET LOCAL lock_timeout = '20s'"))
        connection.execute(text("SET LOCAL statement_timeout = '120s'"))


def aplicar_migraciones(engine) -> None:
    config = _configuracion()
    with engine.begin() as connection:
        limitar_esperas(connection)
        bloquear_migraciones(connection)
        inspector = inspect(connection)
        hay_alembic_version = inspector.has_table("alembic_version")
        hay_tablas_de_la_app = inspector.has_table("centros_locales")

        config.attributes["connection"] = connection
        try:
            if hay_tablas_de_la_app and not hay_alembic_version:
                # Una base creada antes de Alembic (create_all) ya tiene las
                # tablas de la revisión inicial: se marca en esa revisión (no
                # en "head") y luego se aplican las posteriores.
                command.stamp(config, REVISION_PREVIA_A_ALEMBIC)
            command.upgrade(config, "head")
        finally:
            config.attributes.pop("connection", None)
