import contextlib
import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.workflow.interview_table import (
    Cell, Table, W, InterviewValidationError, filtered_markdown,
    interview_markdown, read_docx, read_pdf,
)
from app.workflow.convert_docling import convertir_documento
from app.inference import InferenceConfig, ServerSettings, resolve_context, public_error


def table(rows):
    return Table([[Cell(text, ri, ci) for ci, text in enumerate(row)]
                  for ri, row in enumerate(rows)], 3)


HEADER = ['Aplicada', 'Pregunta', 'Transcripción']


def docx(path, rows, metadata=True):
    root = ET.Element(W + 'document')
    body = ET.SubElement(root, W + 'body')
    for contents in ([[['Folio', '01']]] if metadata else []) + [rows]:
        t = ET.SubElement(body, W + 'tbl')
        grid = ET.SubElement(t, W + 'tblGrid')
        for _ in contents[0]:
            ET.SubElement(grid, W + 'gridCol')
        for values in contents:
            row = ET.SubElement(t, W + 'tr')
            for value in values:
                c = ET.SubElement(row, W + 'tc')
                for line in value.split('\n'):
                    p = ET.SubElement(c, W + 'p')
                    ET.SubElement(ET.SubElement(p, W + 'r'), W + 't').text = line
    with ZipFile(path, 'w') as archive:
        archive.writestr('word/document.xml', ET.tostring(root))


