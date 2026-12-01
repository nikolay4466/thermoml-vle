"""Проверки 20 реальных блоков при доступных архиве и каталоге."""
import csv
import os
import unittest
from pathlib import Path

from identifiers import make_record_id
from pipeline import load_catalog, parse_document
from quality import process_points, summarize
from reader import load_json

PROJECT = Path(__file__).resolve().parent
ARCHIVE = Path(os.environ.get('THERMOML_ARCHIVE', str(PROJECT.parent / 'ThermoML_data')))
CATALOG = Path(os.environ.get('THERMOML_CATALOG', str(PROJECT / 'catalog')))


@unittest.skipUnless(ARCHIVE.is_dir() and (CATALOG / 'datasets.csv').is_file(),
                     'Для реальных контролей укажите THERMOML_ARCHIVE и THERMOML_CATALOG')
class RealControlTests(unittest.TestCase):
    def test_twenty_catalogued_blocks(self):
        catalog = load_catalog(CATALOG)
        with (PROJECT / 'control_selection.csv').open(encoding='utf-8-sig', newline='') as stream:
            selection = list(csv.DictReader(stream, delimiter=';'))
        self.assertEqual(len(selection), 20)
        self.assertEqual(len({row['dataset_id'] for row in selection}), 20)
        columns = {'total_points': 'total', 'complete_points': 'complete',
                   'partial_points': 'incomplete', 'ternary_points': 'ternary',
                   'invalid_points': 'invalid', 'excluded_points': 'excluded'}
        for row in selection:
            with self.subTest(source=row['source_file'], block=row['data_block']):
                data = load_json(ARCHIVE / row['source_file'])
                points = parse_document(data, row['source_file'], int(row['data_block']), catalog, tolerant=True)
                self.assertEqual([point['point_number'] for point in points], list(range(1, len(points) + 1)))
                self.assertTrue(all(point['catalog_matched'] for point in points))
                for point in points:
                    self.assertEqual(point['dataset_id'], row['dataset_id'])
                    self.assertEqual(point['record_id'], make_record_id(row['dataset_id'], point['point_number']))
                counts = summarize(process_points(points))
                for column, key in columns.items():
                    self.assertEqual(counts[key], int(row[column]))


if __name__ == '__main__':
    unittest.main()
