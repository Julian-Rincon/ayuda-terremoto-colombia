import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import List, Optional

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError, TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session

from . import auth, dedup, models, pipeline, schemas
from .ai_helper import clasificar_reporte, generar_resumen_necesidades, generar_resumen_sismico
from .arranque import preparar_base_con_reintentos
from .config_checks import advertir_configuracion_parcial_whatsapp, verificar_secretos_de_produccion
from .database import BaseNoDisponible, engine, get_db
from .hxl_export import generar_sitrep_hxl
from .integrations import usgs, whatsapp
from .integrations.ushahidi import sincronizar_ushahidi
from .rate_limit import limiter
from .tiempo import ahora_utc
from .websocket_manager import manager

logger = logging.getLogger("principal")

# Los secretos de producción se revisan al importar: si están mal, el proceso
# no debe arrancar. La base, en cambio, NO se toca al importar: se prepara en
# segundo plano dentro del lifespan (Neon puede estar despierta o no).
verificar_secretos_de_produccion()
advertir_configuracion_parcial_whatsapp()

ALERTA_SEGURIDAD = (
    "Este sistema NO maneja donaciones ni pagos. Para donar dinero, use "
    "únicamente los canales oficiales ya establecidos (Cruz Roja, ABACO, "
    "Bancos de Alimentos, o la llave Bre-B publicada directamente por esas "
    "entidades). Ninguna entidad legítima cobra por registrar a alguien como "
    "voluntario, damnificado o para un subsidio."
)

_tarea_base: Optional[asyncio.Task] = None
_tarea_usgs: Optional[asyncio.Task] = None
_INICIADO_EN = time.time()

RETRY_AFTER_SEGUNDOS = 5
MENSAJE_BASE_NO_DISPONIBLE = (
    "La base de datos no está disponible en este momento. "
    "Intenta de nuevo en unos segundos."
)


@asynccontextmanager
async def ciclo_de_vida(_app: FastAPI):
    """
    Arranque y apagado del servicio. Reemplaza a @app.on_event, deprecado en
    FastAPI: con un solo bloque queda a la vista que las tareas que se lanzan
    al arrancar son exactamente las que se cancelan y esperan al apagar.

    La base se prepara en segundo plano: el arranque no se cae si Neon tarda
    o está apagada, y mientras tanto /vivo sigue respondiendo.
    """
    global _tarea_base, _tarea_usgs
    _tarea_base = asyncio.create_task(preparar_base_con_reintentos())
    _tarea_usgs = asyncio.create_task(usgs.escuchar_usgs_loop())

    try:
        yield
    finally:
        tareas = [t for t in (_tarea_base, _tarea_usgs) if t is not None]
        for tarea in tareas:
            tarea.cancel()
        if tareas:
            await asyncio.gather(*tareas, return_exceptions=True)
        _tarea_base = None
        _tarea_usgs = None
        engine.dispose()


app = FastAPI(
    lifespan=ciclo_de_vida,
    title="Réplica — Nodo Central",
    description="Coordinación de reportes ciudadanos y centros territoriales. Terremoto Colombia, agosto 2026. No maneja pagos.",
    version="1.0.0",
)


def _respuesta_base_no_disponible(detalle) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"detail": detalle},
        headers={"Retry-After": str(RETRY_AFTER_SEGUNDOS)},
    )


async def _manejar_base_no_disponible(request: Request, error: Exception):
    # No se expone la URL de conexión ni el detalle interno: solo un mensaje
    # claro para la PWA y el tiempo sugerido antes de reintentar.
    if request.url.path == "/salud":
        estado = schemas.EstadoSalud(
            estado="degradado",
            base_de_datos="sin conexión",
            version=app.version,
            segundos_activo=int(time.time() - _INICIADO_EN),
        )
        return _respuesta_base_no_disponible(estado.model_dump())
    logger.error("Base de datos no disponible (%s)", type(error).__name__)
    return _respuesta_base_no_disponible(MENSAJE_BASE_NO_DISPONIBLE)


