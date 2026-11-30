"""Single source for code labels, definitions and Python-only macrocategories."""
import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, create_model
from app.workflow.pydantic_models import FilaCodificacion, MatrizVaciadoRaw

COLUMNS = ('codigo', 'definicion', 'macrocategoria')


def default_catalog():
    return json.loads(Path(__file__).with_name('default_codebook.json').read_text(encoding='utf-8'))


def template_bytes():
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(default_catalog())
    return output.getvalue().encode('utf-8-sig')


class CatalogError(ValueError):
    def __init__(self, errors):
        self.errors = errors
        super().__init__('El libro de códigos contiene errores.')


def parse_catalog(content):
    errors = []
    def issue(row, column, message):
        errors.append(dict(row=row, column=column, message=message))
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise CatalogError([dict(row=1, column=None, message='Guarda el CSV en UTF-8.')]) from None
    # Pick from the actual header, independently of quoted multiline definitions.
    header_line = text.splitlines()[0] if text.splitlines() else ''
    delimiter = ';' if len(next(csv.reader([header_line], delimiter=';'), [])) > len(next(csv.reader([header_line]), [])) else ','
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
    try:
        headers = [h.strip() for h in next(reader, [])]
        seen = set()
        for header in headers:
            key = header.casefold()
            if key in seen:
                issue(1, header, 'Encabezado duplicado.')
            seen.add(key)
        for column in COLUMNS:
            if column not in headers:
                issue(1, column, 'Falta la columna obligatoria.')
        if errors:
            raise CatalogError(errors)
        indexes = [headers.index(column) for column in COLUMNS]
        catalog, codes = [], set()
        while True:
            row_number = reader.line_num + 1
            values = next(reader, None)
            if values is None:
                break
            if not any(v.strip() for v in values):
                continue
            row = {column: values[index].strip() if index < len(values) else '' for column, index in zip(COLUMNS, indexes)}
            for column, value in row.items():
                if not value:
                    issue(row_number, column, 'Completa este campo.')
            key = row['codigo'].casefold()
            if key and key in codes:
                issue(row_number, 'codigo', 'Código duplicado (sin distinguir mayúsculas ni espacios exteriores).')
            codes.add(key)
            catalog.append(row)
        if not catalog:
            issue(2, 'codigo', 'El archivo no contiene códigos.')
    except csv.Error as error:
        issue(reader.line_num, None, 'CSV inválido: ' + str(error))
    if errors:
        raise CatalogError(errors)
    return catalog


def describe(catalog):
    return dict(codes=len(catalog), macrocategories=len({r['macrocategoria'] for r in catalog}))


def effective_book(project):
    if project.codebook_mode == 'custom':
        if not project.codebook_catalog:
            raise ValueError('Carga un libro de códigos válido o selecciona el predeterminado.')
        return dict(catalog=project.codebook_catalog, source='custom', name=project.codebook_name, hash=project.codebook_hash)
    return dict(catalog=default_catalog(), source='default', name='Libro predeterminado', hash=hashlib.sha256(template_bytes()).hexdigest())


def project_book(project):
    custom = project.codebook_catalog
    return dict(mode=project.codebook_mode, ready=project.codebook_mode == 'default' or bool(custom),
                custom=None if not custom else dict(catalog=custom, name=project.codebook_name, hash=project.codebook_hash, **describe(custom)),
                default=dict(catalog=default_catalog(), name='Libro predeterminado', **describe(default_catalog())))


def prompt_book(catalog):
    return '\n'.join(f"{row['codigo']}: {row['definicion']}" for row in catalog)


def coding_schema(catalog):
    labels = tuple(row['codigo'] for row in catalog) + ('',)
    row = create_model('FilaCatalogo', __base__=FilaCodificacion, codigo=(Literal[labels], ...))
    return create_model('MatrizCatalogo', __base__=MatrizVaciadoRaw, filas=(list[row], Field(min_length=1)))


def validate_rows(rows, catalog, block=None):
    labels = {row['codigo'] for row in catalog}
    for index, row in enumerate(rows, 1):
        if row.get('tipo') == 'sondeo':
            valid = row.get('codigo') == ''
        else:
            valid = row.get('tipo') == 'evaluada' and row.get('codigo') in labels
        if not valid:
            raise ValueError(f"Error de integridad en fila {index}: código {row.get('codigo')!r} no permitido para {row.get('tipo')!r}. Usa una etiqueta exacta del libro; sondeos deben quedar vacíos.")
    if block is not None:
        expected = [(item['id'], kind) for key, kind in [('evaluadas', 'evaluada'), ('sondeos', 'sondeo')] for item in block.get(key, [])]
        if [(row.get('id'), row.get('tipo')) for row in rows] != expected:
            raise ValueError('Conserva exactamente los IDs, tipos, cantidad y orden de preguntas del bloque.')
