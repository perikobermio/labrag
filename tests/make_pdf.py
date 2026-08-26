"""Genera un PDF minimo pero valido (con xref) para los tests, sin dependencias."""
from __future__ import annotations

from pathlib import Path


def make_pdf(path: Path, pages: list[str]) -> Path:
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font_id = None
    page_ids: list[int] = []
    content_ids: list[int] = []
    for text in pages:
        lines = b"".join(
            b"(%s) Tj 0 -18 Td " % line.encode("latin-1", "replace")
            for line in text.split("\n")
        )
        stream = b"BT /F1 12 Tf 72 720 Td " + lines + b"ET"
        content_ids.append(
            add(b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream))
        )
    font_id = add(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    pages_id = len(objs) + len(pages) + 1
    for cid in content_ids:
        page_ids.append(
            add(
                b"<</Type/Page/Parent %d 0 R/MediaBox[0 0 612 792]"
                b"/Contents %d 0 R/Resources<</Font<</F1 %d 0 R>>>>>>"
                % (pages_id, cid, font_id)
            )
        )
    kids = b" ".join(b"%d 0 R" % i for i in page_ids)
    pages_id = add(b"<</Type/Pages/Kids[%s]/Count %d>>" % (kids, len(page_ids)))
    root_id = add(b"<</Type/Catalog/Pages %d 0 R>>" % pages_id)

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj" % i + body + b"endobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer<</Size %d/Root %d 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        root_id,
        xref_at,
    )
    path.write_bytes(bytes(out))
    return path


if __name__ == "__main__":
    import sys

    make_pdf(
        Path(sys.argv[1]),
        [
            "Articulo 34. Cambios de turno.\n"
            "Los cambios de turno deberan comunicarse con 48 horas de antelacion.",
            "Articulo 35. Permisos.\nEl personal podra solicitar permiso retribuido.",
        ],
    )