for _tipo_error_base in (
    BaseNoDisponible,
    OperationalError,
    InterfaceError,
    PoolTimeoutError,
):
    app.add_exception_handler(_tipo_error_base, _manejar_base_no_disponible)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

@app.get("/")
def root():
    return {
        "servicio": "Réplica — Nodo Central",
        "alcance": "Terremoto Colombia, 10 de agosto de 2026 — coordinación nacional",
        "alerta_seguridad": ALERTA_SEGURIDAD,
    }


@app.get("/vivo")
def vivo():
    """
    Liveness puro: responde 200 mientras el proceso esté arriba, sin tocar la
    base. Render lo consulta cada pocos segundos; si usara /salud, despertaría
    Neon constantemente y gastaría el cupo mensual de cómputo gratis.
    """
    return {"estado": "vivo"}


@app.get("/salud", response_model=schemas.EstadoSalud)
def salud(db: Session = Depends(get_db)):
    """
    Chequeo para monitoreo externo (UptimeRobot, Better Stack). Toca la base
    real: si la consulta falla responde 503, que es lo que un monitor necesita
    para avisar en vez de ver un 200 vacío.
    """
    try:
        db.execute(text("SELECT 1"))
        base_ok = True
    except Exception:
        base_ok = False

    estado = schemas.EstadoSalud(
        estado="ok" if base_ok else "degradado",
        base_de_datos="ok" if base_ok else "sin conexión",
        version=app.version,
        segundos_activo=int(time.time() - _INICIADO_EN),
    )
    if not base_ok:
        raise HTTPException(
            503,
            estado.model_dump(),
            headers={"Retry-After": str(RETRY_AFTER_SEGUNDOS)},
        )
    return estado


@app.get("/api/v1/config/integraciones", response_model=schemas.EstadoIntegraciones)
def estado_integraciones():
    """
    Qué corre en modo real y qué en sandbox en ESTE despliegue. No devuelve
    ningún secreto — solo si está configurado o no.

    Existe para que quien despliega confirme que sus variables tomaron efecto
    sin tener que leer logs ni exponer el entorno.
    """
    return schemas.EstadoIntegraciones(
        whatsapp=whatsapp.estado_integracion(),
        ushahidi="real" if os.getenv("USHAHIDI_BASE_URL", "").strip() else "sandbox (fixture)",
        clasificacion_ia="groq" if os.getenv("GROQ_API_KEY", "").strip() else "reglas locales",
        usgs="real",  # API pública sin credenciales: siempre real
        entorno=os.getenv("ENVIRONMENT", "development"),
    )


# ---------------------------------------------------------------------------
# Centros locales
# ---------------------------------------------------------------------------

@app.get("/api/v1/centros", response_model=List[schemas.CentroLocalOut])
def listar_centros(db: Session = Depends(get_db)):
    return db.query(models.CentroLocal).all()


@app.patch("/api/v1/centros/{centro_id}/activar", response_model=schemas.CentroLocalOut)
async def activar_centro_manualmente(centro_id: int, db: Session = Depends(get_db)):
    """
    Red de seguridad para falsos negativos: si un sismo real no alcanza el
    umbral automático, o la geocodificación falla, o hace falta coordinar
    una zona por cualquier otro motivo, cualquiera puede activar a mano el
    centro de esa zona sin esperar a que el sistema lo detecte solo. Nunca
    inventa ni verifica contacto — activar solo abre el espacio.
    """
    centro = db.get(models.CentroLocal, centro_id)
    if not centro:
        raise HTTPException(404, "Centro no encontrado")
    if not centro.activo:
        centro.activo = True
        db.commit()
        db.refresh(centro)
        await manager.broadcast("centro_activado", {
            "id_territorio": centro.id_territorio,
            "nombre": centro.nombre,
            "por_evento": None,
        })
    return centro


