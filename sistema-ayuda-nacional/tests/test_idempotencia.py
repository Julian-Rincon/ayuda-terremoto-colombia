"""Reintentar una acción con la misma clave no debe repetir su efecto."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.test_main import client  # noqa: F401 — fixture compartida

CLAVE = "3f0c1a52-6f0e-4a55-9a43-0f6d7c1f0001"
OTRA = "3f0c1a52-6f0e-4a55-9a43-0f6d7c1f0002"


def _cab(clave, token=None):
    cabeceras = {"Idempotency-Key": clave}
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    return cabeceras


def _centro_con_solicitudes(client, cuantas):  # noqa: F811
    centro = next(c for c in client.get("/api/v1/centros").json() if c["id_territorio"] == "risaralda-pereira")
    for i in range(cuantas):
        r = client.post("/api/v1/reportes", json={"contenido": f"Sin agua potable urgente {i}"}).json()
        client.post(f"/api/v1/reportes/{r['id']}/verificar", json={"centro_id": centro["id"]})
    token = client.post("/api/v1/auth/token", json={
        "id_territorio": "risaralda-pereira", "secreto": "cambia-esto-en-produccion",
    }).json()["access_token"]
    return f"/api/v1/centros/{centro['id']}/entregas", token


@pytest.mark.parametrize("ruta,cuerpo", [
    ("/api/v1/reportes", {"contenido": "Sin agua potable"}),
    ("/api/v1/colectivos", {"nombre": "Voluntarios Cuba"}),
])
def test_reintento_no_duplica(client, ruta, cuerpo):  # noqa: F811
    antes = len(client.get(ruta).json())
    primero = client.post(ruta, json=cuerpo, headers=_cab(CLAVE))
    reintento = client.post(ruta, json=cuerpo, headers=_cab(CLAVE))
    assert primero.status_code == reintento.status_code == 200
    assert primero.json()["id"] == reintento.json()["id"]
    assert client.post(ruta, json=cuerpo, headers=_cab(OTRA)).json()["id"] != primero.json()["id"]
    # Sin clave se comporta como siempre: dos envíos, dos registros.
    client.post(ruta, json=cuerpo)
    client.post(ruta, json=cuerpo)
    assert len(client.get(ruta).json()) == antes + 4


def test_reintentar_una_entrega_no_cierra_otra_solicitud(client):  # noqa: F811
    ruta, token = _centro_con_solicitudes(client, 2)
    cuerpo = {"categoria": "agua"}
    primera = client.post(ruta, json=cuerpo, headers=_cab(CLAVE, token))
    reintento = client.post(ruta, json=cuerpo, headers=_cab(CLAVE, token))
    assert primera.status_code == reintento.status_code == 200
    assert primera.json()["id"] == reintento.json()["id"]
    segunda = client.post(ruta, json=cuerpo, headers=_cab(OTRA, token))
    assert segunda.status_code == 200
    assert segunda.json()["id"] != primera.json()["id"]


def test_entrega_con_categoria_invalida_responde_422(client):  # noqa: F811
    ruta, token = _centro_con_solicitudes(client, 0)
    for cuerpo in ({}, {"categoria": "no-existe"}):
        assert client.post(ruta, json=cuerpo, headers=_cab(CLAVE, token)).status_code == 422


@pytest.mark.skipif(
    not os.getenv("DATABASE_URL", "").startswith("postgres"),
    reason="la concurrencia real solo se puede probar en Postgres",
)
def test_misma_clave_a_la_vez_en_postgres(client):  # noqa: F811
    ruta, token = _centro_con_solicitudes(client, 5)

    def entregar(clave):
        return client.post(ruta, json={"categoria": "agua"}, headers=_cab(clave, token))

    with ThreadPoolExecutor(8) as hilos:
        iguales = list(hilos.map(entregar, [CLAVE] * 8))
        distintas = list(hilos.map(entregar, [f"clave-distinta-{i}" for i in range(4)]))
    assert {r.status_code for r in iguales + distintas} == {200}
    assert len({r.json()["id"] for r in iguales}) == 1
    assert len({r.json()["id"] for r in iguales + distintas}) == 5
