"""Контрольные ситуации проверки качества и форматов итоговых таблиц."""
import copy
import csv
import json
import tempfile
import unittest
from pathlib import Path

from quality import build_quality_report, process_points, summarize, write_outputs


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.point = {
            'record_id': 'r1', 'dataset_id': 'd1', 'source_file': 'journal/source.json',
            'data_block': 4, 'point_number': 1, 'doi': '10.example/article',
            'component_ids': ['A', 'B'], 'mixture_id': 'mixture',
            'temperature_K': 300.0, 'pressure_kPa': 100.0,
            'x1': .4, 'x2': .6, 'y1': .7, 'y2': .3,
            'experiment_mode': 'isothermal', 'phases': ['Liquid', 'Gas'],
            'origins': {'x2': ['derived: 1 - x1'], 'x1': ['VariableValue 1']},
            'raw_measurements': {'properties': [
                {'description': 'Vapor or sublimation pressure, kPa', 'value': 100,
                 'uncertainty': {'nCombExpandUncertValue': .1}}
            ], 'variables': []},
        }

    def process(self, **changes):
        return process_points([dict(copy.deepcopy(self.point), **changes)])

    def test_complete_record_preserves_values_and_input(self):
        before = copy.deepcopy(self.point)
        result = process_points([self.point])
        self.assertEqual(len(result['complete']), 1)
        self.assertEqual(result['complete'][0]['data_type'], 'complete_vle')
        self.assertEqual(result['complete'][0]['value_origin'], before['origins'])
        self.assertEqual(self.point, before)

    def test_two_positions_of_one_substance_are_not_a_binary_mixture(self):
        result = self.process(component_ids=['A', 'A'])
        self.assertEqual(result['complete'], [])
        self.assertEqual(result['incomplete'], [])
        self.assertEqual(len(result['invalid']), 1)
        self.assertIn('invalid_components', {issue['issue_code'] for issue in result['issues']})

    def test_measured_sums_accept_documented_tolerance_without_adjusting(self):
        for x2 in (.595, .603, .605):
            with self.subTest(x2=x2):
                result = self.process(x2=x2)
                self.assertEqual(len(result['complete']), 1)
                self.assertEqual(result['complete'][0]['x2'], x2)

    def test_wrong_sum_rejected_and_absent_from_both_datasets(self):
        result = self.process(x2=.8)
        self.assertEqual(len(result['invalid']), 1)
        self.assertEqual(result['complete'], [])
        self.assertEqual(result['incomplete'], [])
        self.assertIn('invalid_composition', {i['issue_code'] for i in result['issues']})

    def test_invalid_incomplete_point_is_rejected(self):
        result = self.process(pressure_kPa=-1, y1=None, y2=None)
        self.assertEqual(len(result['invalid']), 1)
        self.assertEqual(result['incomplete'], [])
        self.assertEqual(summarize(result)['invalid'], 1)

    def test_mole_fraction_range_is_strict(self):
        result = self.process(x1=-1e-7, x2=1.0000001)
        self.assertEqual(len(result['invalid']), 1)

    def test_numbers_must_be_finite_and_numeric(self):
        for field in ('temperature_K', 'pressure_kPa', 'x1', 'y1'):
            for value in (float('nan'), float('inf'), 'bad', True):
                with self.subTest(field=field, value=value):
                    result = self.process(**{field: value})
                    self.assertEqual(len(result['invalid']), 1)
                    self.assertEqual(result['complete'], [])

    def test_positive_values_have_no_undocumented_upper_or_lower_cutoff(self):
        for temperature, pressure in ((100, .0001), (1200, 100001)):
            with self.subTest(temperature=temperature, pressure=pressure):
                self.assertEqual(len(self.process(temperature_K=temperature, pressure_kPa=pressure)['complete']), 1)

    def test_zero_temperature_and_pressure_are_invalid(self):
        for field in ('temperature_K', 'pressure_kPa'):
            self.assertEqual(len(self.process(**{field: 0})['invalid']), 1)

    def test_bubble_p_requires_isothermal_vapor_pressure_measurement(self):
        result = self.process(y1=None, y2=None)
        self.assertEqual(result['incomplete'][0]['data_type'], 'bubble_p')
        self.assertEqual(result['incomplete'][0]['processing_status'], 'usable_separately')
        self.assertEqual(result['incomplete'][0]['missing_fields'], ['y1'])
        self.assertEqual(self.process(y1=None, y2=None, experiment_mode='unspecified')['incomplete'][0]['data_type'], 'partial')
        self.assertEqual(self.process(y1=None, y2=None, raw_measurements={})['incomplete'][0]['data_type'], 'partial')

    def test_bubble_t_requires_isobaric_boiling_temperature_measurement(self):
        raw = {'properties': [{'description': 'Boiling temperature, K'}], 'variables': []}
        result = self.process(y1=None, y2=None, experiment_mode='isobaric', raw_measurements=raw)
        self.assertEqual(result['incomplete'][0]['data_type'], 'bubble_t')
        wrong_kind = self.process(y1=None, y2=None, experiment_mode='isobaric')
        self.assertEqual(wrong_kind['incomplete'][0]['data_type'], 'partial')

    def test_missing_pressure_is_partial_and_logged(self):
        result = self.process(pressure_kPa=None)
        self.assertEqual(result['incomplete'][0]['data_type'], 'partial')
        self.assertIn('missing_field', {i['issue_code'] for i in result['issues']})

    def test_nonbinary_and_non_vle_are_excluded(self):
        for changes, code in (({'component_ids': ['A']}, 'excluded_nonbinary'),
                              ({'vle_candidate': False}, 'excluded_non_vle')):
            with self.subTest(code=code):
                result = self.process(**changes)
                self.assertEqual(len(result['excluded']), 1)
                self.assertEqual(result['complete'] + result['incomplete'], [])
                self.assertEqual(result['issues'][0]['issue_code'], code)

    def test_ambiguous_duplicate_ids_reject_all_occurrences(self):
        result = process_points([self.point, dict(self.point, pressure_kPa=101)])
        self.assertEqual(len(result['invalid']), 2)
        self.assertEqual(result['complete'] + result['incomplete'], [])
        self.assertTrue(all(i['issue_code'] == 'duplicate_record' for i in result['issues']))

    def test_parser_error_is_invalid_even_when_component_mapping_failed(self):
        result = self.process(component_ids=[], parse_errors=[
            {'issue_code': 'ambiguous_match', 'issue_description': 'Component mismatch'}])
        self.assertEqual(len(result['invalid']), 1)
        self.assertEqual(result['excluded'], [])

    def test_unresolved_component_is_rejected(self):
        result = self.process(component_ids=['A', 'UNRESOLVED_name'])
        self.assertEqual(len(result['invalid']), 1)
        self.assertIn('unresolved_component', {i['issue_code'] for i in result['issues']})

    def test_unsupported_compositions_units_and_phases_are_logged(self):
        for label in ('Mass fraction', 'Mole fraction', 'Pressure, unknown'):
            with self.subTest(label=label):
                result = self.process(unmapped=[{'item': {'description': label}, 'reason': 'Unsupported'}])
                self.assertEqual(len(result['invalid']), 1)

    def test_report_counts_partition_all_original_records(self):
        complete = dict(self.point)
        partial = dict(self.point, record_id='r2', y1=None, y2=None)
        invalid = dict(self.point, record_id='r3', pressure_kPa=-1)
        excluded = dict(self.point, record_id='r4', component_ids=['A'])
        result = process_points([complete, partial, invalid, excluded])
        report = build_quality_report(result)
        row = report[0]
        self.assertEqual(row['total_points'], 4)
        self.assertEqual((row['complete_points'], row['partial_points'], row['invalid_points'], row['excluded_points']), (1, 1, 1, 1))
        self.assertEqual(row['pressure_min_kPa'], 100)
        self.assertEqual(report[-1]['dataset_id'], 'TOTAL')
        self.assertEqual(report[-1]['total_points'], 4)

    def test_required_csv_columns_provenance_and_invalid_exclusion(self):
        point = dict(self.point, unit_conversions=[{'field': 'pressure_kPa', 'from': 'Pa', 'to': 'kPa'}])
        result = process_points([point, dict(self.point, record_id='r2', y1=None, y2=None),
                                 dict(self.point, record_id='r3', pressure_kPa=-1)])
        with tempfile.TemporaryDirectory() as temporary:
            paths = write_outputs(temporary, result)
            with paths['binary_vle'].open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream, delimiter=';'))
            self.assertEqual([r['record_id'] for r in rows], ['r1'])
            self.assertTrue({'temperature_K', 'pressure_kPa', 'x2', 'y2', 'data_type', 'value_origin'} <= set(rows[0]))
            self.assertEqual(json.loads(rows[0]['value_origin'])['x2'], ['derived: 1 - x1'])
            self.assertEqual(json.loads(rows[0]['value_origin'])['unit_conversions'], point['unit_conversions'])
            self.assertEqual(json.loads(rows[0]['raw_measurements']), point['raw_measurements'])
            with paths['binary_vle_incomplete'].open(encoding='utf-8-sig', newline='') as stream:
                incomplete = list(csv.DictReader(stream, delimiter=';'))
            self.assertEqual([r['record_id'] for r in incomplete], ['r2'])
            self.assertTrue({'processing_status', 'reason', 'missing_fields'} <= set(incomplete[0]))
            for path in paths.values():
                self.assertTrue(path.read_bytes().startswith(b'\xef\xbb\xbf'))
            with paths['vle_parse_issues'].open(encoding='utf-8-sig', newline='') as stream:
                reader = csv.DictReader(stream, delimiter=';')
                self.assertTrue({'issue_code', 'issue_description', 'action_taken'} <= set(reader.fieldnames))
            self.assertEqual(paths, write_outputs(temporary, result))


if __name__ == '__main__':
    unittest.main()
