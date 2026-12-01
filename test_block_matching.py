"""Регрессии безопасного сопоставления экспериментальных серий."""
import copy
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from block_matching import make_merged_record_id, match_blocks
from pipeline import parse_document
from quality import process_points
from reader import load_json
from test_extraction import example_document


def paired_document():
    data = example_document()
    data['Citation'].update(eSourceType='Original', sTitle='Measured vapor-liquid equilibrium of a binary mixture')
    vapor = data['PureOrMixtureData'][0]
    for component in vapor['Component']:
        component['nSampleNm'] = 1
    vapor['Variable'] = [item for item in vapor['Variable'] if item['nVarNumber'] != 2]
    vapor['Property'][0]['ePresentation'] = 'Direct value, X'
    vapor['Property'][0]['Property-MethodID']['PropertyGroup']['Composition']['eMethodName'] = 'Chromatography'
    vapor['NumValues'] = []
    for i, x in enumerate((.2, .4, .6, .8)):
        vapor['NumValues'].append({
            'VariableValue': [{'nVarNumber': 1, 'nVarValue': 300.0 + i},
                              {'nVarNumber': 3, 'nVarValue': x}],
            'PropertyValue': [{'nPropNumber': 1, 'nPropValue': .5 - .1 * i}],
        })
    thermal = copy.deepcopy(vapor)
    thermal['nPureOrMixtureDataNumber'] = 9
    thermal['Property'] = [{
        'nPropNumber': 1, 'PropPhaseID': {'ePropPhase': 'Gas'},
        'ePresentation': 'Direct value, X',
        'Property-MethodID': {'PropertyGroup': {'VaporPBoilingTAzeotropTandP': {
            'ePropName': 'Vapor or sublimation pressure, kPa',
            'eMethodName': 'Ebulliometric method (Recirculating still)',
        }}},
    }]
    for row in thermal['NumValues']:
        row['PropertyValue'][0]['nPropValue'] = 101.325
    data['PureOrMixtureData'].append(thermal)
    return data


def prepared(data):
    return process_points(parse_document(data, 'journal/source.json', tolerant=True))


