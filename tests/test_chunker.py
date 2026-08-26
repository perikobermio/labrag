from labrag.ingest import chunker
from labrag.ingest.chunker import chunk_document, count_tokens
from labrag.models import Page

CONVENIO = """CONVENIO COLECTIVO DE ETB

TITULO III
ORGANIZACION DEL TRABAJO

CAPITULO II
Jornada y turnos

Articulo 34. Cambios de turno.
1. Los cambios de turno deberan comunicarse al trabajador con una antelacion
minima de 48 horas, salvo causa de fuerza mayor debidamente acreditada.
2. Cuando el cambio afecte a mas de dos jornadas consecutivas sera necesario
el acuerdo expreso del trabajador afectado.

Articulo 35. Permisos retribuidos.
El personal tendra derecho a permiso retribuido en los supuestos previstos en
la legislacion vigente, previa comunicacion y justificacion suficiente ante el
responsable de la unidad correspondiente.
"""


def _chunks(text: str, por_pagina: int = 10_000):
    """Trocea partiendo el texto en paginas de tamano fijo."""
    trozos = [text[i : i + por_pagina] for i in range(0, len(text), por_pagina)]
    return chunk_document([Page(i, t) for i, t in enumerate(trozos, start=1)])


def test_no_parte_articulos_por_la_mitad():
    chunks = _chunks(CONVENIO)
    a34 = [c for c in chunks if "Articulo 34" in (c.heading_path or "")]
    assert len(a34) == 1
    assert "48 horas" in a34[0].content
    assert "acuerdo expreso" in a34[0].content
    # y no se cuela el texto del 35
    assert "permiso retribuido" not in a34[0].content


def test_heading_path_jerarquico():
    paths = {c.heading_path for c in _chunks(CONVENIO)}
    assert "TITULO III > CAPITULO II > Articulo 34. Cambios de turno" in paths
    assert "TITULO III > CAPITULO II > Articulo 35. Permisos retribuidos" in paths


def test_anexo_reinicia_la_jerarquia():
    texto = CONVENIO + "\nANEXO I\nTABLAS SALARIALES\n\n" + "Grupo 1 ... 32.500 euros\n" * 30
    anexos = [c for c in _chunks(texto) if (c.heading_path or "").startswith("ANEXO I")]
    assert anexos, "el anexo debe generar sus propios fragmentos"
    assert all("TITULO" not in c.heading_path for c in anexos)


def test_paginas_correctas_en_documento_multipagina():
    chunks = chunk_document(
        [Page(1, "Articulo 1. Ambito.\nSe aplica a todo el personal."),
         Page(2, "Articulo 2. Vigencia.\nHasta el 31 de diciembre.")]
    )
    p = {c.heading_path: (c.page_from, c.page_to) for c in chunks}
    assert p["Articulo 1. Ambito"] == (1, 1)
    assert p["Articulo 2. Vigencia"] == (2, 2)


def test_respeta_el_tamano_maximo_y_solapa():
    parrafo = ("El personal afectado por la modificacion de jornada dispondra "
               "de los permisos correspondientes segun el cuadrante vigente. ")
    texto = "Articulo 40. Jornada.\n" + "\n\n".join([parrafo * 6] * 12)
    chunks = _chunks(texto)
    assert len(chunks) > 1, "un articulo largo debe partirse"
    assert all(c.token_count <= chunker.MAX_TOKENS + chunker.MIN_TOKENS for c in chunks)
    assert all(c.heading_path == "Articulo 40. Jornada" for c in chunks)
    # los fragmentos posteriores al primero arrastran cola del anterior
    assert chunks[1].meta["overlaps_previous"] is True
    cola = " ".join(chunks[0].content.split()[-10:])
    assert cola in " ".join(chunks[1].content.split())


def test_apartados_numerados_no_son_encabezados():
    texto = ("Articulo 12. Vacaciones.\n"
             "1. El personal disfrutara de 23 dias laborables.\n"
             "2. El calendario se pactara en enero.\n")
    chunks = _chunks(texto)
    assert len(chunks) == 1
    assert chunks[0].heading_path == "Articulo 12. Vacaciones"


def test_numeracion_de_manual_si_es_encabezado():
    texto = ("3.2 Alta de usuario\nSe accede desde el panel de administracion.\n\n"
             "3.3 Baja de usuario\nSe requiere aprobacion del responsable.\n")
    paths = [c.heading_path for c in _chunks(texto)]
    assert "3.2 Alta de usuario" in paths
    assert "3.3 Baja de usuario" in paths


def test_documento_sin_estructura_se_trocea_igual():
    texto = "\n\n".join(["Texto corrido sin encabezados de ningun tipo."] * 3)
    chunks = _chunks(texto)
    assert len(chunks) == 1
    assert chunks[0].heading_path is None


def test_ord_consecutivo_y_sin_huecos():
    chunks = _chunks(CONVENIO)
    assert [c.ord for c in chunks] == list(range(len(chunks)))


def test_documento_vacio():
    assert chunk_document([Page(1, "   ")]) == []


def test_count_tokens_crece_con_el_texto():
    assert count_tokens("una palabra") < count_tokens("una palabra mas larga aqui")


def test_encabezado_sin_cuerpo_no_se_pierde():
    """Un documento que es solo un encabezado debe generar fragmento."""
    chunks = _chunks("3.2 Alta de usuario\n")
    assert len(chunks) == 1
    assert chunks[0].heading_path == "3.2 Alta de usuario"
    assert "Alta de usuario" in chunks[0].content


def test_encabezado_contenedor_no_genera_fragmento_propio():
    """Un TITULO con hijos viaja en el path, no como fragmento suelto."""
    texto = "TITULO III\n\nArticulo 1. Ambito.\nSe aplica a todo el personal.\n"
    paths = [c.heading_path for c in _chunks(texto)]
    assert paths == ["TITULO III > Articulo 1. Ambito"]
