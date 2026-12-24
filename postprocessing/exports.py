"""Portable project and analysis exports. Office libraries are optional."""
import copy
import json
import os
import tempfile
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from contextlib import contextmanager
from .engineering import quality


@contextmanager
def atomic(path):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=path.suffix, delete=False) as f:
        tmp = Path(f.name)
    try:
        yield tmp
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def archive(path, project, cases=()):
    data = copy.deepcopy(project)
    with atomic(path) as tmp, ZipFile(tmp, "w", ZIP_DEFLATED) as z:
        for i, body in enumerate(data["bodies"]):
            src = Path(body["path"])
            body["path"] = f"geometry/{i:03d}_{src.name}"
            z.write(src, body["path"])
        for i, folder in enumerate(cases):
            for name in ("config.cfg", "history.csv", "surface_flow.vtu", "flow.vtu",
                         "surface_flow.csv", "mesh.su2"):
                src = Path(folder)/name
                if src.is_file():
                    z.write(src, f"cases/{i:05d}/{name}")
        z.writestr("project.json", json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))


def workbook(path, rows, performance, headers):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    sheet = book.active
    sheet.title = "Режимы"
    keys = "speed altitude aoa beta mach rho area cl cd cm csf cmx cmz rms iters".split()
    sheet.append("V_м/с H_м α_° β_° M ρ_кг/м³ S_м² CL CD Cm CSF CMx CMz log_RMS Итерации K Диагностика".split())
    for r in rows:
        k = r["cl"]/r["cd"] if r["cd"] > 0 and not r.get("error") else None
        sheet.append([r.get(key) for key in keys]+[k, quality(r)])
    if performance:
        sheet = book.create_sheet("Лётные характеристики")
        sheet.append(list(headers.values()))
        for r in performance:
            sheet.append([r[k] for k in headers])
    for ws in book:
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="174963")
            ws.column_dimensions[get_column_letter(cell.column)].width = 55 if cell.value == "Диагностика" else 17
    with atomic(path) as tmp:
        book.save(tmp)


def document(path, text, figure=None, images=None):
    """Word (*.docx) или PDF: текст расчёта + рисунки.

    images — список (подпись, png_bytes); если не задан, но задан
    figure (matplotlib), он сериализуется как единственный рисунок.
    """
    """Word (*.docx) или PDF: текст расчёта + опционный график.

    figure=None — документ без рисунка (таблицы и разделы текстом).
    """
    from io import BytesIO
    from html import escape
    if images is None and figure is not None:
        buf = BytesIO()
        figure.savefig(buf, format="png", dpi=150, bbox_inches="tight")
        images = [("График результатов", buf.getvalue())]
    images = [im for im in (images or []) if im[1]]
    with atomic(path) as tmp:
        if tmp.suffix.lower() == ".docx":
            from docx import Document
            from docx.shared import Inches, Pt
            doc = Document()
            doc.add_heading("AeroOpt · Результаты расчёта", 0)
            for caption, data in images:
                doc.add_picture(BytesIO(data), width=Inches(6))
                if caption:
                    doc.add_paragraph(caption)
            run = doc.add_paragraph().add_run(text)
            run.font.name = "Courier New"
            run.font.size = Pt(9)
            doc.save(tmp)
        else:
            from PyQt5.QtCore import QUrl
            from PyQt5.QtGui import QImage, QTextDocument, QPdfWriter, QPageSize
            pdf = QPdfWriter(str(tmp))
            pdf.setResolution(96)
            pdf.setPageSize(QPageSize(QPageSize.A4))
            doc = QTextDocument()
            parts = ['<h1>AeroOpt · Результаты расчёта</h1>']
            for i, (caption, data) in enumerate(images):
                name = "fig%d.png" % i
                doc.addResource(QTextDocument.ImageResource, QUrl(name),
                                QImage.fromData(data))
                parts.append('<img src="%s" width="600"><p>%s</p>'
                             % (name, escape(caption or "")))
            parts.append('<pre style="font-size:10pt;white-space:pre-wrap">'
                         + escape(text) + '</pre>')
            doc.setHtml("".join(parts))
            doc.print_(pdf)
            del pdf
        if not tmp.stat().st_size:
            raise OSError("Пустой документ")
