"""Trabajos largos en segundo plano, consultables por id.

Motivo, visto en produccion: incorporar un acta de 6 fotos tardo ~67 s (OCR y
troceado) y algo entre el navegador y la API (proxy corporativo, la red) corto
la conexion a los ~60 s sin respuesta. El documento quedo bien indexado, pero
la web mostro "Ezin izan da zerbitzariarekin konektatu".

Asi que lo que tarda no se hace dentro de la peticion: la peticion recibe los
ficheros, lanza el trabajo y responde 202 con su id; la web pregunta por el en
`GET /jobs/{id}` cada poco. Ninguna peticion dura mas que la subida.

En memoria y no en la base de datos a proposito: la API corre en UN proceso
(ver docker/entrypoint.sh) y un trabajo a medias no sobrevive a un reinicio de
todos modos. Los terminados se olvidan pasada una hora.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger("labrag.trabajos")

_RETENCION_S = 3600


class FalloTrabajo(Exception):
    """Fallo esperado, con el codigo HTTP que tendria si fuera sincrono."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(slots=True)
class Trabajo:
    id: str
    tipo: str
    estado: str = "running"  # running | done | error
    fase: str = ""
    resultado: dict | None = None
    status: int | None = None  # codigo HTTP equivalente del resultado
    detalle: str | None = None
    creado: float = field(default_factory=time.time)
    terminado: float | None = None

    def publico(self) -> dict:
        return {
            "id": self.id,
            "kind": self.tipo,
            "status": self.estado,
            "phase": self.fase,
            "result": self.resultado,
            "http_status": self.status,
            "detail": self.detalle,
            "elapsed_s": round((self.terminado or time.time()) - self.creado, 1),
        }


_trabajos: dict[str, Trabajo] = {}
_cerrojo = threading.Lock()


def _limpiar() -> None:
    limite = time.time() - _RETENCION_S
    for clave in [k for k, t in _trabajos.items() if t.terminado and t.terminado < limite]:
        del _trabajos[clave]


def lanzar(tipo: str, funcion: Callable[[Trabajo], dict], exito: int = 200) -> Trabajo:
    """Ejecuta `funcion(trabajo)` en un hilo. Su retorno es el resultado.

    La funcion puede ir anotando `trabajo.fase` para que la web ensene en que
    paso esta. Un FalloTrabajo se guarda con su codigo; cualquier otra
    excepcion, como 500.
    """
    trabajo = Trabajo(id=uuid.uuid4().hex[:16], tipo=tipo)
    with _cerrojo:
        _limpiar()
        _trabajos[trabajo.id] = trabajo

    def correr() -> None:
        try:
            trabajo.resultado = funcion(trabajo)
            trabajo.status = exito
            trabajo.estado = "done"
        except FalloTrabajo as exc:
            trabajo.status, trabajo.detalle, trabajo.estado = exc.status, exc.detail, "error"
        except Exception as exc:
            log.exception("fallo el trabajo %s (%s)", trabajo.id, tipo)
            trabajo.status, trabajo.detalle, trabajo.estado = 500, str(exc) or type(exc).__name__, "error"
        finally:
            trabajo.terminado = time.time()

    threading.Thread(target=correr, name=f"trabajo-{tipo}-{trabajo.id}", daemon=True).start()
    return trabajo


def obtener(id_: str) -> Trabajo | None:
    with _cerrojo:
        return _trabajos.get(id_)