class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.data = paired_document()

    def test_exact_series_completes_points_and_preserves_input(self):
        processed = prepared(self.data)
        before = copy.deepcopy(processed)
        result = match_blocks(self.data, processed)
        self.assertEqual(len(result['records']), 4)
        self.assertEqual(len(result['sources']), 8)
        self.assertEqual(processed, before)
        for point in result['records']:
            self.assertEqual(point['data_type'], 'complete_vle')
            self.assertEqual(point['experiment_mode'], 'isobaric')
            self.assertEqual(point['dataset_id'], processed['incomplete'][4]['dataset_id'])
            self.assertEqual(point['record_id'], hashlib.sha256(';'.join(sorted(point['source_record_ids'])).encode()).hexdigest())
            self.assertEqual(len(point['raw_measurements']['source_records']), 2)
            self.assertTrue(all(point['origins'][field] for field in ('temperature_K','pressure_kPa','x1','y1')))

    def test_point_numbers_are_not_matching_keys(self):
        thermal = self.data['PureOrMixtureData'][1]
        thermal['NumValues'].reverse()
        result = match_blocks(self.data, prepared(self.data))
        self.assertEqual(len(result['records']), 4)
        first = result['records'][0]
        rows = [row for row in result['sources'] if row['record_id'] == first['record_id']]
        self.assertEqual({row['point_number'] for row in rows}, {1, 4})

    def test_only_liquid_composition_is_insufficient(self):
        thermal = self.data['PureOrMixtureData'][1]
        thermal['Variable'] = [item for item in thermal['Variable'] if item['nVarNumber'] != 1]
        for row in thermal['NumValues']:
            row['VariableValue'] = [item for item in row['VariableValue'] if item['nVarNumber'] != 1]
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_nearby_rounded_values_are_not_matched(self):
        self.data['PureOrMixtureData'][1]['NumValues'][0]['VariableValue'][0]['nVarValue'] += 1e-8
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_partial_series_not_merged(self):
        self.data['PureOrMixtureData'][1]['NumValues'].pop()
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_different_samples_not_merged(self):
        self.data['PureOrMixtureData'][1]['Component'][0]['nSampleNm'] = 2
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_missing_sample_identity_not_merged(self):
        self.data['PureOrMixtureData'][1]['Component'][0].pop('nSampleNm')
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_duplicate_states_are_ambiguous(self):
        rows = self.data['PureOrMixtureData'][0]['NumValues']
        rows[1] = copy.deepcopy(rows[0])
        result = match_blocks(self.data, prepared(self.data))
        self.assertEqual(result['records'], [])
        self.assertEqual(result['report'][0]['match_status'], 'ambiguous')
        self.assertEqual(result['issues'][0]['issue_code'], 'ambiguous_match')

    def test_multiple_matching_blocks_are_all_rejected(self):
        other = copy.deepcopy(self.data['PureOrMixtureData'][1])
        other['nPureOrMixtureDataNumber'] = 11
        self.data['PureOrMixtureData'].append(other)
        result = match_blocks(self.data, prepared(self.data))
        self.assertEqual(result['records'], [])
        self.assertEqual([row['match_status'] for row in result['report']], ['ambiguous', 'ambiguous'])

    def test_invalid_source_record_blocks_whole_series(self):
        self.data['PureOrMixtureData'][0]['NumValues'][0]['VariableValue'][0]['nVarValue'] = -1
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_conflicting_shared_values_not_overwritten(self):
        processed = prepared(self.data)
        processed['incomplete'][4]['x2'] += .001
        self.assertEqual(match_blocks(self.data, processed)['records'], [])

    def test_cross_publication_records_not_merged(self):
        processed = prepared(self.data)
        for record in processed['incomplete'][4:]:
            record['source_file'] = 'other/article.json'
            record['doi'] = 'other-doi'
        self.assertEqual(match_blocks(self.data, processed)['records'], [])

    def test_missing_original_publication_evidence_not_merged(self):
        self.data['Citation']['eSourceType'] = 'Review'
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_calculated_properties_not_used(self):
        self.data['PureOrMixtureData'][1]['Property'][0]['ePresentation'] = 'Calculated value'
        self.assertEqual(match_blocks(self.data, prepared(self.data))['records'], [])

    def test_hash_is_independent_of_source_order(self):
        self.assertEqual(make_merged_record_id(['b', 'a']), make_merged_record_id(['a', 'b']))
        with self.assertRaises(ValueError):
            make_merged_record_id(['a', 'a'])

    def test_real_publication_three_confirmed_series(self):
        data = load_json(Path(__file__).parent / 'data/acs.jced.5b00011.json')
        processed = process_points(parse_document(data, 'acs.jced.5b00011.json', tolerant=True))
        result = match_blocks(data, processed)
        self.assertEqual(len(result['records']), 49)
        self.assertEqual(len(result['sources']), 98)
        self.assertEqual({(row['data_block_a'],row['data_block_b']) for row in result['report']}, {(5,6),(7,8),(9,10)})
        self.assertEqual({point['pressure_kPa'] for point in result['records']}, {101.325})

    def test_cli_writes_sources_and_counts_originals_separately(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source = folder / 'source.json'
            source.write_text(json.dumps(self.data), encoding='utf-8')
            output = folder / 'results'
            command = [sys.executable,'-B',str(Path(__file__).parent/'main.py'),'--file',str(source),
                       '--root',str(folder),'--output-dir',str(output),'--no-plots','--match-blocks']
            run = subprocess.run(command, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            stats = json.loads((output/'run_summary.json').read_text(encoding='utf-8'))
            self.assertEqual(stats['total'],8)
            self.assertEqual(stats['incomplete'],8)
            self.assertEqual(stats['complete'],0)
            self.assertEqual(stats['merged_complete'],4)
            self.assertEqual(stats['binary_vle_rows'],4)
            with (output/'vle_record_sources.csv').open(encoding='utf-8-sig',newline='') as stream:
                self.assertEqual(len(list(csv.DictReader(stream,delimiter=';'))),8)
            with (output/'binary_vle_incomplete.csv').open(encoding='utf-8-sig',newline='') as stream:
                rows=list(csv.DictReader(stream,delimiter=';'))
                self.assertTrue(all(row['processing_status']=='source_of_merged' for row in rows))
            before=(output/'binary_vle.csv').read_bytes()
            conflicting_mode=subprocess.run(command[:-1],capture_output=True)
            self.assertEqual(conflicting_mode.returncode,2)
            self.assertEqual((output/'binary_vle.csv').read_bytes(),before)

    @unittest.skipUnless(os.environ.get('THERMOML_BASELINE_PROJECT'), 'Укажите исходную версию для сравнения CSV')
    def test_disabled_matching_keeps_all_original_csv_identical(self):
        baseline = Path(os.environ['THERMOML_BASELINE_PROJECT'])
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for name, project in (('before',baseline),('after',Path(__file__).parent)):
                run=subprocess.run([sys.executable,'-B',str(project/'main.py'),'--no-plots',
                                    '--output-dir',str(folder/name)],capture_output=True)
                self.assertEqual(run.returncode,0,run.stderr)
            for original in (folder/'before').glob('*.csv'):
                self.assertEqual(original.read_bytes(),(folder/'after'/original.name).read_bytes(),original.name)


if __name__ == '__main__':
    unittest.main()
