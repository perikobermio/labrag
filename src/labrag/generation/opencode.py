"""Generacion con OpenCode Go, que habla el dialecto de OpenAI.

Se usa httpx directamente y no el SDK de OpenAI: la peticion es una sola, el
formato SSE esta estabilizado desde hace anios, y asi no se anade una
dependencia entera para dos campos.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterator

import httpx

from .. import config
from ..retrieval.base import Hit
from .base import SYSTEM_PROMPT, Turno, build_user_prompt, recortar_historial

log = logging.getLogger("labrag.llm.opencode")


class MissingCredentials(Exception):
    pass


def explicar_conexion(exc: Exception) -> str:
    """Traduce fallos de red a algo que se pueda arreglar.

    En una red corporativa con proxy que intercepta TLS, el sintoma es un
    CERTIFICATE_VERIFY_FAILED que no dice nada por si mismo.
    """
    texto = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in texto:
        return (
            "el certificado del proveedor no se pudo verificar. Si hay un proxy "
            "corporativo que intercepta TLS, apunta SSL_CERT_FILE al bundle de "
            "la CA de la empresa. Detalle: " + texto
        )
    if "proxy" in texto.lower():
        return f"fallo al salir por el proxy ({texto}). Revisa HTTPS_PROXY/NO_PROXY"
    return f"no se pudo conectar con el proveedor: {texto}"


class OpenCodeGenerator:
    provider = "opencode"

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
    ):
        self.model = model or config.LLM_MODEL
        self.base_url = (base_url or config.LLM_BASE_URL).rstrip("/")
        self._api_key = api_key if api_key is not None else config.LLM_API_KEY
        self._usage: dict = {}

        if not self._api_key:
            raise MissingCredentials(
                "falta la clave de OpenCode: pon OPENCODE_API_KEY en el .env"
            )
        if not self.model:
            raise ValueError("falta LLM_MODEL")

    # ------------------------------------------------------------------ http

    def _headers(self, sesion: str | None = None) -> dict:
        # OpenCode Go rechaza las peticiones sin sesion (MissingSessionID) y pide
        # que el cliente se identifique con su propio user-agent, no con el de
        # la libreria HTTP.
        cabeceras = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": "labrag/1.0",
        }
        if sesion:
            cabeceras["x-opencode-session"] = sesion
        return cabeceras

    def _mensajes(self, question: str, hits: list[Hit], history) -> list[dict]:
        mensajes = [{"role": "system", "content": SYSTEM_PROMPT}]
        # De los turnos anteriores se manda pregunta y respuesta, nunca sus
        # fragmentos: repetirlos multiplicaria el prompt sin aportar nada.
        for turno in recortar_historial(history):
            mensajes.append({"role": "user", "content": turno.pregunta})
            mensajes.append({"role": "assistant", "content": turno.respuesta})
        mensajes.append({"role": "user", "content": build_user_prompt(question, hits)})
        return mensajes

    @staticmethod
    def _sesion(question: str, history) -> str:
        """Identificador estable de la conversacion.

        La API no guarda sesiones (el historial lo manda el cliente), asi que
        se deriva de la PRIMERA pregunta: es la misma en todos los turnos de una
        conversacion y distinta entre conversaciones. Sirve a OpenCode para
        enrutar y aprovechar la cache de prompt.
        """
        primera = history[0].pregunta if history else question
        return "labrag-" + hashlib.sha256(primera.encode()).hexdigest()[:24]

    def _cuerpo(self, question: str, hits: list[Hit], stream: bool, history) -> dict:
        return {
            "model": self.model,
            "stream": stream,
            "stream_options": {"include_usage": True} if stream else None,
            # Fidelidad al texto, no creatividad.
            "temperature": 0.1,
            "max_tokens": config.LLM_MAX_TOKENS,
            "reasoning_effort": config.LLM_REASONING_EFFORT or None,
            "messages": self._mensajes(question, hits, history),
        }

    def stream(
        self, question: str, hits: list[Hit], history: list[Turno] | None = None
    ) -> Iterator[str]:
        cuerpo = {
            k: v
            for k, v in self._cuerpo(question, hits, True, history).items()
            if v is not None
        }
        # trust_env se deja activo a proposito: un proveedor remoto puede
        # necesitar el proxy corporativo para salir a internet.
        try:
            with httpx.Client(
                timeout=httpx.Timeout(config.LLM_READ_TIMEOUT, connect=15.0)
            ) as cliente:
                with cliente.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    json=cuerpo,
                    headers=self._headers(self._sesion(question, history or [])),
                ) as res:
                    if res.status_code >= 400:
                        res.read()
                        raise httpx.HTTPStatusError(
                            self._explicar(res), request=res.request, response=res
                        )
                    yield from self._leer_sse(res)
        except httpx.ConnectError as exc:
            raise ConnectionError(explicar_conexion(exc)) from exc
        except httpx.ReadTimeout as exc:
            raise TimeoutError(
                f"OpenCode no contesto en {config.LLM_READ_TIMEOUT:.0f} s"
            ) from exc

    def completar(
        self,
        mensajes: list[dict],
        sesion: str,
        max_tokens: int = 500,
        extra: dict | None = None,
    ) -> str:
        """Una peticion suelta, sin streaming, para tareas internas (p. ej.
        ordenar las fotos de un acta). No pasa por el prompt de consulta.

        `extra` va tal cual en el cuerpo: sirve para controlar el razonamiento
        (`reasoning_effort`, `thinking`). Lanza ValueError si la respuesta
        llega vacia, diciendo por que: el caso tipico es un modelo que gasta
        todo `max_tokens` razonando y se corta antes de contestar.
        """
        cuerpo = {
            "model": self.model,
            "stream": False,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": mensajes,
            **(extra or {}),
        }
        try:
            with httpx.Client(
                timeout=httpx.Timeout(config.LLM_READ_TIMEOUT, connect=15.0)
            ) as cliente:
                res = cliente.post(
                    f"{self.base_url}/chat/completions",
                    json=cuerpo,
                    headers=self._headers(sesion),
                )
        except httpx.ConnectError as exc:
            raise ConnectionError(explicar_conexion(exc)) from exc
        except httpx.ReadTimeout as exc:
            raise TimeoutError(
                f"OpenCode no contesto en {config.LLM_READ_TIMEOUT:.0f} s"
            ) from exc
        if res.status_code >= 400:
            raise httpx.HTTPStatusError(
                self._explicar(res), request=res.request, response=res
            )
        datos = res.json()
        opcion = (datos.get("choices") or [{}])[0]
        texto = (opcion.get("message") or {}).get("content") or ""
        if not texto.strip():
            detalle = (datos.get("usage") or {}).get("completion_tokens_details") or {}
            raise ValueError(
                f"respuesta vacia (finish_reason={opcion.get('finish_reason')}, "
                f"razonamiento={detalle.get('reasoning_tokens')} tokens de {max_tokens})"
            )
        return texto

    def _leer_sse(self, res: httpx.Response) -> Iterator[str]:
        for linea in res.iter_lines():
            if not linea.startswith("data: "):
                continue
            datos = linea[6:].strip()
            if datos == "[DONE]":
                break
            trozo = json.loads(datos)
            if uso := trozo.get("usage"):
                self._registrar(uso, trozo)
            for opcion in trozo.get("choices") or ():
                if texto := (opcion.get("delta") or {}).get("content"):
                    yield texto
                if motivo := opcion.get("finish_reason"):
                    self._usage["stop_reason"] = motivo
                    if motivo == "length":
                        log.warning(
                            "respuesta cortada por max_tokens=%s", config.LLM_MAX_TOKENS
                        )

    def _registrar(self, uso: dict, trozo: dict) -> None:
        self._usage.update(
            {
                "input_tokens": uso.get("prompt_tokens"),
                "output_tokens": uso.get("completion_tokens"),
                "model": trozo.get("model", self.model),
            }
        )

    def _explicar(self, res: httpx.Response) -> str:
        """Traduce los errores mas frecuentes a algo que se pueda arreglar."""
        mensaje = ""
        try:
            cuerpo = res.json()
            detalle = cuerpo.get("error", cuerpo)
            if isinstance(detalle, dict):
                # Lo habitual es error.message, pero a veces message viene en la
                # raiz. Descartarlo perdia el texto mas util de la respuesta.
                mensaje = detalle.get("message") or detalle.get("detail") or ""
            else:
                mensaje = str(detalle)
        except Exception:
            mensaje = res.text[:300]
        if not mensaje:
            mensaje = res.text[:300]
        pistas = {
            401: "clave invalida o ausente",
            402: "la suscripcion no esta activa o no cubre este uso",
            403: "la clave no tiene permiso para este modelo",
            404: f"el modelo {self.model!r} no existe en OpenCode Go",
            413: "el prompt es demasiado grande: baja LLM_TOP_K",
            429: "limite de uso de la suscripcion alcanzado: espera un poco",
        }
        pista = pistas.get(res.status_code, "")
        return f"OpenCode devolvio {res.status_code}" + (
            f" ({pista})" if pista else ""
        ) + (f": {mensaje}" if mensaje else "")

    def usage(self) -> dict:
        return dict(self._usage)

    # ------------------------------------------------------------ diagnostico

    def modelos(self) -> list[str]:
        """Modelos que la clave puede usar. El catalogo de Go cambia."""
        with httpx.Client(timeout=30.0) as cliente:
            res = cliente.get(f"{self.base_url}/models", headers=self._headers())
            res.raise_for_status()
            datos = res.json().get("data", [])
        return sorted(m.get("id", "?") for m in datos)
