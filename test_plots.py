"""Проверки разделения физических серий и построения диаграмм."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import plots


def point(mode="isothermal", temperature=300.0, pressure=100.0, x=.2, y=.4, **changes):
    value = dict(dataset_id="d", component_1_id="A", component_2_id="B",
                 experiment_mode=mode, temperature_K=temperature, pressure_kPa=pressure,
                 x1=x, y1=y, data_type="complete_vle")
    value.update(changes)
    return value


class PlotTests(unittest.TestCase):
    def test_title_and_filename_use_catalog_names_and_source(self):
        rows = [point(x=.2, source_file='article.json', data_block=4),
                point(x=.6, source_file='article.json', data_block=4)]
        names = {'A': 'ethanol', 'B': 'water'}
        label = plots._label(rows, 'T = 300 K', names)
        self.assertIn('ethanol', label)
        self.assertIn('water', label)
        self.assertIn('article.json', label)
        self.assertIn('блок 4', label)
        self.assertNotIn('dataset', label)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(plots, 'plot_pxy', return_value=True), patch.object(plots, 'plot_xy', return_value=True):
                paths = plots.plot_all_mixtures(rows, folder, component_names=names)
        self.assertTrue(all('ethanol__water_T300K' in path.name for path in paths))

    def test_isothermal_calls_only_pxy_and_xy(self):
        rows = [point(x=.2, y=.4), point(pressure=110, x=.5, y=.7)]
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(plots, "plot_txy") as txy, patch.object(plots, "plot_pxy", return_value=True) as pxy, patch.object(plots, "plot_xy", return_value=True) as xy:
                created = plots.plot_all_mixtures(rows, folder)
                txy.assert_not_called()
                self.assertEqual(pxy.call_count, 1)
                self.assertEqual(xy.call_count, 1)
                self.assertEqual(len(created), 2)
                self.assertIn("T = 300 K", pxy.call_args.args[2])

    def test_isobaric_calls_only_txy_and_xy(self):
        rows = [point(mode="isobaric"), point(mode="isobaric", temperature=310, x=.7)]
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(plots, "plot_txy", return_value=True) as txy, patch.object(plots, "plot_pxy") as pxy, patch.object(plots, "plot_xy", return_value=True):
                plots.plot_all_mixtures(rows, folder)
                self.assertEqual(txy.call_count, 1)
                pxy.assert_not_called()
                self.assertIn("P = 100", txy.call_args.args[2])

    def test_conditions_and_datasets_stay_separate(self):
        rows = [point(temperature=300), point(temperature=310),
                point(temperature=300, dataset_id="other"),
                point(mode="isobaric", pressure=101)]
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(plots, "plot_txy", return_value=True) as txy, patch.object(plots, "plot_pxy", return_value=True) as pxy, patch.object(plots, "plot_xy", return_value=True) as xy:
                created = plots.plot_all_mixtures(rows, folder)
                self.assertEqual(pxy.call_count, 3)
                self.assertEqual(txy.call_count, 1)
                self.assertEqual(xy.call_count, 4)
                self.assertEqual(len(set(created)), 8)
                again = plots.plot_all_mixtures(list(reversed(rows)), folder)
                self.assertEqual(created, again)

    def test_invalid_and_unverified_conditions_are_skipped(self):
        rows = [point(completeness="invalid"), point(data_type="excluded"),
                point(mode="unspecified"), point(temperature=float("nan")),
                point(temperature=-1)]
        self.assertEqual(plots._group_series(rows), {})

    def test_repeated_or_nonfinite_compositions_do_not_make_curve(self):
        rows = [point(), point(), point(x=float("nan")), point(x=-1), point(x=None)]
        with patch.object(plots, "_pyplot") as pyplot:
            self.assertFalse(plots.plot_xy(rows, "unused.png"))
            self.assertFalse(plots.plot_txy(rows, "unused.png"))
            pyplot.assert_not_called()

    def test_figures_close_when_save_fails(self):
        pyplot = Mock()
        figure, axes = Mock(), Mock()
        pyplot.subplots.return_value = (figure, axes)
        figure.savefig.side_effect = OSError("save failed")
        with patch.object(plots, "_pyplot", return_value=pyplot):
            with self.assertRaises(OSError):
                plots.plot_xy([point(x=.2), point(x=.6)], "unused.png")
        pyplot.close.assert_called_once_with(figure)

    @unittest.skipUnless(importlib.util.find_spec("matplotlib"), "matplotlib is optional")
    def test_render_complete_and_bubble_series(self):
        rows = [point(x=.2, y=.4), point(pressure=110, x=.5, y=.7),
                point(mode="isobaric", x=.2, y=None, data_type="bubble_t"),
                point(mode="isobaric", temperature=310, x=.5, y=None, data_type="bubble_t")]
        with tempfile.TemporaryDirectory() as folder:
            created = plots.plot_all_mixtures(rows, folder)
            self.assertEqual(len(created), 3)
            for path in created:
                self.assertTrue(Path(path).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))


if __name__ == "__main__":
    unittest.main()
