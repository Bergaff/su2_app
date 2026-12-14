"""PYTHONPATH=. QT_QPA_PLATFORM=offscreen python tests/test_live.py"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtWidgets import QApplication
from solver.live import CpuLimit, History, Iterations
from solver.workers import SU2Worker, SessionRunner, config
from ui.live import LivePlot


class Tests(unittest.TestCase):
    def test_screen_history_and_clock(self):
        with patch("solver.live.time.monotonic", side_effect=[0, 1, 6]):
            monitor = Iterations(101, 2)
            monitor.read("| Inner_Iter|Time(sec)|Time(sec)|rms[P]|rms[U]|CL|CD|")
            first = monitor.read("|0|0.1|0.2|-3.5|-3|0.15|0.02|")
            self.assertEqual(first["rms"], -3.5)
            self.assertIsNone(first["eta"])
            second = monitor.read("20|-4|.01|.2", "Inner_Iter|rms[P]|CD|CL")
            self.assertEqual((second["cl"], second["cd"]), (.4, .02))
            self.assertEqual((second["rate"], second["eta"]), (4, 20))
            self.assertIsNone(monitor.read("|20|1|1|-4|-3|.2|.01|"))

    def test_csv_partial_and_previous_run(self):
        with tempfile.TemporaryDirectory() as folder:
            csv = Path(folder, "history.csv")
            csv.write_text("Inner_Iter,rms[P]\n20,-4\n")
            history = History(folder)
            self.assertFalse(list(history.rows()))
            csv.write_text('"Inner_Iter", "rms[P]", "CL", "CD"\n0,-3,.5,.1\n20,-4,')
            self.assertEqual(len(list(history.rows())), 1)
            with csv.open("a") as fp:
                fp.write(".6,.2\n")
            header, row = next(history.rows())
            self.assertEqual(Iterations(100, 1).read(row, header)["cl"], .6)
            self.assertFalse(list(history.rows()))

    def test_modes_and_next_point(self):
        worker = SU2Worker(".", 4)
        with patch.dict(config.data, parallel="omp"):
            cmd, env, _ = worker._build_cmd("su2")
            self.assertEqual(cmd, ["su2", "-t", "4", "config.cfg"])
            self.assertEqual(env["OMP_NUM_THREADS"], "4")
            config.data["parallel"] = "mpi"
            self.assertEqual(worker._build_cmd("su2")[0][1:3], ["-n", "4"])
            config.data["parallel"] = "serial"
            self.assertEqual(worker._build_cmd("su2")[1]["OMP_NUM_THREADS"], "1")
        runner = SessionRunner(SimpleNamespace(cpu_cores=4))
        runner.change_cpu_limit(2)
        self.assertEqual(runner.session.cpu_cores, 2)

    @unittest.skipUnless(sys.platform.startswith("linux") or os.name == "nt", "CPU affinity")
    def test_limit_only_child(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"]) as child:
            try:
                limit = CpuLimit(child, 2)
                self.assertEqual(limit.apply(1), 1)
                self.assertEqual(len(CpuLimit(child, 2).allowed), 1)
                self.assertEqual(limit.apply(8), min(2, len(limit.allowed)))
                self.assertIsNone(child.poll())
            finally:
                child.terminate()

    def test_plot(self):
        app = QApplication.instance() or QApplication([])
        canvas = LivePlot()
        canvas.resize(900, 260)
        for point in (1, 2):
            for it in (0, 20):
                canvas.update_sample(dict(point=point, total=2, aoa=3, it=it,
                                          limit=100, rate=1, eta=79, rms=-3, cl=.2, cd=.01))
        app.processEvents()
        self.assertEqual(list(canvas.curves["rms"].get_xdata()), [0, 20])
        canvas.reset_plot()
        self.assertFalse(canvas.samples)


if __name__ == "__main__":
    unittest.main()
