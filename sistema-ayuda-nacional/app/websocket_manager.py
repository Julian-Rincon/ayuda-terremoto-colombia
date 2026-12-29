import asyncio
import json
import logging

from fastapi import WebSocket

logger = logging.getLogger(__name__)

TIEMPO_ENVIO_SEGUNDOS = 5


class ConnectionManager:
    """Broadcast simple para dashboards en tiempo real."""

    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, tipo: str, data: dict):
        mensaje = json.dumps({"tipo": tipo, "data": data}, default=str)
        # Copia: un cliente puede desconectarse o conectarse mientras se
        # envía; no se pisa la lista con un snapshot viejo.
        for connection in list(self.active_connections):
            try:
                await asyncio.wait_for(
                    connection.send_text(mensaje),
                    timeout=TIEMPO_ENVIO_SEGUNDOS,
                )
            except Exception:
                self.disconnect(connection)
                try:
                    await connection.close()
                except Exception:
                    pass
                logger.debug("Cliente WebSocket muerto retirado del broadcast")


manager = ConnectionManager()
