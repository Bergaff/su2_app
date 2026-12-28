"""Чат API: без согласия не отправляет данные и не исполняет инструменты."""
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtWidgets import QApplication, QWidget
from ui.api_chat import ApiChatDialog


class ApiChatUI(unittest.TestCase):
    def test_worker_returns_text_without_network(self):
        app = QApplication.instance() or QApplication([])
        host = QWidget()
        dlg = ApiChatDialog(host)
        dlg.key_input.setText('private-key')
        dlg.consent.setChecked(True)
        dlg.input.setPlainText('Привет')
        with patch.object(dlg, '_confirm', return_value=True), \
             patch('ui.api_chat.send_chat',
                   return_value={'role': 'assistant', 'content': 'Здравствуйте!'}):
            dlg._send()
            worker = dlg._worker
            loop = QEventLoop()
            worker.message.connect(loop.quit)
            QTimer.singleShot(3000, loop.quit)
            loop.exec_()
            worker.wait(3000)
            app.processEvents()
        self.assertIn('Здравствуйте!', dlg.transcript.toPlainText())
        self.assertFalse(dlg._in_turn)
        self.assertEqual(dlg._history[-1]['content'], 'Здравствуйте!')
        dlg.reject()
        self.assertEqual(dlg.key_input.text(), '')

    def test_consent_and_two_permissions(self):
        app = QApplication.instance() or QApplication([])
        host = QWidget()
        handler = Mock(return_value={'measurements': [{'cl': .55}]})
        host.mcp_handlers = lambda: {'get_measurements': handler}
        dlg = ApiChatDialog(host)
        dlg.key_input.setText('private-key')
        dlg.input.setPlainText('Проанализируй опыт')
        with patch.object(dlg, '_request') as request, \
             patch.object(dlg, '_confirm', return_value=True):
            dlg._send()
            request.assert_not_called()  # нет согласия на API
            self.assertEqual(len(dlg._history), 1)
            dlg.consent.setChecked(True)
            dlg._send()
            request.assert_called_once()
            self.assertNotIn('private-key', str(dlg._history))

        call = {'id': 'id1', 'type': 'function',
                'function': {'name': 'get_measurements', 'arguments': '{}'}}
        with patch.object(dlg, '_request') as request, \
             patch.object(dlg, '_confirm', return_value=False) as confirm:
            dlg._received({'role': 'assistant', 'content': '', 'tool_calls': [call]})
            handler.assert_not_called()
            self.assertIn('запретил', dlg._history[-1]['content'])
            confirm.assert_called_once()
            request.assert_called_once()

        dlg._rounds = dlg._calls = 0
        with patch.object(dlg, '_request') as request, \
             patch.object(dlg, '_confirm', side_effect=[True, False]) as confirm:
            dlg._received({'role': 'assistant', 'content': '', 'tool_calls': [call]})
            handler.assert_called_once()
            self.assertNotIn('measurements', dlg._history[-1]['content'])
            self.assertEqual(confirm.call_count, 2)
            self.assertIn('measurements', confirm.call_args.args[2])
            request.assert_called_once()

        dlg._rounds = dlg._calls = 0
        with patch.object(dlg, '_request'), \
             patch.object(dlg, '_confirm', side_effect=[True, True]):
            dlg._received({'role': 'assistant', 'content': '', 'tool_calls': [call]})
            self.assertIn('measurements', dlg._history[-1]['content'])
        self.assertNotIn('private-key', str(dlg._history))
        dlg._finish()
        dlg.provider_input.setCurrentText('OpenAI')
        self.assertIn('api.openai.com', dlg.endpoint_input.text())
        self.assertFalse(dlg.consent.isChecked())
        self.assertEqual(dlg.key_input.text(), '')
        dlg.reject()
        self.assertEqual(dlg.key_input.text(), '')


if __name__ == '__main__':
    unittest.main()
