"""Интеграция MCP-команд, геометрии и таблицы режимов без запуска SU2."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtWidgets import QApplication, QWidget
import ui.main_window as mw


class FlapUI(unittest.TestCase):
    def test_mcp_create_geometry_and_points(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d, \
             patch.object(mw, 'QtInteractor', return_value=Mock(interactor=QWidget())), \
             patch.object(mw, '_LICENSE_AVAILABLE', False), \
             patch.object(mw.MainWindow, '_check_pending_session'), \
             patch.object(mw.MainWindow, '_check_first_launch'), \
             patch.object(mw, 'WORK_DIR_BASE', d), \
             patch.object(mw, 'MESH_FILE', str(Path(d)/'mesh.su2')):
            w = mw.MainWindow()
            self.addCleanup(w.close)
            # До этого MCP методы без self принимали только args, хотя
            # вызывались как привязанные методы окна.
            self.assertIn('bodies', w.mcp_handlers()['get_status']({}))
            self.assertNotIn('error', w._mcp_set_wing_geometry({'span': 4,
                'chord_root': 1, 'chord_tip': .8, 'sweep': 0, 'naca': '0012'}))
            self.assertNotIn('error', w._mcp_set_flap_geometry({'enabled': True,
                'kind': 'slotted', 'gap': .005, 'angle': 10, 'slide': .05,
                'radius': .001, 'min_te': .004}))
            generated = w._mcp_generate_wing({})
            self.assertTrue(generated['generated'], generated)
            report = w._mcp_get_geometry_report({})
            self.assertIn('flap', [b['role'] for b in report['bodies']])
            self.assertTrue(all(b['closed'] for b in report['bodies']))
            self.assertTrue(report['geometry_ref'])
            points = [{'name': 'Посадка', 'aoa': 8, 'speed_kmh': 250,
                       'mass_kg': 500, 'flap_angle': 20,
                       'flap_kind': 'slotted', 'flap_slide': .06},
                      {'name': 'Крейсер', 'aoa': 2, 'speed_kmh': 800,
                       'mass_kg': 500, 'flap_angle': 0,
                       'flap_kind': 'plain', 'flap_slide': 0}]
            self.assertEqual(w._mcp_set_optimization_points({'points': points})['count'], 2)
            saved = w._mcp_get_optimization_points({})['points']
            self.assertAlmostEqual(saved[0]['speed_m_s'], 250/3.6)
            self.assertGreater(saved[0]['required_cl'], saved[1]['required_cl'])
            self.assertEqual(w._get_opt_points()[1].flap_kind, 'plain')
            self.assertEqual(w._project_data()['flap_geometry']['kind'], 'slotted')
            w.project_saved = True

    def test_mcp_compare_user_selected_measurements(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d, \
             patch.object(mw, 'QtInteractor', return_value=Mock(interactor=QWidget())), \
             patch.object(mw, '_LICENSE_AVAILABLE', False), \
             patch.object(mw.MainWindow, '_check_pending_session'), \
             patch.object(mw.MainWindow, '_check_first_launch'), \
             patch.object(mw, 'WORK_DIR_BASE', d), \
             patch.object(mw, 'MESH_FILE', str(Path(d)/'mesh.su2')):
            w = mw.MainWindow()
            self.addCleanup(w.close)
            w.all_results = [dict(aoa=4, speed=250/3.6, altitude=0,
                                  cl=.54, cd=.03, converged=True, error=False,
                                  geometry_ref='test-wing')]
            csv = Path(d)/'wind_tunnel.csv'
            csv.write_text('aoa,speed_kmh,altitude_m,cl,uncertainty_cl\n4,250,0,0.5,0.02\n')
            with patch.object(mw.QFileDialog, 'getOpenFileName',
                              return_value=(str(csv), 'CSV')):
                loaded = w.mcp_handlers()['load_measurements_csv']({})
            self.assertTrue(loaded['loaded'], loaded)
            # Текущий фильтр таблицы GUI не должен прятать другой режим
            # от агента или искажать сравнение измерений.
            with patch.object(w, '_active_rows', return_value=[]):
                report = w.mcp_handlers()['compare_measurements']({})
            self.assertEqual(report['matched_converged'], 1)
            self.assertAlmostEqual(report['summary']['cl']['bias'], .04)
            self.assertEqual(w.mcp_handlers()['get_measurements']({})['count'], 1)
            self.assertEqual(w.mcp_handlers()['list_results']({})['rows'][0]['speed'],
                             250/3.6)
            self.assertEqual(len(w._project_data()['measurements']), 1)
            mcp_menu = next(a.menu() for a in w.menuBar().actions()
                            if a.text() == 'ИИ (MCP)')
            labels = [a.text() for a in mcp_menu.actions()]
            self.assertEqual(labels.count('Подключить ИИ-агента…'), 1)
            self.assertIn('Чат через API…', labels)
            self.assertFalse(any('Запустить сервер' in label for label in labels))
            next(a for a in mcp_menu.actions()
                 if a.text() == 'Чат через API…').trigger()
            chat = w._api_chat
            self.assertTrue(chat.isVisible())
            self.assertFalse(chat.isModal())
            w.open_api_chat()
            self.assertIs(w._api_chat, chat)
            self.assertTrue(w.page_components.isAncestorOf(w.combo_model_units))
            w.flap_enabled.setChecked(True)
            w.btn_gen_wing.click()
            self.assertEqual([b['role'] for b in w.bodies], ['wing', 'flap'])
            original = list(w.bodies)
            w.flap_gap.setValue(.005)
            w.btn_gen_wing.click()
            self.assertIn('пересекает', w.wing_feedback.text())
            self.assertIs(w.bodies[0], original[0])
            chat.close()
            self.assertIsNone(w._api_chat)
            w.project_saved = True
            with patch.object(w, 'mcp_start_server') as start, \
                 patch.object(w, 'mcp_show_agent_config') as configure:
                next(a for a in mcp_menu.actions()
                     if a.text() == 'Подключить ИИ-агента…').trigger()
                start.assert_called_once_with()
                configure.assert_called_once_with()
            installer = Path(d)/'client.exe'
            installer.write_bytes(b'fake')
            with patch.object(mw.sys, 'platform', 'win32'), \
                 patch.object(mw.QFileDialog, 'getOpenFileName',
                              return_value=(str(installer), 'exe')), \
                 patch.object(mw.QMessageBox, 'question',
                              return_value=mw.QMessageBox.No) as question, \
                 patch.object(mw.os, 'startfile', create=True) as launch:
                w.mcp_launch_user_installer()
                question.assert_called_once()
                launch.assert_not_called()
                question.return_value = mw.QMessageBox.Yes
                w.mcp_launch_user_installer()
                launch.assert_called_once_with(str(installer))
            w.project_saved = True

    def test_each_state_has_own_mesh_and_speed_config(self):
        from config.flight_conditions import FlightConditions
        from optimization.multipoint import FlightPoint
        import solver.workers as workers
        with tempfile.TemporaryDirectory() as d:
            mesh = Path(d)/'mesh.su2'
            mesh.write_text('initial')
            pts = [FlightPoint(name='low', speed_m_s=250/3.6, altitude_m=0,
                               mass_kg=200, flap_angle=20, flap_kind='slotted'),
                   FlightPoint(name='high', speed_m_s=800/3.6, altitude_m=2000,
                               mass_kg=200, flap_angle=0, flap_kind='plain'),
                   FlightPoint(name='base', speed_m_s=300/3.6)]
            QApplication.instance() or QApplication([])
            w = workers.OptimizationWorker(target_cl=.5, target_k=15,
                physics=FlightConditions().to_physics_dict(), solver='EULER',
                initial_params={'span':4,'chord_root':1,'chord_tip':.8,'sweep':0,
                                'flap_deflection':5, 'flap_kind':'slotted'}, 
                rule_set=None, flight_points=pts, ref_data=(1, 4, 0, 0, 0),
                body_markers=['wing', 'flap'])
            w._wait_geometry = lambda *a, **k: True
            states = []
            def rebuild(params):
                states.append(params['flap_deflection'])
                mesh.write_text(str(params['flap_deflection']))
            w.update_geometry_signal.connect(rebuild)
            fake = Mock()
            fake.return_value.run.side_effect = lambda *_: {'error':False,
                'converged':True, 'cl':.6, 'cd':.05}
            with patch.object(workers, 'SU2Worker', fake), \
                 patch.object(workers, 'MESH_FILE', str(mesh)), \
                 patch.object(workers, 'WORK_DIR_BASE', d):
                out = w._evaluate(w.initial_params)
            self.assertEqual(states, [20, 0, 5])
            self.assertTrue(out['ok'])
            self.assertGreater(out['per_point'][0]['required_cl'],
                               out['per_point'][1]['required_cl'])
            dirs = sorted(Path(d).glob('OPT_*_P*'))
            self.assertEqual(len(dirs), 3)
            self.assertEqual([ (folder/'mesh.su2').read_text() for folder in dirs],
                             ['20', '0', '5'])
            self.assertNotEqual((dirs[0]/'config.cfg').read_text(),
                                (dirs[1]/'config.cfg').read_text())


if __name__ == '__main__':
    unittest.main()