@app.get("/api/v1/centros/{centro_id}/necesidades", response_model=schemas.NecesidadesCentro)
def necesidades_centro(centro_id: int, db: Session = Depends(get_db)):
    centro = db.get(models.CentroLocal, centro_id)
    if not centro:
        raise HTTPException(404, "Centro no encontrado")

    pendientes = (
        db.query(models.Solicitud)
        .filter(models.Solicitud.centro_id == centro_id, models.Solicitud.estado == models.EstadoSolicitud.pendiente)
        .all()
    )
    conteo: dict[str, int] = {}
    for s in pendientes:
        conteo[s.categoria.value] = conteo.get(s.categoria.value, 0) + 1

    envios_activos = (
        db.query(models.Envio)
        .filter(
            models.Envio.centro_id == centro_id,
            models.Envio.verificado.is_(True),
            models.Envio.estado.in_([models.EstadoEnvio.comprometido, models.EstadoEnvio.en_transito]),
        )
        .all()
    )
    conteo_envios: dict[str, int] = {}
    for e in envios_activos:
        conteo_envios[e.categoria.value] = conteo_envios.get(e.categoria.value, 0) + e.cantidad

    return schemas.NecesidadesCentro(
        centro_id=centro_id,
        pendientes_por_categoria=conteo,
        total_pendientes=len(pendientes),
        envios_verificados_por_categoria=conteo_envios,
    )


@app.get("/api/v1/centros/{centro_id}/necesidades/resumen-ia", response_model=schemas.ResumenNecesidadesIA)
def resumen_necesidades_ia(centro_id: int, db: Session = Depends(get_db)):
    """
    Resumen en lenguaje simple para que un coordinador priorice su día (Groq,
    con fallback por plantilla). Solo reformula los conteos ya calculados —
    nunca inventa solicitudes, personas ni ubicaciones nuevas.
    """
    centro = db.get(models.CentroLocal, centro_id)
    if not centro:
        raise HTTPException(404, "Centro no encontrado")

    pendientes = (
        db.query(models.Solicitud)
        .filter(models.Solicitud.centro_id == centro_id, models.Solicitud.estado == models.EstadoSolicitud.pendiente)
        .all()
    )
    conteo: dict[str, int] = {}
    for s in pendientes:
        conteo[s.categoria.value] = conteo.get(s.categoria.value, 0) + 1

    resultado = generar_resumen_necesidades(centro.nombre, conteo)
    return schemas.ResumenNecesidadesIA(
        centro_id=centro_id,
        resumen=resultado["resumen"],
        generado_por_ia=resultado["generado_por_ia"],
    )


# Cabecera opcional: los clientes viejos o externos siguen funcionando sin ella.
ClaveIdempotencia = Header(default=None, alias="Idempotency-Key", min_length=8, max_length=64)


def _ya_registrado(db: Session, columna, clave: Optional[str]):
    """Devuelve lo que ya creó esta misma clave, o None si es una acción nueva."""
    if clave is None:
        return None
    return db.query(columna.class_).filter(columna == clave).first()


def _guardar_una_vez(db: Session, objeto, columna, clave: Optional[str]):
    """
    Confirma los cambios. Si otra petición con la misma clave ganó la carrera,
    devuelve su registro. El segundo valor indica si se guardó algo nuevo.
    """
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        previo = _ya_registrado(db, columna, clave)
        if previo is None:
            raise
        return previo, False
    db.refresh(objeto)
    return objeto, True


