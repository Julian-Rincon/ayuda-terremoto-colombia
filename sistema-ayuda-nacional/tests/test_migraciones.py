from types import SimpleNamespace

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401 — registra las tablas
from app.database import Base
from app.migraciones import (
    RUTA_ALEMBIC_INI,
    RUTA_MIGRACIONES,
    aplicar_migraciones,
    bloquear_migraciones,
)
from tests import conftest


def _revision_cabeza() -> str:
    from alembic.config import Config

    cfg = Config(str(RUTA_ALEMBIC_INI))
    cfg.set_main_option("script_location", str(RUTA_MIGRACIONES))
    return ScriptDirectory.from_config(cfg).get_current_head()


def _motor_limpio():
    if conftest.TEST_DATABASE_URL.startswith("sqlite"):
        return create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    engine = conftest.build_test_engine()
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
        for tipo in (
            "categorianecesidad",
            "canalreporte",
            "urgenciareporte",
            "estadoenvio",
            "estadosolicitud",
            "tipocolectivo",
        ):
            connection.execute(text(f"DROP TYPE IF EXISTS {tipo} CASCADE"))
    return engine


def _limpiar_motor(engine):
    if not conftest.TEST_DATABASE_URL.startswith("sqlite"):
        Base.metadata.drop_all(bind=engine)
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
    engine.dispose()


def test_migracion_inicial_coincide_exactamente_con_los_modelos():
    engine = _motor_limpio()
    try:
        aplicar_migraciones(engine)
        with engine.connect() as connection:
            contexto = MigrationContext.configure(connection)
            assert compare_metadata(contexto, Base.metadata) == []
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == _revision_cabeza()
            inspector = inspect(connection)
            assert inspector.has_table("centros_locales")
            assert inspector.has_table("reportes_ciudadanos")
    finally:
        _limpiar_motor(engine)


def test_aplicar_migraciones_dos_veces_es_idempotente():
    engine = _motor_limpio()
    try:
        aplicar_migraciones(engine)
        aplicar_migraciones(engine)
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT COUNT(*) FROM alembic_version")
            ).scalar() == 1
            assert compare_metadata(
                MigrationContext.configure(connection), Base.metadata
            ) == []
    finally:
        _limpiar_motor(engine)


def test_base_creada_por_create_all_se_marca_con_stamp():
    engine = _motor_limpio()
    try:
        Base.metadata.create_all(bind=engine)
        with engine.connect() as connection:
            assert not inspect(connection).has_table("alembic_version")

        aplicar_migraciones(engine)

        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == _revision_cabeza()
            assert compare_metadata(
                MigrationContext.configure(connection), Base.metadata
            ) == []
    finally:
        _limpiar_motor(engine)


def test_bloqueo_de_migraciones_usa_advisory_xact_lock_en_postgres():
    class ConexionFalsa:
        dialect = SimpleNamespace(name="postgresql")

        def __init__(self):
            self.consultas = []

        def execute(self, sentencia, parametros=None):
            self.consultas.append((str(sentencia), parametros))

    conexion = ConexionFalsa()
    bloquear_migraciones(conexion)
    assert len(conexion.consultas) == 1
    assert "pg_advisory_xact_lock" in conexion.consultas[0][0]


def test_bloqueo_de_migraciones_no_toca_sqlite():
    class ConexionFalsa:
        dialect = SimpleNamespace(name="sqlite")

        def __init__(self):
            self.consultas = []

        def execute(self, sentencia, parametros=None):
            self.consultas.append((str(sentencia), parametros))

    conexion = ConexionFalsa()
    bloquear_migraciones(conexion)
    assert conexion.consultas == []
