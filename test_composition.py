"""Восстановление тройных составов и проверка происхождения через полный конвейер."""
import copy
import csv
import json
import tempfile
import unittest

from composition import apply_composition
from pipeline import parse_document
from quality import process_points, validate_point, write_outputs
from test_teacher_requirements import ternary_document


class TernaryCompositionTests(unittest.TestCase):
    def point(self, x=None, y=None):
        return {
            'record_id': 'r', 'dataset_id': 'd', 'source_file': 'source.json',
            'data_block': 4, 'point_number': 1, 'component_ids': ['A', 'B', 'C'],
            'temperature_K': 300., 'pressure_kPa': 100.,
            'x_by_orgnum': dict(x or {}), 'y_by_orgnum': dict(y or {}),
            'origins': {
                f'{field}[{org}]': [f'measured {field}[{org}]']
                for field, values in [('x_by_orgnum', x or {}), ('y_by_orgnum', y or {})]
                for org in values
            },
        }

    def apply(self, point):
        apply_composition(point, [1, 2, 3], {'1': 'A', '2': 'B', '3': 'C'})
        return point

    def test_any_missing_component_in_each_phase(self):
        values = {1: .2, 2: .3, 3: .5}
        for phase in ('x', 'y'):
            for missing in (1, 2, 3):
                with self.subTest(phase=phase, missing=missing):
                    known = {org: value for org, value in values.items() if org != missing}
                    point = self.point(**{phase: known})
                    self.apply(point)
                    key = f'{phase}{missing}'
                    self.assertAlmostEqual(point[key], values[missing])
                    other_keys = [f'{phase}{org}' for org in values if org != missing]
                    self.assertEqual(point['origins'][key], ['derived: 1 - ' + ' - '.join(other_keys)])
                    self.assertEqual(point[f'{phase}_by_orgnum'], known)
                    self.assertEqual(validate_point(point), [])

    def test_each_phase_uses_its_own_components(self):
        point = self.apply(self.point(x={1: .2, 3: .5}, y={2: .1, 3: .3}))
        self.assertAlmostEqual(point['x2'], .3)
        self.assertAlmostEqual(point['y1'], .6)
        self.assertEqual(point['origins']['x2'], ['derived: 1 - x1 - x3'])
        self.assertEqual(point['origins']['y1'], ['derived: 1 - y2 - y3'])

    def test_one_known_fraction_leaves_two_missing(self):
        point = self.apply(self.point(x={1: .2}, y={1: .4, 2: .1}))
        self.assertIsNone(point['x2'])
        self.assertIsNone(point['x3'])
        self.assertAlmostEqual(point['y3'], .5)
        record = process_points([point])['ternary'][0]
        self.assertEqual(record['missing_fields'], ['x2', 'x3'])
        self.assertEqual(record['processing_status'], 'requires_review')

    def test_absent_phase_is_not_copied_from_the_other(self):
        point = self.apply(self.point(x={1: .2, 2: .3}))
        self.assertAlmostEqual(point['x3'], .5)
        self.assertTrue(all(point[f'y{i}'] is None for i in (1, 2, 3)))

    def test_measured_fractions_and_origins_are_not_overwritten(self):
        point = self.point(x={1: .2, 2: .3, 3: .503}, y={1: .1, 2: .2, 3: .7})
        before = copy.deepcopy(point)
        self.apply(point)
        self.assertEqual([point[f'x{i}'] for i in (1, 2, 3)], [.2, .3, .503])
        for field in ('x_by_orgnum', 'y_by_orgnum'):
            self.assertEqual(point[field], before[field])
            for org in before[field]:
                self.assertEqual(point['origins'][f'{field}[{org}]'], before['origins'][f'{field}[{org}]'])
        self.assertEqual(validate_point(point), [])

    def test_zero_and_one_are_valid_known_values(self):
        for known, expected in (({1: 0., 2: 1.}, 0.), ({1: 0., 2: 0.}, 1.)):
            with self.subTest(known=known):
                point = self.apply(self.point(x=known))
                self.assertEqual(point['x3'], expected)
                self.assertEqual(validate_point(point), [])

    def test_unreliable_known_fractions_do_not_produce_a_complement(self):
        for value in (float('nan'), float('inf'), -float('inf'), True, '0.2', -.1, 1.1):
            with self.subTest(value=value):
                point = self.apply(self.point(x={1: value, 2: .3}))
                self.assertIsNone(point['x3'])
                self.assertNotIn('x3', point['origins'])
                self.assertTrue(validate_point(point))
                self.assertEqual(len(process_points([point])['invalid']), 1)

    def test_negative_complement_is_rejected_without_clipping(self):
        point = self.apply(self.point(x={1: .7, 2: .4}))
        self.assertLess(point['x3'], 0)
        self.assertTrue(any(issue['field'] == 'x3' and issue['issue_code'] == 'invalid_composition'
                            for issue in validate_point(point)))
        result = process_points([point])
        self.assertEqual(result['ternary'], [])
        self.assertEqual(len(result['invalid']), 1)

    def test_order_and_original_measurement_sources_survive_csv(self):
        data = ternary_document()
        data['PureOrMixtureData'][0]['NumValues'][0]['VariableValue'].pop()
        before = copy.deepcopy(data)
        point = parse_document(data, 'source.json')[0]
        # Исходный компонент 3 занимает вторую позицию после сортировки ID.
        self.assertEqual([point[f'component_{i}_orgnum'] for i in (1, 2, 3)], [1, 3, 2])
        self.assertAlmostEqual(point['x2'], .1)
        self.assertEqual(point['origins']['x2'], ['derived: 1 - x1 - x3'])
        self.assertEqual(point['origins']['x1'], ['VariableValue 3'])
        self.assertEqual(point['origins']['x3'], ['VariableValue 4'])
        result = process_points([point])
        record = result['ternary'][0]
        self.assertEqual(record['missing_fields'], [])
        self.assertEqual(record['processing_status'], 'usable')
        self.assertEqual(record['value_origin']['x2'], point['origins']['x2'])
        self.assertEqual(data, before)
        with tempfile.TemporaryDirectory() as folder:
            paths = write_outputs(folder, result)
            with paths['ternary_vle'].open(encoding='utf-8-sig', newline='') as stream:
                saved = next(csv.DictReader(stream, delimiter=';'))
            self.assertEqual(json.loads(saved['value_origin'])['x2'], point['origins']['x2'])
            self.assertEqual(json.loads(saved['raw_measurements']), point['raw_measurements'])
            self.assertEqual(saved['record_id'], point['record_id'])
            self.assertAlmostEqual(float(saved['x2']), .1)

    def test_negative_complement_is_logged_and_excluded_from_csv(self):
        data = ternary_document()
        row = data['PureOrMixtureData'][0]['NumValues'][0]
        row['VariableValue'].pop()
        row['VariableValue'][-1]['nVarValue'] = .8
        result = process_points(parse_document(data, 'source.json'))
        self.assertEqual(result['ternary'], [])
        with tempfile.TemporaryDirectory() as folder:
            paths = write_outputs(folder, result)
            with paths['ternary_vle'].open(encoding='utf-8-sig', newline='') as stream:
                self.assertEqual(list(csv.DictReader(stream, delimiter=';')), [])
            with paths['vle_parse_issues'].open(encoding='utf-8-sig', newline='') as stream:
                self.assertTrue(any(row['field'] == 'x2' and row['issue_code'] == 'invalid_composition'
                                    for row in csv.DictReader(stream, delimiter=';')))


if __name__ == '__main__':
    unittest.main()
