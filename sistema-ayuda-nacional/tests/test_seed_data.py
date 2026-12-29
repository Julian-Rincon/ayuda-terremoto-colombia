import pytest

from app import auth, models, seed_data
from app.auth import hash_secreto
from app.colombia import DEPARTAMENTOS_COLOMBIA


def test_sembrar_datos_iniciales_crea_los_4_centros_reales(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    centros = db_session.query(models.CentroLocal).all()
    ids_territorio = {c.id_territorio for c in centros}
    assert {"risaralda-pereira", "choco", "caldas", "valle"} <= ids_territorio


def test_sembrar_datos_iniciales_cubre_los_33_departamentos(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    ids_territorio = {c.id_territorio for c in db_session.query(models.CentroLocal).all()}
    esperados = {d["id_territorio"] for d in DEPARTAMENTOS_COLOMBIA}
    assert ids_territorio == esperados
    assert len(ids_territorio) == 33


def test_sembrar_datos_iniciales_solo_4_centros_quedan_activos(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    activos = {c.id_territorio for c in db_session.query(models.CentroLocal).filter_by(activo=True).all()}
    assert activos == {"risaralda-pereira", "choco", "caldas", "valle"}


def test_departamentos_dormidos_no_tienen_contacto_ni_estan_activos(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    santander = db_session.query(models.CentroLocal).filter_by(id_territorio="santander").first()
    assert santander is not None
    assert santander.activo is False
    assert santander.contacto is None
    assert santander.contacto_verificado is False


def test_sembrar_datos_iniciales_es_idempotente(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    seed_data.sembrar_datos_iniciales(db_session)
    assert db_session.query(models.CentroLocal).count() == 33


def test_centros_no_verificados_no_tienen_contacto_inventado(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    choco = db_session.query(models.CentroLocal).filter_by(id_territorio="choco").first()
    assert choco.contacto is None
    assert choco.contacto_verificado is False


def test_cada_centro_tiene_credencial(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    assert db_session.query(models.NodoCredencial).count() == 33


def test_cada_centro_tiene_coordenadas_para_el_mapa(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    centros = db_session.query(models.CentroLocal).all()
    for centro in centros:
        assert centro.lat is not None
        assert centro.lon is not None


def test_siembra_colectivos_oficiales_ya_verificados(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    colectivos = db_session.query(models.Colectivo).all()
    nombres = {c.nombre for c in colectivos}
    assert "Cruz Roja Colombiana — Seccional Pereira" in nombres
    assert "Hospital Universitario San Jorge — Banco de Sangre" in nombres
    assert all(c.verificado for c in colectivos)


def test_sembrar_datos_iniciales_no_duplica_colectivos(db_session):
    seed_data.sembrar_datos_iniciales(db_session)
    seed_data.sembrar_datos_iniciales(db_session)
    assert db_session.query(models.Colectivo).count() == 2


def test_siembra_incompleta_se_completa_sin_pisar_cambios(db_session):
    # Simula un corte viejo: un centro ya existe, activado y con contacto
    # editado por un coordinador; falta el resto de la semilla.
    choco = models.CentroLocal(
        id_territorio="choco",
        nombre="Chocó (editado por coordinación)",
        departamento="Chocó",
        contacto="(+57) 300 000 0000",
        contacto_verificado=True,
        activo=True,
        lat=5.69,
        lon=-76.66,
    )
    db_session.add(choco)
    db_session.flush()
    db_session.add(
        models.NodoCredencial(
            centro_id=choco.id, secreto_hash=hash_secreto("secreto-del-coordinador")
        )
    )
    colectivo_editado = models.Colectivo(
        nombre=seed_data.COLECTIVOS_OFICIALES_SEED[0]["nombre"],
        tipo=models.TipoColectivo.general,
        contacto="contacto cambiado",
        verificado=False,
    )
    db_session.add(colectivo_editado)
    db_session.commit()
    db_session.refresh(choco)

    seed_data.sembrar_datos_iniciales(db_session)

    assert db_session.query(models.CentroLocal).count() == 33
    assert db_session.query(models.NodoCredencial).count() == 33
    assert db_session.query(models.Colectivo).count() == 2

    choco_db = db_session.get(models.CentroLocal, choco.id)
    assert choco_db.nombre == "Chocó (editado por coordinación)"
    assert choco_db.contacto == "(+57) 300 000 0000"
    assert choco_db.activo is True
    assert choco_db.contacto_verificado is True

    credencial = db_session.query(models.NodoCredencial).filter_by(centro_id=choco.id).one()
    assert auth.verificar_secreto("secreto-del-coordinador", credencial.secreto_hash)

    colectivo_db = (
        db_session.query(models.Colectivo)
        .filter_by(nombre=seed_data.COLECTIVOS_OFICIALES_SEED[0]["nombre"])
        .one()
    )
    assert colectivo_db.contacto == "contacto cambiado"
    assert colectivo_db.verificado is False


def test_centro_preexistente_sin_credencial_la_recibe_al_sembrar(db_session):
    db_session.add(models.CentroLocal(
        id_territorio="caldas", nombre="Caldas", departamento="Caldas"
    ))
    db_session.commit()

    seed_data.sembrar_datos_iniciales(db_session)

    assert db_session.query(models.CentroLocal).count() == 33
    assert db_session.query(models.NodoCredencial).count() == 33
    assert db_session.query(models.NodoCredencial).join(
        models.CentroLocal, models.NodoCredencial.centro_id == models.CentroLocal.id
    ).filter(models.CentroLocal.id_territorio == "caldas").count() == 1


def test_siembra_es_atomica_si_falla_a_la_mitad(db_session, monkeypatch):
    add_original = db_session.add
    llamadas = {"n": 0}

    def add_que_falla(obj):
        llamadas["n"] += 1
        if llamadas["n"] == 5:
            raise RuntimeError("corte simulado a mitad de la semilla")
        return add_original(obj)

    monkeypatch.setattr(db_session, "add", add_que_falla)

    with pytest.raises(RuntimeError):
        seed_data.sembrar_datos_iniciales(db_session)

    # El rollback deja la base tal como estaba: nada a medias.
    assert db_session.query(models.CentroLocal).count() == 0
    assert db_session.query(models.NodoCredencial).count() == 0
    assert db_session.query(models.Colectivo).count() == 0
