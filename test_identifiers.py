"""Совместимость идентификаторов с нормализацией первой пары."""
import copy
import csv
import hashlib
import tempfile
import unittest

from identifiers import make_component_id, make_component_identity
from pipeline import parse_document
from quality import build_quality_report, process_points, write_outputs
from test_extraction import example_document


def sha(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


class ComponentIdentityTests(unittest.TestCase):
    def test_inchikey_spaces_and_case_normalized(self):
        key = 'LFQSCWFLJHTTHZ-UHFFFAOYSA-N'
        for value in (key, key.lower(), ' \t' + key.lower() + '\n'):
            with self.subTest(value=value):
                self.assertEqual(make_component_id({'sStandardInChIKey': value}), key)
                self.assertEqual(make_component_identity({'sStandardInChIKey': value}), (key, 'verified'))

    def test_trimmed_valid_key_wins_over_inchi(self):
        key = 'LFQSCWFLJHTTHZ-UHFFFAOYSA-N'
        self.assertEqual(make_component_id({'sStandardInChIKey': ' '+key+' ', 'sStandardInChI': 'inchi'}), key)

    def test_fallback_trims_name_and_formula(self):
        expected = 'UNRESOLVED_' + sha('ethanol_C2H6O')
        for names in ('  ethanol  ', ['  ethanol  ', 'other']):
            compound = {'sCommonName': names, 'sFormulaMolec': '\tC2H6O\n'}
            self.assertEqual(make_component_identity(compound), (expected, 'unresolved'))

    def test_missing_values_and_empty_strings_have_the_same_fallback(self):
        for name, formula in ((None,None), ('',None), (None,''), ('   ','\t')):
            with self.subTest(name=name,formula=formula):
                compound = {'sCommonName': name, 'sFormulaMolec': formula}
                self.assertEqual(make_component_id(compound), 'UNRESOLVED_'+sha('_'))

    def test_fallback_preserves_internal_spaces_and_case(self):
        compound = {'sCommonName': ['  Ethyl Alcohol  '], 'sFormulaMolec': ' C2H6O '}
        self.assertEqual(make_component_id(compound), 'UNRESOLVED_'+sha('Ethyl Alcohol_C2H6O'))

    def test_inchi_is_trimmed_before_hashing(self):
        self.assertEqual(make_component_identity({'sStandardInChI': ' \tinchi\n'}), (sha('inchi'),'verified'))

    def test_broken_key_with_inchi_is_unresolved_and_warns(self):
        compound = {'sStandardInChIKey':' invalid ', 'sStandardInChI':' inchi '}
        self.assertEqual(make_component_identity(compound), (sha('inchi'),'unresolved'))
        with self.assertLogs('identifiers', level='WARNING') as logs:
            result = make_component_id(compound)
        self.assertIsInstance(result,str)
        self.assertEqual(result,sha('inchi'))
        self.assertIn('identity_status=unresolved', '\n'.join(logs.output))

    def test_whitespace_key_is_absent_and_does_not_spoil_inchi_status(self):
        self.assertEqual(make_component_identity({'sStandardInChIKey':' \t', 'sStandardInChI':'inchi'}),
                         (sha('inchi'),'verified'))

    def test_broken_key_without_inchi_uses_normalized_unresolved_fallback(self):
        self.assertEqual(make_component_identity({'sStandardInChIKey':'bad', 'sCommonName':[' name '],
                                                  'sFormulaMolec':' X '}),
                         ('UNRESOLVED_'+sha('name_X'), 'unresolved'))

    def test_input_compound_is_preserved(self):
        compound = {'sStandardInChIKey':' key ', 'sCommonName':[' name '], 'sFormulaMolec':' X '}
        before=copy.deepcopy(compound)
        make_component_identity(compound)
        self.assertEqual(compound,before)

    def test_normalized_keys_preserve_order_and_mixture_id(self):
        data=example_document()
        expected=parse_document(data,'source.json')[0]
        for compound in data['Compound']:
            compound['sStandardInChIKey']=' '+compound['sStandardInChIKey'].lower()+' '
        actual=parse_document(data,'source.json')[0]
        for key in ('component_ids','mixture_id','dataset_id','record_id','x1','x2','y1','y2'):
            self.assertEqual(actual[key],expected[key])
        self.assertEqual(len(process_points([actual])['complete']),1)

    def test_broken_key_status_reaches_quality_report_and_issue_csv(self):
        data=example_document()
        data['Compound'][0].update(sStandardInChIKey='bad',sStandardInChI=' inchi ')
        with self.assertLogs('identifiers',level='WARNING'):
            point=parse_document(data,'source.json')[0]
        index=point['component_ids'].index(sha('inchi'))+1
        self.assertEqual(point[f'component_{index}_status'],'unresolved')
        result=process_points([point])
        self.assertEqual(result['complete']+result['incomplete'],[])
        self.assertEqual(len(result['invalid']),1)
        self.assertIn('unresolved_component',{row['issue_code'] for row in result['issues']})
        self.assertEqual(build_quality_report(result)[0]['invalid_points'],1)
        with tempfile.TemporaryDirectory() as folder:
            paths=write_outputs(folder,result)
            with paths['vle_parse_issues'].open(encoding='utf-8-sig',newline='') as stream:
                self.assertTrue(any(row['issue_code']=='unresolved_component' and row['severity']=='error'
                                    for row in csv.DictReader(stream,delimiter=';')))


if __name__=='__main__':
    unittest.main()
