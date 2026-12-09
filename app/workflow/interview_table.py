"""Deterministic, fail-closed selection of applied interview rows."""
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from typing import TypedDict

from app.inference import InferenceError


class InterviewValidationError(InferenceError):
    """Safe, actionable input errors published in the existing per-file status."""


class AppliedRow(TypedDict):
    fila_ref: str
    pregunta: str
    transcripcion: str


@dataclass
class Cell:
    text: str
    row: int
    column: int
    rows: int = 1
    columns: int = 1
    ambiguous: bool = False


@dataclass
class Table:
    rows: list[list[Cell]]
    columns: int


def normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.casefold())
                   if not unicodedata.combining(c)).strip()


def is_section_title(text: str) -> bool:
    title = ' '.join(normalized(text).split())
    return (re.match(r'^(?:seccion(?:es)?|modulos?)\b', title) is not None
            or title == 'observaciones finales')


HEADERS = ('aplicada', 'pregunta', 'transcripcion')
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def read_docx(path):
    with ZipFile(path) as archive:
        root = ET.fromstring(archive.read('word/document.xml'))
    tables = []
    # Nested tables cannot reliably be interpreted as independent interview rows.
    for table in root.findall(f'./{W}body/{W}tbl'):
        rows = []
        for ri, row in enumerate(table.findall(f'{W}tr')):
            before = row.find(f'{W}trPr/{W}gridBefore')
            column = int(before.get(W + 'val', '0')) if before is not None else 0
            cells = []
            for cell in row.findall(f'{W}tc'):
                span = cell.find(f'{W}tcPr/{W}gridSpan')
                width = int(span.get(W + 'val', '1')) if span is not None else 1
                paragraphs = []
                for paragraph in cell.findall(f'{W}p'):
                    parts = []
                    for node in paragraph.iter():
                        if node.tag == W + 't':
                            parts.append(node.text or '')
                        elif node.tag == W + 'tab':
                            parts.append('\t')
                        elif node.tag in (W + 'br', W + 'cr'):
                            parts.append('\n')
                    paragraphs.append(''.join(parts))
                ambiguous = (cell.find(f'{W}tcPr/{W}vMerge') is not None
                             or cell.find(f'{W}tcPr/{W}hMerge') is not None
                             or cell.find(f'{W}tbl') is not None)
                cells.append(Cell('\n'.join(paragraphs), ri, column,
                                  columns=width, ambiguous=ambiguous))
                column += width
            rows.append(cells)
        grid = table.find(f'{W}tblGrid')
        tables.append(Table(rows, len(grid) if grid is not None else 0))
    return tables


def read_doc(path):
    """Convert in an isolated directory, retaining table structure and the original."""
    with tempfile.TemporaryDirectory(prefix='interview-doc-') as directory:
        target = Path(directory) / 'interview.docx'
        soffice = shutil.which('soffice') or shutil.which('libreoffice')
        if soffice:
            command = [soffice, f'-env:UserInstallation={Path(directory).as_uri()}/profile',
                       '--headless', '--convert-to', 'docx', '--outdir', directory, str(path.resolve())]
            target = Path(directory) / (path.stem + '.docx')
        elif shutil.which('textutil'):
            # Cocoa's DOCX writer flattens tables; its HTML writer retains cells.
            target = Path(directory) / 'interview.html'
            command = ['textutil', '-convert', 'html', '-output', str(target), str(path.resolve())]
        else:
            raise InterviewValidationError(
                f'{path.name}: no se puede reconstruir la tabla DOC; instala LibreOffice o guarda el original como DOCX.')
        subprocess.run(command, check=True, capture_output=True, timeout=120)
        return read_html_tables(target) if target.suffix == '.html' else read_docx(target)


