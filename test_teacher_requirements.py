"""Замечания преподавателя: структурная классификация, тройные смеси и ID."""
import copy
import csv
import hashlib
import tempfile
import unittest
from pathlib import Path

from classification import classify_vle_point
from identifiers import make_component_id
from pipeline import parse_document
from quality import ResultWriter, process_points, write_outputs
from test_extraction import example_document


def ternary_document():
    data = example_document()
    data['Compound'].append({'RegNum': {'nOrgNum': 3}, 'sStandardInChIKey': 'M' * 27})
    block = data['PureOrMixtureData'][0]
    block['Component'].append({'RegNum': {'nOrgNum': 3}})
    row = block['NumValues'][0]
    for number, org, value in ((4, 2, .5), (5, 3, .1)):
        block['Variable'].append({
            'nVarNumber': number, 'VariableID': {'VariableType': {'eComponentComposition': 'Mole fraction'},
                                               'RegNum': {'nOrgNum': org}},
            'VarPhaseID': {'eVarPhase': 'Liquid'},
        })
        row['VariableValue'].append({'nVarNumber': number, 'nVarValue': value})
    for number, org, value in ((2, 1, .2), (3, 3, .5)):
        prop = copy.deepcopy(block['Property'][0])
        prop.update(nPropNumber=number, RegNum={'nOrgNum': org})
        block['Property'].append(prop)
        row['PropertyValue'].append({'nPropNumber': number, 'nPropValue': value})
    return data


class TeacherRequirementsTests(unittest.TestCase):
    def test_native_thermoml_component_in_property_method(self):
        data = example_document()
        prop = data['PureOrMixtureData'][0]['Property'][0]
        prop['Property-MethodID']['RegNum'] = prop.pop('RegNum')
        point = parse_document(data, 'source.json')[0]
        self.assertAlmostEqual(point['y1'], .7)
        self.assertAlmostEqual(point['y2'], .3)

    def test_fallback_matches_first_pair_including_missing_fields(self):
        for name, formula in (('water', 'H2O'), (None, None), ('', None), (None, 'C2H6O')):
            compound = {'sCommonName': [name] if name is not None else [], 'sFormulaMolec': formula}
            expected = 'UNRESOLVED_' + hashlib.sha256(
                f'{(name or "").strip()}_{(formula or "").strip()}'.encode()).hexdigest()
            self.assertEqual(make_component_id(compound), expected)

    def test_classification_is_separate_from_qc(self):
        point = dict(component_ids=['A', 'Z'], temperature_K=-1, pressure_kPa=100,
                     x1=.4, x2=.6, y1=.5, y2=.5, record_id='r', dataset_id='d')
        self.assertEqual(classify_vle_point(point), 'binary_complete')
        self.assertEqual(len(process_points([point])['invalid']), 1)
        point['y1'] = None
        self.assertEqual(classify_vle_point(point), 'binary_incomplete')
        self.assertEqual(classify_vle_point({'component_ids': ['A']}), 'skip')

    def test_quality_does_not_call_incomplete_six_field_record_complete(self):
        point = parse_document(example_document(), 'source.json')[0]
        point['x2'] = None
        result = process_points([point])
        self.assertEqual(result['complete'], [])
        self.assertIn('x2', result['incomplete'][0]['missing_fields'])

    def test_ternary_order_and_separate_csv(self):
        data = ternary_document()
        point = parse_document(data, 'source.json')[0]
        self.assertEqual(point['vle_type'], 'ternary_vle')
        self.assertEqual([point[f'component_{i}_orgnum'] for i in (1, 2, 3)], [1, 3, 2])
        self.assertEqual([point[f'x{i}'] for i in (1, 2, 3)], [.4, .1, .5])
        self.assertEqual([point[f'y{i}'] for i in (1, 2, 3)], [.2, .5, .3])
        result = process_points([point])
        self.assertEqual(len(result['ternary']), 1)
        self.assertEqual(result['complete'] + result['incomplete'] + result['invalid'], [])
        with tempfile.TemporaryDirectory() as folder:
            paths = write_outputs(folder, result)
            with paths['ternary_vle'].open(encoding='utf-8-sig', newline='') as stream:
                row = next(csv.DictReader(stream, delimiter=';'))
            self.assertEqual(row['data_type'], 'ternary_vle')
            self.assertEqual(row['x3'], '0.5')
            self.assertEqual(row['processing_status'], 'usable')

    def test_partial_ternary_preserves_missing_values(self):
        data = ternary_document()
        block = data['PureOrMixtureData'][0]
        block['NumValues'][0]['VariableValue'].pop()
        block['NumValues'][0]['VariableValue'].pop()
        point = parse_document(data, 'source.json')[0]
        self.assertIsNone(point['x2'])
        result = process_points([point])
        self.assertEqual(len(result['ternary']), 1)
        self.assertIn('x2', result['ternary'][0]['missing_fields'])
        self.assertEqual(result['ternary'][0]['processing_status'], 'requires_review')

    def test_invalid_ternary_does_not_enter_data_csv(self):
        point = parse_document(ternary_document(), 'source.json')[0]
        point['x3'] = .9
        result = process_points([point])
        self.assertEqual(result['ternary'], [])
        self.assertEqual(len(result['invalid']), 1)

    def test_configurable_sum_tolerance(self):
        point = parse_document(ternary_document(), 'source.json')[0]
        point['x3'] = .503
        self.assertEqual(len(process_points([point])['ternary']), 1)
        self.assertEqual(len(process_points([point], sum_tolerance=.001)['invalid']), 1)

    def test_streamed_reports_match_single_pass_counts(self):
        point = parse_document(ternary_document(), 'source.json')[0]
        other = dict(point, record_id='r2', point_number=2, dataset_id='d2')
        with tempfile.TemporaryDirectory() as folder:
            with ResultWriter(folder) as writer:
                writer.append(process_points([point]))
                writer.append(process_points([other]))
            self.assertEqual(writer.stats['ternary'], 2)
            with writer.paths['vle_quality_report'].open(encoding='utf-8-sig', newline='') as stream:
                total = list(csv.DictReader(stream, delimiter=';'))[-1]
            self.assertEqual(total['total_points'], '2')
            self.assertEqual(total['ternary_points'], '2')


if __name__ == '__main__':
    unittest.main()
