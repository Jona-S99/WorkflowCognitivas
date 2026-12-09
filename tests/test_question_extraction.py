import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from langgraph.runtime import Runtime

from app.inference import InferenceError
from app.workflow.interview_table import filtered_rows, interview_rows
from app.workflow.question_extraction import (
    ReferenciaExtraccion, extract_questions, leading_id, parse_guide,
)
from test_interview_table import HEADER, docx, table


GUIDE = 'evaluadas;sondeos\nP1;S1,S2\nP2;S3\n'


def row(ref, question, transcript='E: ¿Cómo?\nP: Así | sin cambios.\tFin.'):
    return dict(fila_ref=ref, pregunta=question, transcripcion=transcript)


def reference(ref, pauta_ref, estado='asociada'):
    return ReferenciaExtraccion(fila_ref=ref, pauta_ref=pauta_ref, estado=estado)


class ExtractionTests(unittest.TestCase):
    def test_structured_rows_keep_source_coordinates_and_verbatim_cells(self):
        question = ' S1. ¿Por qué?\n### Transcripción\ncontenido de pregunta '
        transcript = ' Texto\n## Fila aplicada 88\n\t| con formato '
        rows = filtered_rows([table([HEADER, ['', 'P1. Omitida', ''],
                                          ['1', question, transcript]])], 'test.docx')
        self.assertEqual(rows, [row('tabla_1_fila_3', question, transcript)])

    def test_python_preserves_guide_order_repeated_occurrences_and_independent_probe(self):
        source = [row('r1', 'S3. Sondeo sin evaluada'), row('r2', 'S1. Sondeo'),
                  row('r3', 'P1. Primera'), row('r4', 'P1. Repetida', 'Otra interacción'),
                  row('r5', 'X99. Fuera de pauta')]
        resolver = Mock(side_effect=AssertionError('No debe llamar al modelo'))
        blocks, stats = extract_questions(GUIDE, source, resolver)
        first, second = blocks['grupos']
        self.assertEqual([r['id'] for r in first['evaluadas']], ['P1', 'P1'])
        self.assertEqual(first['evaluadas'][0]['pregunta_evaluada'], source[2]['pregunta'])
        self.assertEqual(first['evaluadas'][1]['interaccion_textual'], 'Otra interacción')
        self.assertEqual([r['id'] for r in first['sondeos']], ['S1'])
        self.assertEqual(second['evaluadas'], [])
        self.assertEqual(second['sondeos'][0]['id'], 'S3')
        self.assertEqual(stats['resueltas_python'], 4)
        self.assertEqual(stats['referencias_fuera_pauta'], ['r5'])
        self.assertEqual(stats['consultas_llm'], 0)
        resolver.assert_not_called()

    def test_id_boundaries_escapes_and_mentions(self):
        valid = {'P1', 'P10', 'EC_y29_10b_1', 'a.b-2'}
        for question, expected in [('P10. Texto con P1', 'P10'),
                                   ('**P1**: Texto', 'P1'),
                                   ('(P1) Texto', 'P1'),
                                   ('EC\\_y29\\_10b\\_1. Texto', 'EC_y29_10b_1'),
                                   ('a.b-2: Texto', 'a.b-2'),
                                   ('¿Por qué mencionó P1?', None),
                                   ('Explique: ¿cómo interpretó P1?', None),
                                   ('1. ¿Cómo interpretó P1?', None),
                                   ('Explique la pregunta P1', None)]:
            with self.subTest(question=question):
                self.assertEqual(leading_id(question, valid), expected)

    def test_fallback_only_sends_ambiguous_question_and_reconstructs_original(self):
        source = [row('r1', 'P1. Primera', 'EVIDENCIA_RESUELTA'),
                  row('r2', '¿Cómo interpretó esa expresión?', 'EVIDENCIA_AMBIGUA')]
        resolver = Mock(return_value=reference('r2', 'pauta_2'))
        blocks, stats = extract_questions(GUIDE, source, resolver)
        prompt = resolver.call_args.args[0]
        self.assertNotIn('EVIDENCIA_RESUELTA', prompt)
        self.assertNotIn('EVIDENCIA_AMBIGUA', prompt)
        self.assertNotIn('P1. Primera', prompt)
        payload = json.loads(prompt.split('\n', 1)[1])
        self.assertEqual(payload['fila'], dict(fila_ref='r2', pregunta=source[1]['pregunta']))
        self.assertEqual(payload['vecinos_identificados'], {'anterior': dict(
            pauta_ref='pauta_1', id='P1', grupo=1, tipo='evaluadas')})
        probe = blocks['grupos'][0]['sondeos'][0]
        self.assertEqual(probe['interaccion_textual'], 'EVIDENCIA_AMBIGUA')
        self.assertEqual(probe['pregunta_sondeo'], source[1]['pregunta'])
        self.assertEqual(stats['consultas_llm'], 1)

    def test_each_fallback_is_scoped_to_one_row(self):
        source = [row('r1', '¿Primera sin ID?'), row('r2', '¿Segunda sin ID?')]
        resolver = Mock(side_effect=[reference('r1', 'pauta_1'), reference('r2', 'pauta_2')])
        blocks, _ = extract_questions(GUIDE, source, resolver)
        self.assertEqual(len(blocks['grupos'][0]['evaluadas']), 1)
        self.assertNotIn('¿Segunda sin ID?', resolver.call_args_list[0].args[0])
        self.assertNotIn('¿Primera sin ID?', resolver.call_args_list[1].args[0])

    def test_untrusted_references_inconsistency_and_ambiguity_fail_closed(self):
        for result in [reference('inventada', 'pauta_1'), reference('r1', 'inventada'),
                       reference('r1', None), reference('r1', None, 'ambigua'),
                       reference('r1', 'pauta_1', 'fuera_pauta')]:
            with self.subTest(result=result), self.assertRaises(InferenceError):
                extract_questions(GUIDE, [row('r1', '¿Pregunta sin ID?')], Mock(return_value=result))

    def test_shared_probes_preserve_all_groups_order_and_source_occurrences(self):
        guide = 'evaluadas;sondeos\nP1;S2,S1\nP2;S1,S2\nP3;S3\n'
        source = [row('r1', 'S1. Sondeo', ' Primera interacción\n'),
                  row('r2', 'S2. Otro sondeo'), row('r3', 'P1. Evaluada'),
                  row('r4', 'S1. Repetido', '\tSegunda interacción | completa ')]
        resolver = Mock(side_effect=AssertionError('Sondeos compartidos no requieren modelo'))
        blocks, stats = extract_questions(guide, source, resolver)
        first, second = blocks['grupos']
        self.assertEqual([item['id'] for item in first['evaluadas']], ['P1'])
        self.assertEqual(second['evaluadas'], [])
        self.assertEqual([item['id'] for item in first['sondeos']], ['S2', 'S1', 'S1'])
        self.assertEqual([item['id'] for item in second['sondeos']], ['S1', 'S1', 'S2'])
        for group in blocks['grupos']:
            probes = [item for item in group['sondeos'] if item['id'] == 'S1']
            self.assertEqual([(item['pregunta_sondeo'], item['interaccion_textual']) for item in probes],
                             [(source[i]['pregunta'], source[i]['transcripcion']) for i in (0, 3)])
        self.assertEqual(stats['resueltas_python'], len(source))
        self.assertEqual(stats['consultas_llm'], 0)
        self.assertEqual(stats['grupos'], 2)
        resolver.assert_not_called()

    def test_folio_row_31_shared_s1_2_is_resolved_without_model(self):
        guide = 'evaluadas;sondeos\nebs_a1;s1_2\nebs_a1_a;s1_2\nebs_a8;s1_2\n'
        source = [row('tabla_2_fila_31', 's1_2. Interpretación de las categorías', 'E: ¿Por qué?\nP: Así.')]
        resolver = Mock(side_effect=AssertionError('No debe desambiguar s1_2'))
        blocks, stats = extract_questions(guide, source, resolver)
        self.assertEqual(len(blocks['grupos']), 3)
        for group in blocks['grupos']:
            self.assertEqual(group['sondeos'], [dict(id='s1_2',
                pregunta_sondeo=source[0]['pregunta'], interaccion_textual=source[0]['transcripcion'])])
        self.assertEqual(stats['resueltas_python'], 1)
        resolver.assert_not_called()

    def test_fallback_identifies_shared_probe_and_reports_all_neighbor_groups(self):
        guide = 'evaluadas;sondeos\nP1;S1,S2\nP2;S1,S2\n'
        source = [row('r1', 'S1. Sondeo compartido', 'EVIDENCIA_VECINO'),
                  row('r2', '¿Cómo interpretó esa expresión?', 'EVIDENCIA_SIN_ID')]
        resolver = Mock(return_value=reference('r2', 'pauta_6'))
        blocks, stats = extract_questions(guide, source, resolver)
        payload = json.loads(resolver.call_args.args[0].split('\n', 1)[1])
        self.assertEqual(payload['vecinos_identificados']['anterior'], [
            dict(pauta_ref='pauta_2', id='S1', grupo=1, tipo='sondeos'),
            dict(pauta_ref='pauta_5', id='S1', grupo=2, tipo='sondeos'),
        ])
        for group in blocks['grupos']:
            self.assertEqual([item['id'] for item in group['sondeos']], ['S1', 'S2'])
            self.assertEqual(group['sondeos'][1]['interaccion_textual'], source[1]['transcripcion'])
        self.assertNotIn('EVIDENCIA_', resolver.call_args.args[0])
        self.assertEqual(stats['resueltas_python'], 1)
        self.assertEqual(stats['consultas_llm'], 1)
        resolver.assert_called_once()

    def test_duplicate_evaluated_guide_id_needs_reference_disambiguation(self):
        guide = 'evaluadas;sondeos\nP1;S1\nP1;S2\n'
        resolver = Mock(return_value=reference('r1', 'pauta_3'))
        blocks, _ = extract_questions(guide, [row('r1', 'P1. Evaluada')], resolver)
        payload = json.loads(resolver.call_args.args[0].split('\n', 1)[1])
        self.assertEqual([i['pauta_ref'] for i in payload['candidatos']], ['pauta_1', 'pauta_3'])
        self.assertEqual(blocks['grupos'], [{'evaluadas': [{
            'id': 'P1', 'pregunta_evaluada': 'P1. Evaluada',
            'interaccion_textual': row('r1', '')['transcripcion'],
        }], 'sondeos': []}])
        with self.assertRaises(InferenceError):
            extract_questions(guide, [row('r1', 'P1. Evaluada')],
                              Mock(return_value=reference('r1', 'pauta_2')))

    def test_duplicate_probe_within_group_or_mixed_type_remains_ambiguous(self):
        for guide in ['evaluadas;sondeos\nP1;S1,S1\n',
                      'evaluadas;sondeos\nS1;S1\n']:
            with self.subTest(guide=guide):
                resolver = Mock(return_value=reference('r1', None, 'ambigua'))
                with self.assertRaisesRegex(InferenceError, 'no se pudo asociar r1'):
                    extract_questions(guide, [row('r1', 'S1. Pregunta')], resolver)
                resolver.assert_called_once()

    def test_explicit_model_exclusion_is_counted(self):
        resolver = Mock(return_value=reference('r2', None, 'fuera_pauta'))
        _, stats = extract_questions(GUIDE, [row('r1', 'P1. Una'), row('r2', '¿Otra?')], resolver)
        self.assertEqual(stats['referencias_fuera_pauta'], ['r2'])

    def test_empty_invalid_or_unmatched_inputs_do_not_produce_empty_blocks(self):
        for source in [[], [row('r1', 'X1. Fuera')],
                       [row('r1', 'P1'), row('r1', 'S1')], [row('r1', 'P1', '')]]:
            with self.subTest(source=source), self.assertRaises(InferenceError):
                extract_questions(GUIDE, source, Mock())
        for guide in ['', 'P1', 'evaluadas;sondeos\nP1',
                      'evaluadas;sondeos\nP1;S1;extra',
                      'item;tipo_pregunta\nP1;Desconocida',
                      'evaluadas;sondeos\n"P1;S1']:
            with self.subTest(guide=guide), self.assertRaises(InferenceError):
                parse_guide(guide)

    def test_grouped_and_flat_csv_formats(self):
        grouped = parse_guide('\ufeffevaluadas;sondeos\nP1,P2;S1,S2\nP3;S3')
        flat = parse_guide('item;tipo_pregunta\nP1;Evaluada\nP2;Evaluada\nS1;Sondeo\nS2;Sondeo\nP3;Evaluada\nS3;Sondeo')
        self.assertEqual(grouped, flat)
        self.assertEqual(len(parse_guide('evaluadas,sondeos\nP1,"S1,S2"')), 3)
        self.assertEqual(parse_guide('evaluadas;sondeos\n;S1')[0].tipo, 'sondeos')

    def test_graph_uses_structured_conversion_and_limits_extractor_input(self):
        from app.workflow.agentic_workflow import (
            convertir_documentos_markdown, extractor_preguntas, workflow_app,
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'interview.docx'
            docx(source, [HEADER, ['1', 'P1. Una', 'E: Hola\nP: Bien']])
            converted = convertir_documentos_markdown(dict(document_path=str(source), markdown_dir=directory))
            self.assertEqual(converted['filas_aplicadas'][0]['fila_ref'], 'tabla_2_fila_2')
            with patch('app.workflow.agentic_workflow.generate_structured') as llm, patch('app.api.runtime.append_workflow_log'):
                result = extractor_preguntas(dict(csv_text=GUIDE, **converted), Runtime(context=None))
            llm.assert_not_called()
            self.assertEqual(result['extraccion_resumen']['resueltas_python'], 1)
        schema = workflow_app.builder.nodes['extractor_preguntas'].input_schema
        self.assertEqual(set(schema.__annotations__), {'csv_text', 'filas_aplicadas'})

    def test_real_fixture_only_falls_back_for_the_row_without_id(self):
        path = Path('test-files/Folio 01.docx')
        if not path.exists():
            self.skipTest('Folio 01.docx no está disponible')
        source = interview_rows(path)
        guide = Path('test-files/pauta_casen_app.csv').read_text()
        items = parse_guide(guide)
        final_probe = next(i for i in items if i.id == 'EC_final' and i.tipo == 'sondeos')
        resolver = Mock(side_effect=lambda prompt: reference(
            json.loads(prompt.split('\n', 1)[1])['fila']['fila_ref'], final_probe.pauta_ref))
        blocks, stats = extract_questions(guide, source, resolver)
        self.assertEqual(stats['filas_aplicadas'], 38)
        self.assertEqual(stats['consultas_llm'], 1)
        actual = [(i.get('pregunta_evaluada', i.get('pregunta_sondeo')), i['interaccion_textual'])
                  for group in blocks['grupos'] for kind in ('evaluadas', 'sondeos') for i in group[kind]]
        for question, transcript in actual:
            self.assertIn((question, transcript), [(r['pregunta'], r['transcripcion']) for r in source])


if __name__ == '__main__':
    unittest.main()