@app.post("/api/v1/centros/{centro_id}/entregas", response_model=schemas.SolicitudOut)
def registrar_entrega(
    centro_id: int,
    payload: schemas.EntregaCreate,
    db: Session = Depends(get_db),
    identidad: dict = Depends(auth.requerir_centro_autenticado),
    clave: Optional[str] = ClaveIdempotencia,
):
    if identidad["centro_id"] != centro_id:
        raise HTTPException(403, "El token no corresponde a este centro")

    previa = _ya_registrado(db, models.Solicitud.clave_entrega, clave)
    if previa:
        if previa.centro_id != centro_id:
            raise HTTPException(409, "Esa clave ya se usó en otro centro")
        return previa

    solicitud = (
        db.query(models.Solicitud)
        .filter(
            models.Solicitud.centro_id == centro_id,
            models.Solicitud.categoria == payload.categoria,
            models.Solicitud.estado == models.EstadoSolicitud.pendiente,
        )
        .order_by(models.Solicitud.creado_en, models.Solicitud.id)
        # Dos entregas a la vez no deben cerrar la misma solicitud.
        .with_for_update(skip_locked=True)
        .first()
    )
    if not solicitud:
        raise HTTPException(404, "No hay una solicitud pendiente de esa categoría para este centro")

    solicitud.estado = models.EstadoSolicitud.completada
    solicitud.clave_entrega = clave
    solicitud, _ = _guardar_una_vez(db, solicitud, models.Solicitud.clave_entrega, clave)
    if solicitud.centro_id != centro_id:
        raise HTTPException(409, "Esa clave ya se usó en otro centro")
    return solicitud


# ---------------------------------------------------------------------------
# Autenticación de nodos
# ---------------------------------------------------------------------------

@app.post("/api/v1/auth/token", response_model=schemas.TokenOut)
def login(payload: schemas.LoginRequest, db: Session = Depends(get_db)):
    centro = db.query(models.CentroLocal).filter_by(id_territorio=payload.id_territorio).first()
    if not centro:
        raise HTTPException(401, "Credenciales inválidas")

    credencial = db.query(models.NodoCredencial).filter_by(centro_id=centro.id).first()
    if not credencial or not auth.verificar_secreto(payload.secreto, credencial.secreto_hash):
        raise HTTPException(401, "Credenciales inválidas")

    return _emitir_tokens(centro)


@app.post("/api/v1/auth/refrescar", response_model=schemas.TokenOut)
def refrescar_token(payload: schemas.RefrescoRequest, db: Session = Depends(get_db)):
    """
    Cambia un token de refresco vigente por un par nuevo (acceso + refresco).
    Rota el refresco en cada uso: el anterior deja de ser el vigente en el
    cliente, así una copia filtrada envejece junto con la sesión real.
    """
    datos = auth.decodificar_token(payload.refresh_token, tipo_esperado=auth.TIPO_REFRESCO)

    centro = db.get(models.CentroLocal, datos["centro_id"])
    if not centro:
        raise HTTPException(401, "El centro de este token ya no existe")

    return _emitir_tokens(centro)


def _emitir_tokens(centro: models.CentroLocal) -> schemas.TokenOut:
    return schemas.TokenOut(
        access_token=auth.generar_token(centro.id, centro.id_territorio),
        refresh_token=auth.generar_token_refresco(centro.id, centro.id_territorio),
        expires_in=auth.JWT_EXPIRA_SEGUNDOS,
    )


# ---------------------------------------------------------------------------
# Reportes ciudadanos
# ---------------------------------------------------------------------------