def read_html_tables(path):
    from lxml import html

    root = html.fromstring(path.read_bytes())
    tables = []
    def text(node):
        parts = [node.text or '']
        for child in node:
            tail = child.tail or ''
            if child.tag == 'br':
                parts.append('\n')
                # Cocoa adds a source-formatting newline immediately after <br>.
                parts.append(tail[1:] if tail.startswith('\n') else tail)
            else:
                parts.extend((text(child), tail))
        return ''.join(parts)

    for table in root.xpath('//table[not(ancestor::table)]'):
        rows = []
        for ri, row in enumerate(table.xpath('./tr | ./tbody/tr | ./thead/tr | ./tfoot/tr')):
            cells = []
            column = 0
            for cell in row.xpath('./td | ./th'):
                paragraphs = cell.xpath('./p')
                value = '\n'.join(text(p) for p in paragraphs) if paragraphs else text(cell).strip()
                width = int(cell.get('colspan', '1'))
                height = int(cell.get('rowspan', '1'))
                cells.append(Cell(value, ri, column, height, width,
                                  bool(cell.xpath('.//table'))))
                column += width
            rows.append(cells)
        tables.append(Table(rows, max((sum(c.columns for c in row) for row in rows), default=0)))
    return tables


def read_pdf(path):
    from docling.document_converter import DocumentConverter
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
    from docling.document_converter import PdfFormatOption

    options = PdfPipelineOptions(do_table_structure=True)
    options.table_structure_options.do_cell_matching = True
    options.table_structure_options.mode = TableFormerMode.ACCURATE
    result = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(
        pipeline_options=options)}).convert(str(path.resolve()))
    if getattr(result.status, 'value', result.status) != 'success':
        raise InterviewValidationError(f'{path.name}: conversión PDF incompleta; no se puede asociar la tabla con seguridad.')
    tables = []
    for table in result.document.tables:
        data = table.data
        rows = [[] for _ in range(data.num_rows)]
        for cell in data.table_cells:
            ri, ci = cell.start_row_offset_idx, cell.start_col_offset_idx
            if not 0 <= ri < data.num_rows:
                raise InterviewValidationError(f'{path.name}: tabla PDF con posición de fila ambigua.')
            rows[ri].append(Cell(cell.text, ri, ci,
                                 cell.end_row_offset_idx - ri,
                                 cell.end_col_offset_idx - ci,
                                 cell.row_span != cell.end_row_offset_idx - ri
                                 or cell.col_span != cell.end_col_offset_idx - ci))
        tables.append(Table(rows, data.num_cols))
    return tables


def header_columns(row):
    found = {key: [c for c in row if normalized(c.text) == key] for key in HEADERS}
    if all(found.values()):
        if any(len(cells) != 1 or cells[0].columns != 1 or cells[0].rows != 1
               or cells[0].ambiguous for cells in found.values()):
            return False
        columns = [found[key][0].column for key in HEADERS]
        return columns if len(set(columns)) == 3 else False
    return None


