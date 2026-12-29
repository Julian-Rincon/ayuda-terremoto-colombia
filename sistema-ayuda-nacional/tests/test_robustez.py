import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import (
    IntegrityError,
    InterfaceError,
    OperationalError,
    TimeoutError as PoolTimeoutError,
)

from app import arranque, database
from app import main as main_module
from app.database import get_db
from app.integrations import usgs as usgs_module
from app.websocket_manager import ConnectionManager

RAIZ_BACKEND = Path(__file__).resolve().parent.parent
RAIZ_REPO = RAIZ_BACKEND.parent


@pytest.fixture(autouse=True)
def _estado_limpio():
    database.marcar_base_lista(False)
    yield
    database.marcar_base_lista(False)
    main_module.app.dependency_overrides.clear()


def _tareas_sanas(monkeypatch):
    async def _preparar_lista():
        database.marcar_base_lista(True)

    async def _usgs_noop():
        return

    monkeypatch.setattr(main_module, "preparar_base_con_reintentos", _preparar_lista)
    monkeypatch.setattr(usgs_module, "escuchar_usgs_loop", _usgs_noop)


def test_engine_postgres_configura_pool_recycle_y_keepalives():
    engine = database.construir_engine(
        "postgresql://usuario:clave@ep-x-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require"
    )
    try:
        assert engine.pool._pre_ping is True
        assert engine.pool._recycle == 280
        assert engine.pool.size() == 5
        assert engine.pool._max_overflow == 5
        assert engine.pool._timeout == 10
    finally:
        engine.dispose()

    assert database.CONNECT_ARGS_POSTGRES == {
        "connect_timeout": 10,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }
    # PgBouncer en modo transacción no soporta `options` ni estado de sesión.
    assert "options" not in database.CONNECT_ARGS_POSTGRES


def test_engine_sqlite_sigue_sirviendo_para_desarrollo():
    engine = database.construir_engine("sqlite://")
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT 1").scalar() == 1
    finally:
        engine.dispose()


