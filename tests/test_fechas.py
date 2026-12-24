"""Tests de la fecha del documento sacada del propio documento."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pytest

from labrag.ingest import fechas
from labrag.models import Page

D = dt.date


@pytest.mark.parametrize(
    "texto,esperada",
    [
        ("Bilbao, 17 de junio de 2025\nACTA DE LA REUNIÓN", D(2025, 6, 17)),
        ("Reunión celebrada el 4 de Septiembre del 2024.", D(2024, 9, 4)),
        ("Bilbon, 2025eko ekainaren 17an\nBILERAREN AKTA", D(2025, 6, 17)),
        ("2017ko uztailaren 6a, Bilbo", D(2017, 7, 6)),
        ("Fecha: 06/11/2025", D(2025, 11, 6)),
        ("Data: 2025-06-04", D(2025, 6, 4)),
        # La PRIMERA que aparece, no la primera de cada formato.
        ("Acta 17/06/2025. Se aprueba el acuerdo de 3 de marzo de 2019.", D(2025, 6, 17)),
        ("Bilbao, 12 de junio de 2025. Revisión del acta del 01/02/2024.", D(2025, 6, 12)),
        # Lo que no es una fecha válida se salta.
        ("Ley 3/2015 y 31/02/2025; firmado el 5 de mayo de 2025", D(2025, 5, 5)),
        ("Expediente 2025/123/4", None),
        ("Sin ninguna fecha", None),
    ],
)
def test_fecha_del_texto(texto, esperada):
    assert fechas.del_texto([Page(1, texto)]) == esperada


def test_solo_mira_el_principio():
    relleno = "texto sin fechas. " * 400
    assert fechas.del_texto([Page(1, relleno + "17 de junio de 2025")]) is None
    assert fechas.del_texto([Page(1, "x"), Page(2, "y"), Page(3, "17 de junio de 2025")]) is None


def test_no_acepta_fechas_futuras_ni_absurdas():
    assert fechas.del_texto([Page(1, "el 1 de enero de 2199")]) is None
    assert fechas.del_texto([Page(1, "el 1 de enero de 1810")]) is None


@pytest.mark.parametrize(
    "nombre,esperada",
    [
        ("2025.06.17 NET akta + eranskinak.pdf", D(2025, 6, 17)),
        ("Acta 2024-03-05.docx", D(2024, 3, 5)),
        ("acta_17_06_2025.pdf", D(2025, 6, 17)),
        ("doc00976320251106163703.pdf", D(2025, 11, 6)),
        ("Hitzarmenak.pdf", None),
        ("ekainak-4ko-BILERA.docx", None),
    ],
)
def test_fecha_del_nombre(nombre, esperada):
    assert fechas.del_nombre(nombre) == esperada


def test_orden_de_preferencia(tmp_path: Path):
    f = tmp_path / "2024.01.02 acta.txt"
    f.write_text("x")
    os.utime(f, (0, 1683244800))

    assert fechas.fecha_documento(f, [Page(1, "Bilbao, 17 de junio de 2025")]) == (
        D(2025, 6, 17), "texto")
    assert fechas.fecha_documento(f, [Page(1, "sin fecha")]) == (D(2024, 1, 2), "nombre")

    g = tmp_path / "acta.txt"
    g.write_text("x")
    os.utime(g, (0, 1683244800))  # 2023-05-05
    # Ni la fecha de modificacion ni la de creacion del fichero cuentan: son
    # la de subida, no la del documento. Mejor sin fecha que con una falsa.
    assert fechas.fecha_documento(g, [Page(1, "sin fecha")]) == (None, None)