def filtered_rows(tables, filename) -> list[AppliedRow]:
    candidates = []
    problems = []
    selected = []
    for ti, table in enumerate(tables, 1):
        headers = [(ri, header_columns(row)) for ri, row in enumerate(table.rows)
                   if header_columns(row) is not None]
        if headers:
            candidates.append((ti, table, headers))
    if not candidates:
        raise InterviewValidationError(f'{filename}: no se identificó una tabla con los encabezados Aplicada, Pregunta y Transcripción. Conserva sus filas y columnas al convertir.')
    # PDF page tables may each repeat the same header; every candidate is validated.
    for ti, table, headers in candidates:
        start, columns = headers[0]
        if columns is False:
            problems.append(f'tabla {ti}, fila {start + 1}: encabezados ambiguos; separa Aplicada, Pregunta y Transcripción en columnas únicas.')
            continue
        for ri, row in enumerate(table.rows):
            location = f'tabla {ti}, fila {ri + 1}'
            if ri < start:
                if any(c.text.strip() for c in row):
                    problems.append(f'{location}: contenido antes del encabezado; estructura ambigua.')
                continue
            header = header_columns(row)
            if header is not None:
                if header != columns:
                    problems.append(f'{location}: encabezados ambiguos o columnas inconsistentes.')
                continue
            single = {c.column: c for c in row if c.columns == 1}
            mark = single.get(columns[0])
            # Section titles may span Pregunta and Transcripción, but never carry a mark.
            titles = [c for c in row if c.text.strip()]
            section_title = (len(titles) == 1 and is_section_title(titles[0].text)
                             and titles[0].column == columns[1]
                             and titles[0].columns in (1, 2)
                             and (mark is not None and not mark.text.strip()))
            occupied = [col for c in row for col in range(c.column, c.column + c.columns)]
            valid_grid = (len(occupied) == len(set(occupied))
                          and sorted(occupied) == list(range(table.columns))
                          and all(c.rows == 1 and not c.ambiguous for c in row))
            if section_title and valid_grid:
                continue
            question = single.get(columns[1])
            transcription = single.get(columns[2])
            identifier = re.match(r'([\w]+(?:[.-][\w]+)*)(?:[.\s:)]|$)', question.text.strip()) if question else None
            if identifier:
                location += f' ({identifier.group(1)})'
            if (not valid_grid or any(c.columns != 1 for c in row)
                    or any(col not in single for col in columns)):
                problems.append(f'{location}: estructura ambigua; no se pueden asociar las celdas con seguridad. Separa las columnas y elimina celdas combinadas de las preguntas.')
                continue
            value = mark.text.strip()
            if value not in ('', '1'):
                problems.append(f'{location}: marca inválida en Aplicada; usa únicamente 1 o una celda vacía.')
            if transcription.text.strip() and value != '1':
                problems.append(f'{location}: transcripción sin 1; falta la marca en Aplicada.')
            if value == '1':
                if not question.text.strip():
                    problems.append(f'{location}: 1 sin pregunta; completa Pregunta.')
                if not transcription.text.strip():
                    problems.append(f'{location}: 1 sin transcripción; completa Transcripción.')
                if question.text.strip() and transcription.text.strip():
                    selected.append(AppliedRow(
                        fila_ref=f'tabla_{ti}_fila_{ri + 1}',
                        pregunta=question.text, transcripcion=transcription.text,
                    ))
    if not selected:
        problems.append('no hay filas marcadas con 1 que tengan pregunta y transcripción completas.')
    if problems:
        raise InterviewValidationError(f'{filename}: corrige la tabla de entrevista:\n' + '\n'.join(f'- {problem}' for problem in problems))
    return selected


def rows_markdown(rows: list[AppliedRow]) -> str:
    # Render from structured rows; never parse this Markdown back into evidence.
    return '\n\n'.join(
        f'## Fila aplicada {i}\n\n### Pregunta\n{row["pregunta"]}\n\n### Transcripción\n{row["transcripcion"]}'
        for i, row in enumerate(rows, 1)
    ) + '\n'


def filtered_markdown(tables, filename):
    return rows_markdown(filtered_rows(tables, filename))


def interview_rows(path) -> list[AppliedRow]:
    path = Path(path)
    readers = {'.docx': read_docx, '.doc': read_doc, '.pdf': read_pdf}
    try:
        if path.suffix.lower() not in readers:
            raise InterviewValidationError(f'{path.name}: formato de entrevista no admitido.')
        tables = readers[path.suffix.lower()](path)
        candidates = [(ti, table) for ti, table in enumerate(tables, 1)
                      if any(header_columns(row) is not None for row in table.rows)]
        if path.suffix.lower() != '.pdf' and len(candidates) > 1:
            raise InterviewValidationError(f'{path.name}: estructura ambigua; hay varias tablas de entrevista con los mismos encabezados. Unifica la entrevista en una tabla.')
        if path.suffix.lower() == '.pdf' and candidates:
            widths = {table.columns for _, table in candidates}
            first_interview_table = candidates[0][0]
            for ti, table in enumerate(tables, 1):
                if (not any(header_columns(row) is not None for row in table.rows)
                        and (table.columns in widths or ti > first_interview_table)
                        and any(c.text.strip() for row in table.rows for c in row)):
                    raise InterviewValidationError(f'{path.name}: tabla {ti}, fila 1: posible continuación PDF sin encabezados; no se pueden asociar las columnas con seguridad. Repite Aplicada, Pregunta y Transcripción en cada página o usa DOCX.')
    except InterviewValidationError:
        raise
    except Exception:
        raise InterviewValidationError(f'{path.name}: no se pudo reconstruir la tabla {path.suffix.upper()}; no es posible asociar sus celdas con seguridad. Revisa el archivo o guárdalo como DOCX con Aplicada, Pregunta y Transcripción.') from None
    return filtered_rows(tables, path.name)


def interview_markdown(path):
    return rows_markdown(interview_rows(path))