class TableTests(unittest.TestCase):
    def test_all_errors_are_aggregated_with_positions_and_ids(self):
        rows = [HEADER, ['', 'P1. Una', 'respuesta'],
                ['x', 'P2. Dos', ''], ['1', '', ''], ['1', 'P4. Cuatro', '']]
        with self.assertRaises(InterviewValidationError) as raised:
            filtered_markdown([table(rows)], 'invalida.docx')
        message = public_error(raised.exception)
        for expected in ['invalida.docx', 'fila 2 (P1)', 'falta la marca',
                         'fila 3 (P2)', 'marca inválida', 'fila 4',
                         '1 sin pregunta', '1 sin transcripción', 'fila 5 (P4)',
                         'no hay filas marcadas']:
            self.assertIn(expected, message)

    def test_no_table_no_marks_and_duplicate_headers(self):
        for tables, message in [([], 'no se identificó'),
                                ([table([HEADER, ['', 'P1', '']])], 'no hay filas'),
                                ([table([HEADER + ['Aplicada']])], 'encabezados ambiguos')]:
            with self.subTest(message=message), self.assertRaisesRegex(InterviewValidationError, message):
                filtered_markdown(tables, 'test.pdf')

    def test_preserves_complete_text_order_and_independent_probe(self):
        question = 'EC_p1_s1. ¿Por qué?\nSondeo | adicional'
        interaction = 'E: ¿Cómo?\nP: Así.\nE: ¿Algo más?\nP: Sí.\tFin.'
        rows = [HEADER, ['', 'P1. Evaluada omitida', ''],
                [' 1 ', question, interaction], ['1', 'P2. Segunda', 'Otra respuesta']]
        md = filtered_markdown([table(rows)], 'valid.docx')
        self.assertIn(question, md)
        self.assertIn(interaction, md)
        self.assertNotIn('Evaluada omitida', md)
        self.assertLess(md.index(question), md.index('P2. Segunda'))

    def test_ambiguous_cells_and_marked_module_are_rejected(self):
        for ambiguous in [Cell('texto', 1, 1, columns=2),
                          Cell('texto', 1, 1, rows=2),
                          Cell('texto', 1, 1, ambiguous=True)]:
            t = table([HEADER, ['1', 'P1', 'respuesta']])
            t.rows[1][1] = ambiguous
            with self.assertRaisesRegex(InterviewValidationError, 'fila 2.*estructura ambigua'):
                filtered_markdown([t], 'bad.pdf')
        t = table([HEADER, ['1', 'MÓDULO H', '']])
        with self.assertRaisesRegex(InterviewValidationError, '1 sin transcripción'):
            filtered_markdown([t], 'bad.docx')

    def test_repeated_header_and_module_span(self):
        t = table([HEADER, ['', '', ''], ['1', 'P1', 'Texto'], HEADER])
        t.rows[1] = [Cell('', 1, 0), Cell('MÓDULO H', 1, 1, columns=2)]
        md = filtered_markdown([t], 'test.pdf')
        self.assertNotIn('MÓDULO', md)
        self.assertEqual(md.count('## Fila aplicada'), 1)

    def test_section_titles_accept_case_accents_plural_and_spacing(self):
        titles = [
            'SECCIÓN B. INTRODUCCIÓN', 'Sección C. Caracterización',
            'sección D: EBS', 'SECCION E — OCDE', 'SECCIONES F Y G',
            'Secciones F y G', 'secciones', 'secciones: cierre',
            'MÓDULO H', 'MÓDULOS H E I', 'módulo', 'módulos: cierre',
            'Modulo H', 'modulos H e I', '\n  SeCcIo\u0301N\tD. EBS  ',
            'OBSERVACIONES FINALES', ' Observaciones\n\tfinales ',
        ]
        for title in titles:
            for span in (1, 2):
                with self.subTest(title=title, span=span):
                    t = table([HEADER, ['', title, ''], ['1', 'P1', 'Respuesta']])
                    if span == 2:
                        t.rows[1] = [Cell('', 1, 0), Cell(title, 1, 1, columns=2)]
                    md = filtered_markdown([t], 'test.docx')
                    self.assertNotIn(title.strip(), md)
                    self.assertEqual(md.count('## Fila aplicada'), 1)
                    self.assertIn('Respuesta', md)

    def test_section_titles_do_not_bypass_row_validation(self):
        for title in ['SECCIÓN B', 'MÓDULOS H E I', 'Observaciones finales']:
            with self.subTest(title=title, problem='marked'):
                t = table([HEADER, ['1', title, '']])
                with self.assertRaisesRegex(InterviewValidationError, '1 sin transcripción'):
                    filtered_markdown([t], 'test.docx')
            with self.subTest(title=title, problem='unmarked transcription'):
                t = table([HEADER, ['', title, 'Respuesta']])
                with self.assertRaisesRegex(InterviewValidationError, 'transcripción sin 1'):
                    filtered_markdown([t], 'test.docx')
            for props in [dict(ambiguous=True), dict(rows=2)]:
                with self.subTest(title=title, problem=props):
                    t = table([HEADER, ['', '', ''], ['1', 'P1', 'Respuesta']])
                    t.rows[1] = [Cell('', 1, 0), Cell(title, 1, 1, columns=2, **props)]
                    with self.assertRaisesRegex(InterviewValidationError, 'fila 2.*estructura ambigua'):
                        filtered_markdown([t], 'test.docx')
        for title in ['Seccionamiento', 'Moduloterapia', 'Módulos_extra', 'P1. Sección B']:
            with self.subTest(title=title, problem='not a section title'):
                t = table([HEADER, ['', '', ''], ['1', 'P1', 'Respuesta']])
                t.rows[1] = [Cell('', 1, 0), Cell(title, 1, 1, columns=2)]
                with self.assertRaisesRegex(InterviewValidationError, 'fila 2.*estructura ambigua'):
                    filtered_markdown([t], 'test.docx')

    def test_docx_locates_second_table_and_keeps_original(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'interview.docx'
            docx(source, [HEADER, ['1', 'P1. Una', 'E: Hola\nP: Bien'], ['', 'P2. No', '']])
            original = source.read_bytes()
            md = convertir_documento(str(source), str(Path(directory) / 'markdown'))
            self.assertIn('E: Hola\nP: Bien', md)
            self.assertNotIn('Folio', md)
            self.assertNotIn('P2', md)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual((Path(directory) / 'markdown/interview.md').read_text(), md)

    def test_folio_01_every_marked_cell_is_preserved(self):
        path = Path('test-files/Folio 01.docx')
        if not path.exists():
            self.skipTest('Folio 01.docx no está disponible en este checkout')
        before = hashlib.sha256(path.read_bytes()).digest()
        tables = read_docx(path)
        md = interview_markdown(path)
        selected = [row for row in tables[1].rows if row[0].text.strip() == '1']
        self.assertEqual(len(selected), 38)
        cursor = 0
        for row in selected:
            question, transcript = row[1].text, row[2].text
            cursor = md.index(question, cursor) + len(question)
            cursor = md.index(transcript, cursor) + len(transcript)
        for row in tables[1].rows[1:]:
            if not row[0].text.strip():
                for cell in row[1:]:
                    if cell.text.strip():
                        self.assertNotIn(cell.text, md)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)

    def test_invalid_docx_never_writes_markdown_or_calls_extractor(self):
        from app.workflow.agentic_workflow import workflow_app
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'bad.docx'
            docx(source, [HEADER, ['', 'P1. Una', 'respuesta']])
            with patch('app.workflow.agentic_workflow.generate_structured') as extractor:
                with self.assertRaisesRegex(InterviewValidationError, 'fila 2'):
                    workflow_app.invoke({'document_path': str(source), 'markdown_dir': directory})
            extractor.assert_not_called()
            self.assertFalse((Path(directory) / 'bad.md').exists())

    def test_pdf_structured_conversion_and_ambiguous_layout(self):
        from docling_core.types.doc import TableData, TableCell
        def converted(rows):
            cells = [TableCell(text=text, start_row_offset_idx=ri, end_row_offset_idx=ri+1,
                               start_col_offset_idx=ci, end_col_offset_idx=ci+1)
                     for ri, row in enumerate(rows) for ci, text in enumerate(row)]
            return SimpleNamespace(status='success', document=SimpleNamespace(tables=[
                SimpleNamespace(data=TableData(num_rows=len(rows), num_cols=3, table_cells=cells))]))
        result = converted([HEADER, ['1', 'P1. Una', 'E: Hola\nP: Respuesta']])
        with patch('docling.document_converter.DocumentConverter') as converter:
            converter.return_value.convert.return_value = result
            md = interview_markdown('test.pdf')
            self.assertIn('E: Hola\nP: Respuesta', md)
            result.document.tables[0].data.table_cells[-1].start_col_offset_idx = 1
            with self.assertRaisesRegex(InterviewValidationError, 'fila 2.*estructura ambigua'):
                interview_markdown('test.pdf')
            converter.return_value.convert.return_value = SimpleNamespace(status='partial_success')
            with self.assertRaisesRegex(InterviewValidationError, 'conversión PDF incompleta'):
                read_pdf(Path('test.pdf'))

    def test_pdf_unheaded_continuation_fails_explicitly(self):
        with patch('app.workflow.interview_table.read_pdf', return_value=[
                table([HEADER, ['1', 'P1', 'Respuesta']]), table([['1', 'P2', 'Otra']])]):
            with self.assertRaisesRegex(InterviewValidationError, 'continuación PDF sin encabezados'):
                interview_markdown('pages.pdf')

    def test_doc_conversion_failures_are_actionable(self):
        with patch('app.workflow.interview_table.shutil.which', return_value=None):
            with self.assertRaisesRegex(InterviewValidationError, 'bad.doc.*instala LibreOffice'):
                interview_markdown('bad.doc')
        with patch('app.workflow.interview_table.subprocess.run', side_effect=subprocess.CalledProcessError(1, 'convert', stderr='internal')):
            with self.assertRaisesRegex(InterviewValidationError, 'bad.doc.*no se pudo reconstruir'):
                interview_markdown('bad.doc')

    @unittest.skipUnless(shutil.which('textutil'), 'Requires macOS textutil')
    def test_real_doc_round_trip_preserves_table(self):
        # textutil needs a complete OOXML package, so use python-docx for this fixture.
        from docx import Document
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'sample.docx'
            document = Document()
            t = document.add_table(rows=3, cols=3)
            for cells, values in zip(t.rows, [HEADER, ['1', 'P1. Una', 'E: Hola\nP: Bien'], ['', 'P2. No', '']]):
                for cell, value in zip(cells.cells, values):
                    cell.text = value
            document.save(source)
            legacy = source.with_suffix('.doc')
            subprocess.run(['textutil', '-convert', 'doc', '-output', str(legacy), str(source)], check=True, capture_output=True)
            before = legacy.read_bytes()
            md = interview_markdown(legacy)
            self.assertIn('P1. Una', md)
            self.assertIn('E: Hola\nP: Bien', md)
            self.assertNotIn('P2. No', md)
            self.assertEqual(legacy.read_bytes(), before)

    def test_batch_reports_validation_error_and_continues(self):
        from app.api import runtime
        from app.workflow import agentic_workflow
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            docx(folder / 'bad.docx', [HEADER, ['', 'P1. Una', 'respuesta']])
            docx(folder / 'good.docx', [HEADER, ['1', 'P2. Dos', 'respuesta válida']])
            state = runtime.WORKFLOW_STATE
            previous = dict(state)
            state.update(job_id='filter-test', running=True, logs=[], files=[], summary={})
            seen = []
            def invoke(input, **kwargs):
                md = convertir_documento(input['document_path'], str(folder / 'md'))
                seen.append(md)  # represents the extractor boundary, after validation
                return {'md_text': md}
            try:
                with patch('app.api.runtime.persist_workflow_state'), patch('app.api.runtime.DOCS_DIR', folder), patch('app.api.runtime.test_inference', return_value={'success': True}), patch('app.api.runtime.read_latest_csv_text', return_value='csv'), patch('app.api.runtime.list_files', return_value=[{'name': 'bad.docx'}, {'name': 'good.docx'}]), patch.object(agentic_workflow.workflow_app, 'invoke', side_effect=invoke), contextlib.redirect_stdout(io.StringIO()):
                    runtime.run_workflow_job('filter-test', 'estudio', resolve_context(InferenceConfig(), None, ServerSettings()))
                self.assertEqual(state['status'], 'completed_with_errors')
                self.assertEqual([f['status'] for f in state['files']], ['error', 'completed'])
                self.assertIn('bad.docx', state['files'][0]['error'])
                self.assertIn('fila 2 (P1)', state['files'][0]['error'])
                self.assertTrue(any('falta la marca' in entry['message'] for entry in state['logs']))
                self.assertEqual(len(seen), 1)
                self.assertIn('P2. Dos', seen[0])
            finally:
                state.clear()
                state.update(previous)


if __name__ == '__main__':
    unittest.main()
