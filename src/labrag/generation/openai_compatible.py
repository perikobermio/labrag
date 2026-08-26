"""Generacion contra cualquier servicio que hable el dialecto de OpenAI.

Cubre de una vez Groq, OpenRouter, Cerebras, Gemini (que publica un endpoint
compatible), Mistral y cualquier otro: lo unico que cambia es la URL, la clave
y el nombre del modelo. El prompt y la verificacion de citas son los mismos
que para Claude o para el modelo local.

Se usa httpx directamente y no el SDK de OpenAI: la peticion es una sola, el
formato SSE esta estabilizado desde hace anios, y asi no se anade una
dependencia entera para dos campos.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator

import httpx

from .. import config
from ..retrieval.base import Hit
from .base import SYSTEM_PROMPT, Turno, build_user_prompt, recortar_historial

log = logging.getLogger("labrag.llm.openai")


class MissingCredentials(Exception):
    pass


class MissingBaseUrl(Exception):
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


class OpenAICompatibleGenerator:
    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        provider: str | None = None,
    ):
        self.provider = provider or config.LLM_PROVIDER
        # El preset se resuelve aqui, a partir del proveedor real, y no al
        # importar config: asi el mensaje de error dice lo que de verdad falta
        # aunque el proveedor se cambie en caliente.
        preset = config.OPENAI_COMPATIBLE.get(self.provider, {})
        self.model = model or config.LLM_MODEL or preset.get("model", "")
        self.base_url = (
            base_url or config.LLM_BASE_URL or preset.get("base_url", "")
        ).rstrip("/")
        self._api_key = (
            api_key
            if api_key is not None
            else (config.LLM_API_KEY or os.environ.get(preset.get("key_env", ""), ""))
        )
        self._usage: dict = {}

        if not self.base_url:
            raise MissingBaseUrl(
                f"falta la URL del proveedor {self.provider!r}: define LLM_BASE_URL"
            )
        if not self._api_key:
            variable = preset.get("key_env", "LLM_API_KEY")
            raise MissingCredentials(
                f"falta la clave de {self.provider}: pon {variable} en el .env"
            )
        if not self.model:
            raise ValueError(f"falta LLM_MODEL para el proveedor {self.provider!r}")

    # ------------------------------------------------------------------ http

    def _headers(self) -> dict:
        cabeceras = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        if self.provider == "openrouter":
            # OpenRouter usa estas dos para atribuir el trafico.
            cabeceras["HTTP-Referer"] = config.LLM_APP_URL
            cabeceras["X-Title"] = "labrag"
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

    def _cuerpo(self, question: str, hits: list[Hit], stream: bool, history) -> dict:
        return {
            "model": self.model,
            "stream": stream,
            "stream_options": {"include_usage": True} if stream else None,
            # Fidelidad al texto, no creatividad.
            "temperature": 0.1,
            "max_tokens": config.LLM_MAX_TOKENS,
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
            with httpx.Client(timeout=httpx.Timeout(180.0, connect=15.0)) as cliente:
                with cliente.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    json=cuerpo,
                    headers=self._headers(),
                ) as res:
                    if res.status_code >= 400:
                        res.read()
                        raise httpx.HTTPStatusError(
                            self._explicar(res), request=res.request, response=res
                        )
                    yield from self._leer_sse(res)
        except httpx.ConnectError as exc:
            raise ConnectionError(explicar_conexion(exc)) from exc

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
        """Traduce los errores mas frecuentes de los planes gratuitos."""
        try:
            detalle = res.json().get("error", {})
            mensaje = detalle.get("message") if isinstance(detalle, dict) else str(detalle)
        except Exception:
            mensaje = res.text[:300]
        pistas = {
            401: "clave invalida o ausente",
            403: "la clave no tiene permiso para este modelo",
            404: f"el modelo {self.model!r} no existe en {self.provider}",
            413: "el prompt es demasiado grande: baja LLM_TOP_K",
            429: "limite del plan gratuito alcanzado: espera o baja la frecuencia",
        }
        pista = pistas.get(res.status_code, "")
        return f"{self.provider} devolvio {res.status_code}" + (
            f" ({pista})" if pista else ""
        ) + (f": {mensaje}" if mensaje else "")

    def usage(self) -> dict:
        return dict(self._usage)

    # ------------------------------------------------------------ diagnostico

    def modelos(self) -> list[str]:
        """Modelos que la clave puede usar. Los catalogos gratuitos cambian."""
        with httpx.Client(timeout=30.0) as cliente:
            res = cliente.get(f"{self.base_url}/models", headers=self._headers())
            res.raise_for_status()
            datos = res.json().get("data", [])
        return sorted(m.get("id", "?") for m in datos)
