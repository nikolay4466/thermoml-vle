"""Проверки полного запуска и состава выходных таблиц."""
import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from main import main


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter=";"))


class IntegrationTests(unittest.TestCase):
    def test_complete_series_converts_units_and_rejects_bad_point(self):
        # Искусственный контроль: T в °C, P в Pa, паровой состав второго компонента.
        block = {
            "nPureOrMixtureDataNumber": 17,
            "Component": [{"RegNum": {"nOrgNum": 1}}, {"RegNum": {"nOrgNum": 2}}],
            "PhaseID": [{"ePhase": "Liquid"}, {"ePhase": "Gas"}],
            "Constraint": {"ConstraintID": {"ConstraintType": {"eTemperature": "Temperature, °C"}},
                           "nConstraintValue": 25.0},
            "Variable": {"nVarNumber": 1, "VarPhaseID": {"eVarPhase": "Liquid"},
                         "VariableID": {"VariableType": {"eComponentComposition": "Mole fraction"},
                                        "RegNum": {"nOrgNum": 1}}},
            "Property": [
                {"nPropNumber": 1, "PropPhaseID": {"ePropPhase": "Liquid"},
                 "Property-MethodID": {"PropertyGroup": {"VaporPBoilingTAzeotropTandP": {
                     "ePropName": "Vapor pressure, Pa"}}}},
                {"nPropNumber": 2, "PropPhaseID": {"ePropPhase": "Gas"}, "RegNum": {"nOrgNum": 2},
                 "Property-MethodID": {"PropertyGroup": {"Composition": {"ePropName": "Mole fraction"}}}},
            ],
            "NumValues": [
                {"VariableValue": {"nVarNumber": 1, "nVarValue": .4},
                 "PropertyValue": [{"nPropNumber": 1, "nPropValue": pressure},
                                   {"nPropNumber": 2, "nPropValue": .2}]}
                for pressure in (101325.0, -100.0)
            ],
        }
        data = {"Compound": [{"RegNum": {"nOrgNum": i}, "sStandardInChIKey": letter * 27}
                             for i, letter in ((1, "A"), (2, "B"))],
                "Citation": {"sDOI": "synthetic-test"}, "PureOrMixtureData": [block]}
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "fixture.json"
            source.write_text(json.dumps(data), encoding="utf-8")
            output = directory / "results"
            with contextlib.redirect_stdout(io.StringIO()):
                result = main(["--file", str(source), "--root", str(directory),
                               "--output-dir", str(output), "--no-plots"])
            self.assertEqual(result, 0)
            full = read_rows(output / "binary_vle.csv")
            self.assertEqual(len(full), 1)
            self.assertEqual(full[0]["data_type"], "complete_vle")
            self.assertAlmostEqual(float(full[0]["temperature_K"]), 298.15)
            self.assertAlmostEqual(float(full[0]["pressure_kPa"]), 101.325)
            self.assertAlmostEqual(float(full[0]["y1"]), .8)
            self.assertEqual(len(json.loads(full[0]["unit_conversions"])), 2)
            self.assertEqual(read_rows(output / "binary_vle_incomplete.csv"), [])
            issues = read_rows(output / "vle_parse_issues.csv")
            self.assertTrue(any(row["point_number"] == "2" and
                                row["issue_code"] == "nonpositive_value" for row in issues))

    def test_control_file_outputs_and_repeatability(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "results"
            with contextlib.redirect_stdout(io.StringIO()):
                result = main(["--output-dir", str(output), "--no-plots"])
            self.assertEqual(result, 0)
            summary = json.loads((output / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["total"], 225)
            self.assertEqual(summary["complete"], 0)
            self.assertEqual(summary["incomplete"], 198)
            self.assertEqual(summary["excluded"], 27)
            rows = read_rows(output / "binary_vle_incomplete.csv")
            self.assertEqual(len(rows), 198)
            self.assertEqual(len({row["record_id"] for row in rows}), 198)
            self.assertEqual({row["data_block"] for row in rows}, {"4", "5"})
            self.assertEqual({row["data_type"] for row in rows}, {"partial"})
            self.assertTrue(all(row["component_2_id"] for row in rows))
            self.assertTrue(all(row["value_origin"] for row in rows))
            self.assertEqual(read_rows(output / "binary_vle.csv"), [])
            self.assertTrue(read_rows(output / "vle_parse_issues.csv"))
            before = {path.name: path.read_bytes() for path in output.glob("*.csv")}
            with contextlib.redirect_stdout(io.StringIO()):
                main(["--output-dir", str(output), "--no-plots"])
            after = {path.name: path.read_bytes() for path in output.glob("*.csv")}
            self.assertEqual(before, after)

    def test_archive_continues_after_invalid_json(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            archive = directory / "archive" / "journal"
            archive.mkdir(parents=True)
            original = Path(__file__).parent / "data/j.fluid.2004.02.021.json"
            (archive / "good.json").write_bytes(original.read_bytes())
            (archive / "bad.json").write_text("{broken", encoding="utf-8")
            output = directory / "results"
            with contextlib.redirect_stdout(io.StringIO()):
                result = main(["--input-dir", str(archive.parent), "--output-dir", str(output), "--no-plots"])
            self.assertEqual(result, 1)
            summary = json.loads((output / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["files_seen"], 2)
            self.assertEqual(summary["files_failed"], 1)
            self.assertEqual(summary["incomplete"], 198)
            issues = read_rows(output / "vle_parse_issues.csv")
            self.assertTrue(any(row["source_file"] == "journal/bad.json" and
                                row["issue_code"] == "file_parse_error" for row in issues))


if __name__ == "__main__":
    unittest.main()