def test_importar_main_no_toca_la_base():
    entorno = os.environ.copy()
    entorno["ENVIRONMENT"] = "development"
    entorno["DATABASE_URL"] = (
        "postgresql://replica:replica@127.0.0.1:1/no_existe?connect_timeout=1"
    )
    entorno["PYTHONPATH"] = str(RAIZ_BACKEND)

    resultado = subprocess.run(
        [sys.executable, "-c", "import app.main; print('importado')"],
        cwd=RAIZ_BACKEND,
        env=entorno,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert resultado.returncode == 0, resultado.stderr
    assert "importado" in resultado.stdout


def test_secretos_inseguros_en_produccion_siguen_impidiendo_arrancar():
    entorno = os.environ.copy()
    entorno["ENVIRONMENT"] = "production"
    entorno["JWT_SECRET"] = "corto"
    entorno["NODOS_SECRETO_INICIAL"] = "suficientemente-largo-para-la-prueba"
    entorno["DATABASE_URL"] = "postgresql://replica:replica@127.0.0.1:1/no_existe"
    entorno["PYTHONPATH"] = str(RAIZ_BACKEND)

    resultado = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=RAIZ_BACKEND,
        env=entorno,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert resultado.returncode != 0
    assert "JWT_SECRET" in resultado.stderr


@pytest.mark.asyncio
async def test_preparar_base_reintenta_con_espera_creciente_hasta_60(monkeypatch):
    intentos = {"n": 0}
    esperas = []

    async def _sleep_falso(segundos):
        esperas.append(segundos)

    monkeypatch.setattr(arranque.asyncio, "sleep", _sleep_falso)

    def _preparar():
        intentos["n"] += 1
        if intentos["n"] <= 8:
            raise ConnectionError("base caída")

    await arranque.preparar_base_con_reintentos(
        preparar=_preparar, espera_inicial=1, espera_maxima=60
    )

    assert intentos["n"] == 9
    assert esperas == [1, 2, 4, 8, 16, 32, 60, 60]
    assert database.esta_base_lista() is True


@pytest.mark.asyncio
async def test_preparar_base_no_bloquea_el_event_loop():
    liberar = threading.Event()

    def _preparar():
        liberar.wait(timeout=2)

    tarea = asyncio.create_task(
        arranque.preparar_base_con_reintentos(
            preparar=_preparar, espera_inicial=0.01, espera_maxima=0.01
        )
    )
    await asyncio.sleep(0.02)
    assert not tarea.done()  # el event loop siguió atendiendo mientras el hilo esperaba
    liberar.set()
    await tarea
    assert database.esta_base_lista() is True


def test_arranca_sin_base_vivo_200_y_resto_503_con_cors(monkeypatch):
    async def _preparar_colgada():
        await asyncio.sleep(3600)

    async def _usgs_noop():
        return

    monkeypatch.setattr(main_module, "preparar_base_con_reintentos", _preparar_colgada)
    monkeypatch.setattr(usgs_module, "escuchar_usgs_loop", _usgs_noop)
    database.marcar_base_lista(False)

    with TestClient(main_module.app) as cliente:
        vivo = cliente.get("/vivo")
        assert vivo.status_code == 200
        assert vivo.json() == {"estado": "vivo"}

        for ruta in ("/salud", "/api/v1/centros"):
            resp = cliente.get(ruta, headers={"Origin": "https://pwa.example"})
            assert resp.status_code == 503
            assert resp.headers.get("retry-after") == str(main_module.RETRY_AFTER_SEGUNDOS)
            assert resp.headers.get("access-control-allow-origin") in (
                "*",
                "https://pwa.example",
            )
            assert "detail" in resp.json()
            assert "postgresql://" not in resp.text.lower()
            assert "sqlite://" not in resp.text.lower()

        # El proceso sigue vivo y atendiendo aunque la base siga sin estar lista.
        assert cliente.get("/vivo").status_code == 200


def test_vivo_no_toca_la_base(monkeypatch):
    _tareas_sanas(monkeypatch)
    database.marcar_base_lista(False)

    def _sesion_no_debe_llamarse():
        raise AssertionError("/vivo no debe crear sesión de base")

    monkeypatch.setattr(database, "SessionLocal", _sesion_no_debe_llamarse)

    with TestClient(main_module.app) as cliente:
        resp = cliente.get("/vivo")
        assert resp.status_code == 200


class _SesionQueFalla:
    def __init__(self, error):
        self.error = error

    def query(self, *_args, **_kwargs):
        raise self.error

    def close(self):
        pass


@pytest.mark.parametrize(
    "error",
    [
        OperationalError(
            "SELECT 1", {}, Exception("host-interno-secreto password-interno")
        ),
        InterfaceError(
            "SELECT 1", {}, Exception("host-interno-secreto password-interno")
        ),
        PoolTimeoutError("timeout host-interno-secreto"),
    ],
)
def test_errores_de_base_responden_503_sin_filtrar_detalle(monkeypatch, error):
    _tareas_sanas(monkeypatch)
    main_module.app.dependency_overrides[get_db] = lambda: _SesionQueFalla(error)

    with TestClient(main_module.app, raise_server_exceptions=False) as cliente:
        resp = cliente.get("/api/v1/centros", headers={"Origin": "https://pwa.example"})

    assert resp.status_code == 503
    assert resp.headers.get("retry-after") == str(main_module.RETRY_AFTER_SEGUNDOS)
    assert resp.headers.get("access-control-allow-origin") in ("*", "https://pwa.example")
    assert resp.json()["detail"] == main_module.MENSAJE_BASE_NO_DISPONIBLE
    assert "host-interno-secreto" not in resp.text
    assert "password-interno" not in resp.text


@pytest.mark.parametrize(
    "error",
    [
        IntegrityError("INSERT", {}, Exception("restricción única")),
        ValueError("error de programación"),
    ],
)
def test_errores_ajenos_a_la_conexion_no_se_convierten_en_503(monkeypatch, error):
    _tareas_sanas(monkeypatch)
    main_module.app.dependency_overrides[get_db] = lambda: _SesionQueFalla(error)

    with TestClient(main_module.app, raise_server_exceptions=False) as cliente:
        resp = cliente.get("/api/v1/centros")

    assert resp.status_code == 500
    assert resp.status_code != 503


def test_al_apagar_cancela_espera_tareas_y_cierra_el_pool(monkeypatch):
    canceladas = []

    async def _tarea_larga(nombre):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            canceladas.append(nombre)
            raise

    async def _preparar():
        await _tarea_larga("base")

    async def _usgs():
        await _tarea_larga("usgs")

    class _MotorFalso:
        def __init__(self):
            self.veces_dispose = 0

        def dispose(self):
            self.veces_dispose += 1

    motor = _MotorFalso()
    monkeypatch.setattr(main_module, "preparar_base_con_reintentos", _preparar)
    monkeypatch.setattr(usgs_module, "escuchar_usgs_loop", _usgs)
    monkeypatch.setattr(main_module, "engine", motor)

    with TestClient(main_module.app) as cliente:
        assert cliente.get("/vivo").status_code == 200

    assert set(canceladas) == {"base", "usgs"}
    assert motor.veces_dispose == 1


@pytest.mark.asyncio
async def test_broadcast_retira_cliente_muerto_sin_romper_el_resto():
    class _ClienteMuerto:
        def __init__(self):
            self.cerrado = False

        async def send_text(self, _mensaje):
            raise RuntimeError("cliente caído")

        async def close(self):
            self.cerrado = True

    class _ClienteVivo:
        def __init__(self):
            self.mensajes = []

        async def send_text(self, mensaje):
            self.mensajes.append(mensaje)

        async def close(self):
            pass

    manager = ConnectionManager()
    muerto = _ClienteMuerto()
    vivo = _ClienteVivo()
    manager.active_connections = [muerto, vivo]

    await manager.broadcast("evento", {"id": 1})

    assert muerto not in manager.active_connections
    assert muerto.cerrado is True
    assert vivo in manager.active_connections
    assert len(vivo.mensajes) == 1
    assert '"tipo": "evento"' in vivo.mensajes[0]


def test_render_usa_vivo_para_no_despertar_neon():
    contenido = (RAIZ_REPO / "render.yaml").read_text(encoding="utf-8")
    assert "healthCheckPath: /vivo" in contenido
    assert "Neon" in contenido


def test_version_y_changelog_1_0_0():
    assert main_module.app.version == "1.0.0"
    changelog = (RAIZ_REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [1.0.0] - 2026-12-29" in changelog
