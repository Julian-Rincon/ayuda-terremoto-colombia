import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app import models
from app.integrations import geocoding, usgs

FEATURE_SANTANDER_M49 = {
    "type": "Feature",
    "id": "us_test_santander",
    "properties": {"mag": 4.9, "place": "4 km E of Jordán, Colombia", "time": 1786452867000},
    "geometry": {"type": "Point", "coordinates": [-73.0596, 6.737, 159.9]},
}

FEATURE_COLOMBIA_M74 = {
    "type": "Feature",
    "id": "us_test_74",
    "properties": {"mag": 7.4, "place": "San José del Palmar, Chocó", "time": 1786452867000},
    "geometry": {"type": "Point", "coordinates": [-76.29, 4.99, 103.0]},
}

FEATURE_FUERA_DE_COLOMBIA = {
    "type": "Feature",
    "id": "us_test_otro_pais",
    "properties": {"mag": 7.8, "place": "Chile", "time": 1786452867000},
    "geometry": {"type": "Point", "coordinates": [-70.6, -33.4, 50.0]},
}

FEATURE_COLOMBIA_LEVE = {
    "type": "Feature",
    "id": "us_test_leve",
    "properties": {"mag": 3.1, "place": "Bogotá", "time": 1786452867000},
    "geometry": {"type": "Point", "coordinates": [-74.08, 4.71, 10.0]},
}


@pytest.fixture(autouse=True)
def _base_lista(monkeypatch):
    monkeypatch.setattr(usgs, "esta_base_lista", lambda: True)


@pytest.mark.asyncio
async def test_escuchar_usgs_activa_modo_emergencia_para_sismo_colombiano_fuerte(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_COLOMBIA_M74]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    eventos = await usgs.escuchar_usgs_una_vez(db_session)

    assert len(eventos) == 1
    assert eventos[0].activo_modo_emergencia is True
    assert db_session.query(models.EventoSismico).filter_by(id_externo="us_test_74").count() == 1


@pytest.mark.asyncio
async def test_escuchar_usgs_ignora_sismos_fuera_de_colombia(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_FUERA_DE_COLOMBIA]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    eventos = await usgs.escuchar_usgs_una_vez(db_session)
    assert eventos == []


@pytest.mark.asyncio
async def test_escuchar_usgs_no_activa_emergencia_bajo_el_umbral(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_COLOMBIA_LEVE]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    eventos = await usgs.escuchar_usgs_una_vez(db_session)
    assert len(eventos) == 1
    assert eventos[0].activo_modo_emergencia is False


@pytest.mark.asyncio
async def test_escuchar_usgs_no_duplica_eventos_ya_guardados(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_COLOMBIA_M74]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    await usgs.escuchar_usgs_una_vez(db_session)
    eventos_segunda_pasada = await usgs.escuchar_usgs_una_vez(db_session)

    assert eventos_segunda_pasada == []
    assert db_session.query(models.EventoSismico).count() == 1


@pytest.mark.asyncio
async def test_escuchar_usgs_nunca_lanza_si_la_red_falla(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        raise httpx.ConnectError("sin red")

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    eventos = await usgs.escuchar_usgs_una_vez(db_session)
    assert eventos == []


@pytest.mark.asyncio
async def test_sismo_fuerte_activa_centro_dormido_existente(db_session, monkeypatch):
    dormido = models.CentroLocal(
        id_territorio="santander", nombre="Santander", departamento="Santander",
        contacto=None, contacto_verificado=False, activo=False, lat=7.12, lon=-73.12,
    )
    db_session.add(dormido)
    db_session.commit()
    db_session.refresh(dormido)

    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_SANTANDER_M49]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    async def _geocode(lat, lon):
        return {"departamento": "Santander", "id_territorio": "santander"}

    monkeypatch.setattr(geocoding, "departamento_desde_coordenadas", _geocode)

    await usgs.escuchar_usgs_una_vez(db_session)

    db_session.refresh(dormido)
    assert dormido.activo is True
    assert dormido.contacto is None  # activar nunca inventa contacto
    assert db_session.query(models.CentroLocal).filter_by(id_territorio="santander").count() == 1
    assert db_session.query(models.NodoCredencial).filter_by(centro_id=dormido.id).count() == 1


