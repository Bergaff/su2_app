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

    def test_wing_low_residual_plateau(self):
        # User trace, 60 m/s, 99 m and AoA 3°. Rows 1320 and after 1340
        # are synthetic so we exercise both recovery and the iteration limit.
        from unittest.mock import Mock
        from solver.workers import stall_verdict
        samples = [
            (340, -7.557, .351480, .008307),
            (1220, -7.266387, .351480, .008307),
            (1240, -5.979466, .351474, .008306),
            (1260, -5.427747, .351485, .008308),
            (1280, -7.004396, .351495, .008309),
            (1300, -6.955719, .351491, .008308),
            (1320, -5.4, .35149, .008308),
            (1340, -7.096, .35149, .008308),
            (1360, -3.1, .35149, .008308),
            (1380, -5.42, .35149, .008308)]
        for target in (-7, -10):
            for it, rms, _, _ in samples[1:]:
                if rms <= -4:
                    self.assertIsNone(stall_verdict(it, rms, -7.557, 340,
                                                    conv_minval=target)[2])
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                config.data, su2_exe=sys.executable, parallel="serial"):
            Path(folder, "mesh.su2").touch()
            Path(folder, "config.cfg").write_text(
                "SOLVER= INC_EULER\nINNER_ITER= 6000\nCONV_RESIDUAL_MINVAL= -10\n")
            def replay(rows):
                proc = Mock()
                proc.wait.return_value = 0
                lines = [("", "| Inner_Iter|Time(sec)|Time(sec)|rms[P]|rms[U]|CL|CD|")]
                lines.extend(("", f"|{it}|0.1|0.2|{r}|-6|{cl}|{cd}|")
                             for it, r, cl, cd in rows)
                Path(folder, "history.csv").write_text("Inner_Iter,rms[P],CL,CD\n" +
                    "".join(f"{it},{r},{cl},{cd}\n" for it, r, cl, cd in rows))
                log = []
                with patch("solver.workers.subprocess.Popen", return_value=proc), \
                     patch("solver.workers.output_lines", return_value=lines):
                    result = SU2Worker(folder, log_cb=log.append).run(3)
                return proc, result, log

            proc, result, log = replay(samples + [(5999,-7.2,.35149,.008308)])
            proc.terminate.assert_not_called()
            self.assertFalse(result["error"])
            self.assertFalse(result["converged"])
            self.assertEqual(result["cl"], .35149)
            self.assertEqual(sum("Низкая невязка" in s for s in log), 1)
            proc, result, _ = replay(samples + [(5999,-10.1,.35149,.008308)])
            proc.terminate.assert_not_called()
            self.assertTrue(result.get("converged", True))
            proc, result, _ = replay(samples + [(it,-1,.3,.01) for it in range(1400,1540,20)])
            proc.terminate.assert_called_once()
            self.assertTrue(result["error"])
            self.assertIn("CONV_RESIDUAL_MINVAL = -10", result["error_msg"])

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