@app.post("/api/v1/reportes", response_model=schemas.ReporteCiudadanoOut)
@limiter.limit("10/minute")
async def crear_reporte_manual(request: Request, payload: schemas.ReporteCiudadanoCreate, db: Session = Depends(get_db), clave: Optional[str] = ClaveIdempotencia):
    previo = _ya_registrado(db, models.ReporteCiudadano.clave_idempotencia, clave)
    if previo:
        return previo

    clasificacion = clasificar_reporte(payload.contenido)
    reporte = models.ReporteCiudadano(
        canal=payload.canal,
        contenido_original=payload.contenido,
        categoria=clasificacion["categoria"],
        urgencia=clasificacion["urgencia"],
        resumen_ia=clasificacion["resumen"],
        clasificado_por_ia=clasificacion["clasificado_por_ia"],
        lat=payload.lat,
        lon=payload.lon,
        zona=payload.zona,
        clave_idempotencia=clave,
    )
    dedup.marcar_posible_duplicado(db, reporte)
    db.add(reporte)
    reporte, es_nuevo = _guardar_una_vez(db, reporte, models.ReporteCiudadano.clave_idempotencia, clave)
    if not es_nuevo:
        return reporte
    await manager.broadcast("nuevo_reporte", schemas.ReporteCiudadanoOut.model_validate(reporte).model_dump())
    return reporte


@app.get("/api/v1/reportes", response_model=List[schemas.ReporteCiudadanoOut])
def listar_reportes(
    verificado: Optional[bool] = None,
    categoria: Optional[models.CategoriaNecesidad] = None,
    canal: Optional[models.CanalReporte] = None,
    db: Session = Depends(get_db),
):
    query = db.query(models.ReporteCiudadano)
    if verificado is not None:
        query = query.filter(models.ReporteCiudadano.verificado == verificado)
    if categoria:
        query = query.filter(models.ReporteCiudadano.categoria == categoria)
    if canal:
        query = query.filter(models.ReporteCiudadano.canal == canal)
    return query.order_by(models.ReporteCiudadano.creado_en.desc()).all()


@app.post("/api/v1/reportes/{reporte_id}/verificar", response_model=schemas.ReporteCiudadanoOut)
async def verificar_reporte(reporte_id: int, payload: schemas.ReporteVerificar, db: Session = Depends(get_db)):
    reporte = db.get(models.ReporteCiudadano, reporte_id)
    if not reporte:
        raise HTTPException(404, "Reporte no encontrado")

    centro = db.get(models.CentroLocal, payload.centro_id)
    if not centro:
        raise HTTPException(404, "Centro no encontrado")

    reporte.verificado = True
    reporte.centro_id = centro.id
    db.commit()
    db.refresh(reporte)

    pipeline.crear_solicitud_desde_reporte(db, reporte)

    await manager.broadcast("reporte_verificado", schemas.ReporteCiudadanoOut.model_validate(reporte).model_dump())
    return reporte


# ---------------------------------------------------------------------------
# Webhooks e integraciones (sandbox salvo USGS)
# ---------------------------------------------------------------------------

