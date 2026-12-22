"""Cliente de pruebas que espera a los trabajos en segundo plano.

/incorporate y /incorporate/order responden 202 con un trabajo; para las
pruebas de lo que HACEN da igual: se espera y se devuelve el resultado como si
la respuesta hubiera sido sincrona.
"""
from __future__ import annotations

import time


class _Respuesta:
    def __init__(self, status_code: int, cuerpo: dict):
        self.status_code = status_code
        self._cuerpo = cuerpo
        self.text = str(cuerpo)

    def json(self) -> dict:
        return self._cuerpo


def esperar(client, respuesta, limite_s: float = 300):
    if respuesta.status_code != 202 or "job" not in respuesta.json():
        return respuesta
    id_ = respuesta.json()["job"]
    fin = time.time() + limite_s
    while time.time() < fin:
        estado = client.get(f"/jobs/{id_}").json()
        if estado["status"] != "running":
            if estado["status"] == "done":
                return _Respuesta(estado["http_status"], estado["result"])
            return _Respuesta(estado["http_status"], {"detail": estado["detail"]})
        time.sleep(0.05)
    raise TimeoutError(f"el trabajo {id_} no termino en {limite_s} s")


class ClienteQueEspera:
    def __init__(self, client):
        self._client = client

    def __getattr__(self, nombre):
        return getattr(self._client, nombre)

    def post(self, url, *args, **kwargs):
        respuesta = self._client.post(url, *args, **kwargs)
        if str(url).startswith("/incorporate"):
            return esperar(self._client, respuesta)
        return respuesta
