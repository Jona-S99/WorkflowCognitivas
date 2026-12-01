"""Validate interview tables and persist only applied rows for extraction."""
from pathlib import Path
from app.workflow.interview_table import AppliedRow, interview_rows, rows_markdown


def listar_documentos(directorio):
    return [str(f.absolute()) for f in Path(directorio).iterdir()
            if f.is_file() and f.suffix.lower() in {'.pdf', '.doc', '.docx'}]


def convertir_entrevistas():
    for path in listar_documentos('app/docs/transcripciones'):
        convertir_documento(path)


def convertir_documento(documento_path: str, markdown_dir: str | None = None) -> str:
    """Validate all rows before writing Markdown; never change the source file."""
    return convertir_documento_estructurado(documento_path, markdown_dir)[0]


def convertir_documento_estructurado(
    documento_path: str, markdown_dir: str | None = None,
) -> tuple[str, list[AppliedRow]]:
    doc_path = Path(documento_path)
    rows = interview_rows(doc_path)
    contenido_md = rows_markdown(rows)
    ruta_destino = Path(markdown_dir or 'app/docs/markdown') / f'{doc_path.stem}.md'
    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    ruta_destino.write_text(contenido_md, encoding='utf-8')
    return contenido_md, rows