@pytest.mark.asyncio
async def test_sismo_fuerte_en_zona_sin_cobertura_crea_centro_automatico(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_SANTANDER_M49]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    async def _geocode(lat, lon):
        return {"departamento": "Santander", "id_territorio": "santander"}

    monkeypatch.setattr(geocoding, "departamento_desde_coordenadas", _geocode)

    await usgs.escuchar_usgs_una_vez(db_session)

    centro = db_session.query(models.CentroLocal).filter_by(id_territorio="santander").first()
    assert centro is not None
    assert centro.contacto is None
    assert centro.contacto_verificado is False
    assert db_session.query(models.NodoCredencial).filter_by(centro_id=centro.id).count() == 1


@pytest.mark.asyncio
async def test_sismo_fuerte_no_duplica_centro_si_la_zona_ya_tiene_uno(db_session, monkeypatch):
    db_session.add(models.CentroLocal(id_territorio="santander", nombre="Santander", departamento="Santander"))
    db_session.commit()

    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_SANTANDER_M49]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    async def _geocode(lat, lon):
        return {"departamento": "Santander", "id_territorio": "santander"}

    monkeypatch.setattr(geocoding, "departamento_desde_coordenadas", _geocode)

    await usgs.escuchar_usgs_una_vez(db_session)

    assert db_session.query(models.CentroLocal).filter_by(id_territorio="santander").count() == 1


@pytest.mark.asyncio
async def test_sismo_debil_no_crea_centro_automatico(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_COLOMBIA_LEVE]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)
    llamado = {"veces": 0}

    async def _geocode_no_deberia_llamarse(lat, lon):
        llamado["veces"] += 1
        return {"departamento": "Cundinamarca", "id_territorio": "cundinamarca"}

    monkeypatch.setattr(geocoding, "departamento_desde_coordenadas", _geocode_no_deberia_llamarse)

    await usgs.escuchar_usgs_una_vez(db_session)

    assert llamado["veces"] == 0
    assert db_session.query(models.CentroLocal).count() == 0