@app.get("/api/v1/webhooks/whatsapp", response_class=PlainTextResponse)
def verificar_webhook_whatsapp(
    hub_mode: Optional[str] = Query(None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(None, alias="hub.challenge"),
):
    """
    Handshake que Meta exige para conectar un número. Antes de mandar un solo
    mensaje hace un GET acá con el token que eligió quien despliega y un
    `hub.challenge`; si la respuesta no es exactamente ese challenge en texto
    plano, el panel de Meta se niega a guardar la URL del webhook.
    """
    try:
        return whatsapp.resolver_verificacion(hub_mode, hub_verify_token, hub_challenge)
    except whatsapp.WebhookNoConfigurado as error:
        # 503, no 403: el problema es de este despliegue, no de quien pregunta.
        raise HTTPException(503, str(error))
    except whatsapp.VerificacionRechazada as error:
        raise HTTPException(403, str(error))


@app.post("/api/v1/webhooks/whatsapp")
async def webhook_whatsapp(request: Request, tareas: BackgroundTasks, db: Session = Depends(get_db)):
    cuerpo = await request.body()
    firma = request.headers.get("X-Hub-Signature-256")
    if not auth.validar_firma_whatsapp(cuerpo, firma):
        raise HTTPException(401, "Firma de webhook inválida")

    payload = await request.json()
    mensaje = whatsapp.parsear_mensaje_entrante(payload)
    if mensaje is None:
        return {"recibido": True, "procesado": False}

    reporte = whatsapp.construir_reporte_desde_whatsapp(mensaje)
    dedup.marcar_posible_duplicado(db, reporte)
    db.add(reporte)
    db.commit()
    db.refresh(reporte)
    await manager.broadcast("nuevo_reporte", schemas.ReporteCiudadanoOut.model_validate(reporte).model_dump())

    # El acuse va en segundo plano: Meta espera una respuesta rápida al
    # webhook y reintenta el mensaje si tarda. Que el reporte quede guardado
    # no puede depender de que la API de salida conteste.
    tareas.add_task(whatsapp.enviar_acuse_de_recibo, mensaje["remitente"])

    return {"recibido": True, "procesado": True, "reporte_id": reporte.id}


@app.post("/sandbox/whatsapp/simular", response_model=schemas.ReporteCiudadanoOut)
async def simular_whatsapp(payload: dict, db: Session = Depends(get_db)):
    """Endpoint de desarrollo: simula un mensaje entrante sin necesitar cuenta Meta real."""
    mensaje = {"remitente": payload["remitente"], "texto": payload["texto"], "ubicacion": payload.get("ubicacion")}
    reporte = whatsapp.construir_reporte_desde_whatsapp(mensaje)
    dedup.marcar_posible_duplicado(db, reporte)
    db.add(reporte)
    db.commit()
    db.refresh(reporte)
    return reporte


@app.post("/api/v1/integraciones/ushahidi/sincronizar", response_model=List[schemas.ReporteCiudadanoOut])
async def sincronizar_ushahidi_endpoint(db: Session = Depends(get_db)):
    return await sincronizar_ushahidi(db)


# ---------------------------------------------------------------------------
# Envíos (recursos en especie en camino — NO dinero, ver spec de diseño)
# ---------------------------------------------------------------------------

@app.post("/api/v1/envios", response_model=schemas.EnvioOut)
@limiter.limit("10/minute")
async def crear_envio(request: Request, payload: schemas.EnvioCreate, db: Session = Depends(get_db)):
    """
    Público y sin autenticación, igual que /reportes y /colectivos — mismo
    riesgo de spam automatizado, así que lleva el mismo límite de 10/minuto
    por IP.
    """
    centro = db.get(models.CentroLocal, payload.centro_id)
    if not centro:
        raise HTTPException(404, "Centro no encontrado")

    envio = models.Envio(
        centro_id=payload.centro_id,
        categoria=payload.categoria,
        cantidad=payload.cantidad,
        origen=payload.origen,
        notas=payload.notas,
    )
    db.add(envio)
    db.commit()
    db.refresh(envio)
    await manager.broadcast("nuevo_envio", schemas.EnvioOut.model_validate(envio).model_dump())
    return envio


@app.get("/api/v1/envios", response_model=List[schemas.EnvioOut])
def listar_envios(
    centro_id: Optional[int] = None,
    categoria: Optional[models.CategoriaNecesidad] = None,
    estado: Optional[models.EstadoEnvio] = None,
    verificado: Optional[bool] = None,
    db: Session = Depends(get_db),
):
    query = db.query(models.Envio)
    if centro_id is not None:
        query = query.filter(models.Envio.centro_id == centro_id)
    if categoria:
        query = query.filter(models.Envio.categoria == categoria)
    if estado:
        query = query.filter(models.Envio.estado == estado)
    if verificado is not None:
        query = query.filter(models.Envio.verificado == verificado)
    return query.order_by(models.Envio.creado_en.desc()).all()


@app.patch("/api/v1/envios/{envio_id}/verificar", response_model=schemas.EnvioOut)
async def verificar_envio(envio_id: int, db: Session = Depends(get_db)):
    """
    Gate de confianza: un envío NUNCA cuenta como cobertura de una necesidad
    hasta que un humano coordinador lo confirme explícitamente por acá.
    """
    envio = db.get(models.Envio, envio_id)
    if not envio:
        raise HTTPException(404, "Envío no encontrado")
    envio.verificado = True
    db.commit()
    db.refresh(envio)
    await manager.broadcast("envio_verificado", schemas.EnvioOut.model_validate(envio).model_dump())
    return envio


@app.patch("/api/v1/envios/{envio_id}/estado", response_model=schemas.EnvioOut)
async def actualizar_estado_envio(envio_id: int, payload: schemas.EnvioEstadoUpdate, db: Session = Depends(get_db)):
    envio = db.get(models.Envio, envio_id)
    if not envio:
        raise HTTPException(404, "Envío no encontrado")
    envio.estado = payload.estado
    db.commit()
    db.refresh(envio)
    await manager.broadcast("envio_actualizado", schemas.EnvioOut.model_validate(envio).model_dump())
    return envio


# ---------------------------------------------------------------------------
# Colectivos y voluntarios ("quien puede darla") — registro público
# ---------------------------------------------------------------------------

@app.post("/api/v1/colectivos", response_model=schemas.ColectivoOut)
@limiter.limit("10/minute")
async def crear_colectivo(request: Request, payload: schemas.ColectivoCreate, db: Session = Depends(get_db), clave: Optional[str] = ClaveIdempotencia):
    """
    Registro público, sin autenticación: cualquier voluntario o colectivo
    puede anotarse. Nace sin verificar — nunca aparece como disponible ni
    se le puede asignar nada hasta que un humano coordinador lo confirme.
    """
    previo = _ya_registrado(db, models.Colectivo.clave_idempotencia, clave)
    if previo:
        return previo

    colectivo = models.Colectivo(**payload.model_dump(), clave_idempotencia=clave)
    db.add(colectivo)
    colectivo, es_nuevo = _guardar_una_vez(db, colectivo, models.Colectivo.clave_idempotencia, clave)
    if not es_nuevo:
        return colectivo
    await manager.broadcast("nuevo_colectivo", schemas.ColectivoOut.model_validate(colectivo).model_dump())
    return colectivo


@app.get("/api/v1/colectivos", response_model=List[schemas.ColectivoOut])
def listar_colectivos(
    verificado: Optional[bool] = None,
    tipo: Optional[models.TipoColectivo] = None,
    db: Session = Depends(get_db),
):
    query = db.query(models.Colectivo)
    if verificado is not None:
        query = query.filter(models.Colectivo.verificado == verificado)
    if tipo:
        query = query.filter(models.Colectivo.tipo == tipo)
    return query.order_by(models.Colectivo.creado_en.desc()).all()


@app.patch("/api/v1/colectivos/{colectivo_id}/verificar", response_model=schemas.ColectivoOut)
async def verificar_colectivo(colectivo_id: int, db: Session = Depends(get_db)):
    colectivo = db.get(models.Colectivo, colectivo_id)
    if not colectivo:
        raise HTTPException(404, "Colectivo no encontrado")
    colectivo.verificado = True
    db.commit()
    db.refresh(colectivo)
    await manager.broadcast("colectivo_verificado", schemas.ColectivoOut.model_validate(colectivo).model_dump())
    return colectivo


# ---------------------------------------------------------------------------
# Panorama nacional — vista pública agregada, sin login
# ---------------------------------------------------------------------------

@app.get("/api/v1/resumen", response_model=schemas.ResumenNacional)
def resumen_nacional(db: Session = Depends(get_db)):
    solicitudes_pendientes = (
        db.query(models.Solicitud).filter(models.Solicitud.estado == models.EstadoSolicitud.pendiente).all()
    )
    por_categoria: dict[str, int] = {}
    for s in solicitudes_pendientes:
        por_categoria[s.categoria.value] = por_categoria.get(s.categoria.value, 0) + 1

    envios_verificados_en_camino = (
        db.query(models.Envio)
        .filter(
            models.Envio.verificado.is_(True),
            models.Envio.estado.in_([models.EstadoEnvio.comprometido, models.EstadoEnvio.en_transito]),
        )
        .count()
    )

    ultimo_evento = (
        db.query(models.EventoSismico).order_by(models.EventoSismico.timestamp.desc()).first()
    )

    return schemas.ResumenNacional(
        total_centros=db.query(models.CentroLocal).filter(models.CentroLocal.activo.is_(True)).count(),
        total_centros_registrados=db.query(models.CentroLocal).count(),
        total_reportes=db.query(models.ReporteCiudadano).count(),
        reportes_pendientes_verificacion=db.query(models.ReporteCiudadano)
        .filter(models.ReporteCiudadano.verificado.is_(False))
        .count(),
        total_solicitudes_pendientes=len(solicitudes_pendientes),
        solicitudes_pendientes_por_categoria=por_categoria,
        total_colectivos_verificados=db.query(models.Colectivo)
        .filter(models.Colectivo.verificado.is_(True))
        .count(),
        total_colectivos_pendientes_verificacion=db.query(models.Colectivo)
        .filter(models.Colectivo.verificado.is_(False))
        .count(),
        total_envios_verificados_en_camino=envios_verificados_en_camino,
        ultimo_evento_sismico=ultimo_evento,
    )


# ---------------------------------------------------------------------------
# Eventos sísmicos
# ---------------------------------------------------------------------------

@app.get("/api/v1/eventos-sismicos/ultimo", response_model=Optional[schemas.EventoSismicoOut])
def ultimo_evento_sismico(db: Session = Depends(get_db)):
    return (
        db.query(models.EventoSismico)
        .order_by(models.EventoSismico.timestamp.desc())
        .first()
    )


@app.get("/api/v1/eventos-sismicos", response_model=List[schemas.EventoSismicoOut])
def listar_eventos_sismicos(dias: int = 7, db: Session = Depends(get_db)):
    """Historial reciente — no solo el último, para ver la secuencia de réplicas."""
    desde = ahora_utc() - timedelta(days=dias)
    return (
        db.query(models.EventoSismico)
        .filter(models.EventoSismico.timestamp >= desde)
        .order_by(models.EventoSismico.timestamp.desc())
        .all()
    )


@app.get("/api/v1/eventos-sismicos/alerta", response_model=schemas.AlertaSismica)
def alerta_sismica(dias: int = 7, db: Session = Depends(get_db)):
    """
    Resumen en lenguaje simple de la actividad sísmica reciente (Groq, con
    fallback por plantilla). Nunca inventa datos de daños o seguridad — solo
    reformula los eventos reales que ya tenemos registrados.
    """
    desde = ahora_utc() - timedelta(days=dias)
    eventos = (
        db.query(models.EventoSismico)
        .filter(models.EventoSismico.timestamp >= desde)
        .order_by(models.EventoSismico.timestamp.desc())
        .all()
    )
    datos = [{"magnitud": e.magnitud, "lugar": e.lugar or "ubicación sin especificar", "timestamp": e.timestamp.isoformat()} for e in eventos]
    resultado = generar_resumen_sismico(datos)
    return schemas.AlertaSismica(
        resumen=resultado["resumen"],
        generado_por_ia=resultado["generado_por_ia"],
        eventos=eventos,
    )


# ---------------------------------------------------------------------------
# Interoperabilidad / export
# ---------------------------------------------------------------------------

@app.get("/api/v1/sitrep.csv")
def sitrep_csv(formato: str = "hxl", db: Session = Depends(get_db)):
    if formato != "hxl":
        raise HTTPException(400, "Solo se soporta formato=hxl por ahora")
    return PlainTextResponse(generar_sitrep_hxl(db), media_type="text/csv")


# ---------------------------------------------------------------------------
# Tiempo real
# ---------------------------------------------------------------------------

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)
