"""Контроль преобразований единиц, источников и обработки ошибочных точек."""

import copy
import unittest

from pipeline import parse_document
from vle_parser import extract_physical_points


def example_document():
    variables = [
        {'nVarNumber': 1, 'VariableID': {'VariableType': {'eTemperature': 'Temperature, K'}}},
        {'nVarNumber': 2, 'VariableID': {'VariableType': {'ePressure': 'Pressure, kPa'}}},
        {'nVarNumber': 3, 'VariableID': {'VariableType': {'eComponentComposition': 'Mole fraction'},
                                     'RegNum': {'nOrgNum': 1}},
         'VarPhaseID': {'eVarPhase': 'Liquid'}},
    ]
    prop = {'nPropNumber': 1, 'RegNum': {'nOrgNum': 2},
            'Property-MethodID': {'PropertyGroup': {'Composition': {'ePropName': 'Mole fraction'}}},
            'PropPhaseID': {'ePropPhase': 'Gas'}}
    row = {'VariableValue': [{'nVarNumber': 1, 'nVarValue': 300.0},
                             {'nVarNumber': 2, 'nVarValue': 100.0},
                             {'nVarNumber': 3, 'nVarValue': 0.4}],
           'PropertyValue': [{'nPropNumber': 1, 'nPropValue': 0.3,
                              'CombinedUncertainty': {'nCombStdUncertValue': 0.01}}]}
    return {
        'Citation': {'sDOI': '10.example/EXAMPLE'},
        'Compound': [{'RegNum': {'nOrgNum': 1}, 'sStandardInChIKey': 'A' * 27},
                     {'RegNum': {'nOrgNum': 2}, 'sStandardInChIKey': 'Z' * 27}],
        'PureOrMixtureData': [{
            'nPureOrMixtureDataNumber': 4,
            'Component': [{'RegNum': {'nOrgNum': 1}}, {'RegNum': {'nOrgNum': 2}}],
            'PhaseID': [{'ePhase': 'Liquid'}, {'ePhase': 'Gas'}],
            'Variable': variables, 'Property': [prop], 'NumValues': [row],
        }],
    }


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.data = example_document()
        self.block = self.data['PureOrMixtureData'][0]

    def parse(self, **kwargs):
        return parse_document(self.data, 'journal/source.json', **kwargs)

    def test_independent_compositions_and_uncertainty(self):
        original = copy.deepcopy(self.data)
        point = self.parse()[0]
        self.assertAlmostEqual(point['x1'], .4)
        self.assertAlmostEqual(point['y1'], .7)
        self.assertAlmostEqual(point['y2'], .3)
        self.assertEqual(point['origins']['y1'], ['derived: 1 - y2'])
        self.assertEqual(point['raw_measurements']['properties'][0]['uncertainty'],
                         {'nCombStdUncertValue': .01})
        self.assertTrue(point['vle_candidate'])
        self.assertEqual(point['doi'], '10.example/EXAMPLE')
        self.assertEqual(self.data, original)

    def test_celsius_and_pascal_are_converted_and_documented(self):
        self.block['Variable'][0]['VariableID']['VariableType']['eTemperature'] = 'Temperature, °C'
        self.block['Variable'][1]['VariableID']['VariableType']['ePressure'] = 'Pressure, Pa'
        self.block['NumValues'][0]['VariableValue'][0]['nVarValue'] = 25.0
        self.block['NumValues'][0]['VariableValue'][1]['nVarValue'] = 101325.0
        point = self.parse()[0]
        self.assertAlmostEqual(point['temperature_K'], 298.15)
        self.assertAlmostEqual(point['pressure_kPa'], 101.325)
        self.assertEqual(len(point['unit_conversions']), 2)
        self.assertEqual(point['unit_conversions'][0]['source_value'], 25.0)
        self.assertEqual(point['raw_measurements']['variables'][0]['value'], 25.0)

    def test_supported_pressure_units(self):
        for unit, value, expected in [('MPa', .2, 200.), ('bar', 1., 100.), ('atm', 1., 101.325)]:
            with self.subTest(unit=unit):
                self.block['Variable'][1]['VariableID']['VariableType']['ePressure'] = f'Pressure, {unit}'
                self.block['NumValues'][0]['VariableValue'][1]['nVarValue'] = value
                self.assertAlmostEqual(self.parse()[0]['pressure_kPa'], expected)

    def test_unknown_unit_is_rejected(self):
        self.block['Variable'][1]['VariableID']['VariableType']['ePressure'] = 'Pressure, unknown'
        with self.assertRaises(ValueError):
            self.parse()
        point = self.parse(tolerant=True)[0]
        self.assertEqual(point['parse_errors'][0]['issue_code'], 'unsupported_unit')

    def test_mass_fraction_is_not_treated_as_mole_fraction(self):
        self.block['Variable'][2]['VariableID']['VariableType']['eComponentComposition'] = 'Mass fraction'
        point = self.parse(tolerant=True)[0]
        self.assertEqual(point['parse_errors'][0]['issue_code'], 'unsupported_mass_fraction')
        self.assertIsNone(point['x1'])

    def test_unknown_reference_does_not_remove_other_points(self):
        row = copy.deepcopy(self.block['NumValues'][0])
        self.block['NumValues'].append(row)
        self.block['NumValues'][0]['VariableValue'][0]['nVarNumber'] = 99
        points = self.parse(tolerant=True)
        self.assertEqual([p['point_number'] for p in points], [1, 2])
        self.assertTrue(points[0]['parse_errors'])
        self.assertFalse(points[1]['parse_errors'])
        self.assertEqual(points[1]['temperature_K'], 300.)
        with self.assertRaises(ValueError):
            self.parse()

    def test_conflicting_constraint_is_logged_per_point(self):
        self.block['Constraint'] = {'ConstraintID': {'ConstraintType': {'ePressure': 'Pressure, kPa'}},
                                    'nConstraintValue': 200.0}
        point = self.parse(tolerant=True)[0]
        self.assertEqual(point['parse_errors'][0]['issue_code'], 'conflicting_measurements')
        self.assertEqual(point['experiment_mode'], 'isobaric')

    def test_constraint_conversion_applies_to_every_point(self):
        self.block['Variable'] = self.block['Variable'][1:]
        self.block['NumValues'][0]['VariableValue'] = self.block['NumValues'][0]['VariableValue'][1:]
        self.block['NumValues'].append(copy.deepcopy(self.block['NumValues'][0]))
        self.block['Constraint'] = {'ConstraintID': {'ConstraintType': {'eTemperature': 'Temperature, degC'}},
                                    'nConstraintValue': 25.0}
        points = self.parse()
        self.assertTrue(all(abs(p['temperature_K'] - 298.15) < 1e-10 for p in points))
        self.assertEqual(points[1]['experiment_mode'], 'isothermal')
        self.assertEqual(points[1]['origins']['temperature_K'], ['Constraint 1'])

    def test_invalid_definition_preserves_source_points(self):
        self.block['Variable'].append(copy.deepcopy(self.block['Variable'][0]))
        point = self.parse(tolerant=True)[0]
        self.assertEqual(point['point_number'], 1)
        self.assertEqual(point['data_block'], 4)
        self.assertTrue(point['parse_errors'])
        self.assertIn('raw_block_definition', point)

    def test_binary_non_vle_data_is_flagged(self):
        self.block['Property'][0]['Property-MethodID']['PropertyGroup'] = {
            'Transport': {'ePropName': 'Thermal conductivity, W/m/K'}}
        point = self.parse()[0]
        self.assertFalse(point['vle_candidate'])

    def test_invalid_number_is_logged_before_composition_arithmetic(self):
        self.block['NumValues'][0]['VariableValue'][2]['nVarValue'] = 'bad'
        point = self.parse(tolerant=True)[0]
        self.assertEqual(point['parse_errors'][0]['issue_code'], 'invalid_number')
        self.assertEqual(point['x_by_orgnum'], {})

    def test_duplicate_blocks_are_all_invalid(self):
        self.data['PureOrMixtureData'].append(copy.deepcopy(self.block))
        points = self.parse(tolerant=True)
        self.assertEqual(len(points), 2)
        self.assertTrue(all(p['parse_errors'] for p in points))

    def test_non_binary_block_is_not_vle_candidate(self):
        self.block['Component'] = self.block['Component'][:1]
        point = self.parse(tolerant=True)[0]
        self.assertFalse(point['vle_candidate'])


if __name__ == '__main__':
    unittest.main()