@pytest.mark.asyncio
async def test_sismo_fuerte_si_falla_geocodificacion_no_crea_centro_ni_lanza(db_session, monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(200, json={"features": [FEATURE_SANTANDER_M49]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    async def _geocode_falla(lat, lon):
        return None

    monkeypatch.setattr(geocoding, "departamento_desde_coordenadas", _geocode_falla)

    eventos = await usgs.escuchar_usgs_una_vez(db_session)

    assert len(eventos) == 1  # el evento sí se guarda, solo no se abre centro
    assert db_session.query(models.CentroLocal).count() == 0


@pytest.mark.asyncio
async def test_ciclo_no_abre_sesion_si_no_hay_eventos_de_colombia_nuevos(monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(
            200,
            json={"features": [FEATURE_FUERA_DE_COLOMBIA]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    def _no_debe_abrir_sesion():
        raise AssertionError("no debía abrir sesión de base sin eventos nuevos")

    monkeypatch.setattr(usgs, "SessionLocal", _no_debe_abrir_sesion)

    assert await usgs._ciclo_usgs() == []


@pytest.mark.asyncio
async def test_ciclo_recuerda_en_memoria_ids_ya_procesados(monkeypatch, db_session):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(
            200,
            json={"features": [FEATURE_COLOMBIA_LEVE]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    eventos = await usgs.escuchar_usgs_una_vez(db_session)
    assert len(eventos) == 1
    assert usgs._ya_procesado("us_test_leve")

    def _no_debe_abrir_sesion():
        raise AssertionError("el id ya procesado no debe volver a abrir la base")

    monkeypatch.setattr(usgs, "SessionLocal", _no_debe_abrir_sesion)
    assert await usgs._ciclo_usgs() == []


@pytest.mark.asyncio
async def test_id_solo_se_recuerda_despues_de_guardar_bien(monkeypatch, db_session):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(
            200,
            json={"features": [FEATURE_COLOMBIA_LEVE]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    commit_original = db_session.commit
    fallo = {"primera": True}

    def _commit_que_falla():
        if fallo["primera"]:
            fallo["primera"] = False
            raise OperationalError("INSERT", {}, Exception("base caída"))
        return commit_original()

    monkeypatch.setattr(db_session, "commit", _commit_que_falla)

    assert await usgs.escuchar_usgs_una_vez(db_session) == []
    assert not usgs._ya_procesado("us_test_leve")
    assert db_session.query(models.EventoSismico).count() == 0

    eventos = await usgs.escuchar_usgs_una_vez(db_session)
    assert len(eventos) == 1
    assert usgs._ya_procesado("us_test_leve")


@pytest.mark.asyncio
async def test_ciclo_no_muere_si_falla_crear_la_sesion(monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(
            200,
            json={"features": [FEATURE_COLOMBIA_LEVE]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    def _sesion_rota():
        raise RuntimeError("pool agotado")

    monkeypatch.setattr(usgs, "SessionLocal", _sesion_rota)

    assert await usgs._ciclo_usgs() == []


@pytest.mark.asyncio
async def test_ciclo_hace_rollback_si_falla_procesar(monkeypatch):
    async def _mock_get(self, url, **kwargs):
        return httpx.Response(
            200,
            json={"features": [FEATURE_COLOMBIA_LEVE]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _mock_get)

    class _SesionFalsa:
        def __init__(self):
            self.rollback_llamado = False
            self.cerrada = False

        def rollback(self):
            self.rollback_llamado = True

        def close(self):
            self.cerrada = True

    sesion = _SesionFalsa()
    monkeypatch.setattr(usgs, "SessionLocal", lambda: sesion)

    async def _procesar_rompe(_db, _features):
        raise RuntimeError("fallo de base")

    monkeypatch.setattr(usgs, "_procesar_eventos", _procesar_rompe)

    assert await usgs._ciclo_usgs() == []
    assert sesion.rollback_llamado is True
    assert sesion.cerrada is True


@pytest.mark.asyncio
async def test_loop_no_muere_por_excepciones_repetidas(monkeypatch):
    intentos = {"n": 0}

    async def _ciclo_que_falla():
        intentos["n"] += 1
        if intentos["n"] >= 3:
            raise asyncio.CancelledError()
        raise RuntimeError("fallo inesperado")

    async def _sleep_noop(_segundos):
        return

    monkeypatch.setattr(usgs, "_ciclo_usgs", _ciclo_que_falla)
    monkeypatch.setattr(usgs.asyncio, "sleep", _sleep_noop)

    with pytest.raises(asyncio.CancelledError):
        await usgs.escuchar_usgs_loop()

    assert intentos["n"] == 3


def test_insercion_simultanea_del_mismo_id_externo_no_rompe(db_session):
    momento = datetime.now(timezone.utc)
    base = dict(
        id_externo="us_duplicado",
        magnitud=4.0,
        profundidad=10.0,
        lat=4.0,
        lon=-74.0,
        lugar="Bogotá",
        fuente="usgs",
        timestamp=momento,
    )
    primero = models.EventoSismico(**base)
    db_session.add(primero)
    db_session.commit()

    duplicado = models.EventoSismico(**base)
    resultado = usgs._guardar_evento(db_session, duplicado)

    assert resultado is None
    assert db_session.query(models.EventoSismico).filter_by(id_externo="us_duplicado").count() == 1
    # La sesión quedó utilizable después del rollback del IntegrityError.
    assert db_session.query(models.EventoSismico).count() == 1


def test_memoria_de_ids_procesados_tiene_tope():
    for i in range(usgs.MAX_PROCESADOS + 5):
        usgs._recordar_procesado(f"id-{i}")

    assert len(usgs._procesados) == usgs.MAX_PROCESADOS
    assert not usgs._ya_procesado("id-0")
    assert usgs._ya_procesado(f"id-{usgs.MAX_PROCESADOS + 4}")


@pytest.mark.asyncio
async def test_feed_usgs_usa_timeout_explicito(monkeypatch):
    capturado = {}

    class _Respuesta:
        def raise_for_status(self):
            return None

        def json(self):
            return {"features": []}

    class _Cliente:
        def __init__(self, timeout=None):
            capturado["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, _url):
            return _Respuesta()

    monkeypatch.setattr(usgs.httpx, "AsyncClient", _Cliente)

    assert await usgs._descargar_features() == []
    assert capturado["timeout"] is not None
    assert capturado["timeout"].connect == 5.0
    assert capturado["timeout"].read == 10.0


@pytest.mark.asyncio
async def test_ciclo_espera_a_que_la_base_este_sembrada(monkeypatch):
    async def _descargar():
        return [{}]

    monkeypatch.setattr(usgs, "_descargar_features", _descargar)
    monkeypatch.setattr(usgs, "_extraer_datos", lambda _f: {"id_externo": "us-nuevo"})
    monkeypatch.setattr(usgs, "esta_base_lista", lambda: False)
    monkeypatch.setattr(usgs, "SessionLocal", lambda: pytest.fail("no debe abrir sesión"))
    assert await usgs._ciclo_usgs() == []
    assert not usgs._ya_procesado("us-nuevo")
