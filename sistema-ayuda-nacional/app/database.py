import os

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./sistema_ayuda_nacional.db")

# Algunos proveedores (Render incluido, heredado de la convención de Heroku)
# todavía entregan el connection string con el esquema viejo "postgres://".
# SQLAlchemy 1.4+ ya no lo acepta — lo normalizamos acá para que
# DATABASE_URL funcione tal cual venga, sin que quien despliega tenga que
# editarlo a mano.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

# Parámetros del pool para Postgres en un plan gratuito (Render + Neon):
# - pool_pre_ping: Neon suspende el cómputo y las conexiones viejas mueren;
#   se comprueba la conexión antes de entregarla en vez de fallar el request.
# - pool_recycle: menos que el tiempo de suspensión de Neon, para rotar antes.
# - pool pequeño y timeout corto: 512 MB de RAM y pocas conexiones simultáneas
#   en el endpoint «-pooler» (PgBouncer en modo transacción).
# - keepalives TCP: detectar conexiones muertas sin esperar al timeout del SO.
# No se usa `options` ni ningún estado de sesión: PgBouncer en modo transacción
# no lo soporta.
CONNECT_ARGS_POSTGRES = {
    "connect_timeout": 10,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 5,
}
POOL_POSTGRES = {
    "pool_pre_ping": True,
    "pool_recycle": 280,
    "pool_size": 5,
    "max_overflow": 5,
    "pool_timeout": 10,
}


def es_postgres(url: str) -> bool:
    return url.startswith(("postgresql://", "postgresql+psycopg2://"))


def construir_engine(database_url: str):
    """Crea el engine con la configuración adecuada al motor indicado."""
    if database_url.startswith("sqlite"):
        # SQLite necesita este flag porque por defecto solo permite usar la
        # conexión desde el hilo que la creó; con Postgres (server real, sin
        # ese límite) no aplica.
        return create_engine(database_url, connect_args={"check_same_thread": False})
    if es_postgres(database_url):
        return create_engine(
            database_url,
            connect_args=dict(CONNECT_ARGS_POSTGRES),
            **POOL_POSTGRES,
        )
    return create_engine(database_url)


engine = construir_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

# La base empieza "no lista": hasta que la tarea de arranque aplique las
# migraciones y la semilla, los endpoints que dependen de la base responden
# 503 en vez de consultar tablas que todavía no existen.
_base_lista = False


class BaseNoDisponible(RuntimeError):
    """La base aún no está migrada/sembrada o todavía no está lista."""


def marcar_base_lista(lista: bool) -> None:
    global _base_lista
    _base_lista = lista


def esta_base_lista() -> bool:
    return _base_lista


def get_db():
    if not esta_base_lista():
        raise BaseNoDisponible()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
