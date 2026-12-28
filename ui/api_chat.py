"""Универсальный OpenAI-compatible API-чат с инструментами AeroOpt.

HTTP работает в QThread. GUI, файлы и решатель доступны инструментам только
после согласия пользователя и только в потоке Qt. История и API-ключ живут
в памяти диалога, не попадают в проект, журнал или настройки.
"""
import json

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                             QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                             QPlainTextEdit, QPushButton, QVBoxLayout)

from mcp.api_chat import (API_URL, ApiChatError, DEFAULT_MODEL,
                          MAX_CALLS_PER_TURN, MAX_ROUNDS_PER_TURN,
                          PROVIDER_PRESETS, parse_tool_call, send_chat,
                          tool_result, validate_endpoint)

SYSTEM_TEXT = (
    "Ты помощник AeroOpt. Пользуйся доступными инструментами только по делу. "
    "Не выдавай сопоставление опыта за подтверждение точности CFD. "
    "Сетка и расчёт запускаются только с явного согласия пользователя. "
    "Если нет данных, скажи об этом. Отвечай на языке пользователя."
)


class _ApiRequest(QThread):
    message = pyqtSignal(object)
    failure = pyqtSignal(str)

    def __init__(self, messages, api_key, model, endpoint, parent=None):
        super().__init__(parent)
        self.messages = messages
        self.api_key = api_key
        self.model = model
        self.endpoint = endpoint

    def run(self):
        try:
            self.message.emit(send_chat(self.messages, self.api_key, self.model,
                                        endpoint=self.endpoint))
        except ApiChatError as exc:
            self.failure.emit(str(exc))
        except Exception:
            self.failure.emit("Не удалось обработать ответ API")
        finally:
            self.api_key = None
            self.messages = None


class ApiChatDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._history = [{"role": "system", "content": SYSTEM_TEXT}]
        self._worker = None
        self._in_turn = False
        self._rounds = self._calls = 0
        self._active_endpoint = API_URL
        self.setWindowTitle("Чат AeroOpt · API")
        self.resize(740, 660)
        layout = QVBoxLayout(self)
        notice = QLabel(
            "Один чат и те же инструменты MCP для любого OpenAI-совместимого "
            "Chat Completions API. Выберите сервис или укажите свой адрес. "
            "Нативные API Claude/Gemini без OpenAI-совместимого шлюза пока "
            "не поддерживаются. Текст и подтверждённые результаты передаются "
            "выбранному сервису; возможна оплата. Ключ не хранится в проекте.")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        form = QFormLayout()
        self.provider_input = QComboBox()
        self.provider_input.addItems(list(PROVIDER_PRESETS))
        form.addRow("Профиль:", self.provider_input)
        self.endpoint_input = QLineEdit(API_URL)
        self.endpoint_input.setToolTip("Полный адрес .../chat/completions. Для внешнего API нужен HTTPS; HTTP — только localhost.")
        form.addRow("Адрес API:", self.endpoint_input)
        self.model_input = QLineEdit(DEFAULT_MODEL)
        self.model_input.setToolTip("Имя модели из выбранного API. Пресеты можно изменить.")
        form.addRow("Модель:", self.model_input)
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("API-ключ (для локального сервера необязателен)")
        form.addRow("API-ключ:", self.key_input)
        layout.addLayout(form)
        self.provider_input.currentTextChanged.connect(self._preset_changed)
        self.endpoint_input.textChanged.connect(self._destination_changed)
        self.consent = QCheckBox(
            "Разрешаю отправку переписки и одобренных результатов инструментов\n"
            "на указанный выше адрес API")
        layout.addWidget(self.consent)
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setPlainText("Напишите вопрос. Для доступа к данным AeroOpt "
                                     "чат спросит разрешение на каждый инструмент и передачу результата.\n")
        layout.addWidget(self.transcript)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Сообщение… (отправка кнопкой ниже)")
        self.input.setMaximumHeight(100)
        layout.addWidget(self.input)
        self.status = QLabel("Готово к отправке")
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.send_button = QPushButton("Отправить")
        self.send_button.clicked.connect(self._send)
        buttons.addWidget(self.send_button)
        clear = QPushButton("Очистить чат")
        clear.clicked.connect(self._clear)
        buttons.addWidget(clear)
        buttons.addStretch(1)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def _preset_changed(self, name):
        endpoint, model = PROVIDER_PRESETS[name]
        self.endpoint_input.setText(endpoint)
        self.model_input.setText(model)
        self._destination_changed()

    def _destination_changed(self):
        self.consent.setChecked(False)
        self.key_input.clear()  # ключ одного сервиса не переносится на другой

    def _append(self, label, text):
        self.transcript.appendPlainText("%s: %s\n" % (label, text))

    def _send(self):
        if self._in_turn:
            return
        text = self.input.toPlainText().strip()
        if not text or len(text) > 8_000:
            self.status.setText("Напишите сообщение до 8000 символов")
            return
        try:
            endpoint, local = validate_endpoint(self.endpoint_input.text())
        except ApiChatError as exc:
            self.status.setText(str(exc))
            return
        if not local and not self.key_input.text().strip():
            self.status.setText("Для внешнего API нужен ключ")
            return
        if not self.model_input.text().strip():
            self.status.setText("Укажите имя модели")
            return
        if not self.consent.isChecked():
            self.status.setText("Подтвердите передачу данных на выбранный адрес")
            return
        if not self._confirm(
                "Отправить запрос на выбранный API?",
                "Адрес: %s\nМодель: %s\n%s\nБудут переданы переписка "
                "ниже и описания инструментов AeroOpt. Ключ отправится "
                "только в заголовке авторизации (в тексте не показан)." % (
                    endpoint, self.model_input.text().strip(),
                    "Локальный HTTP без шифрования." if endpoint.startswith("http:")
                    else "HTTPS-соединение."),
                json.dumps(self._history[1:] + [{"role": "user", "content": text}],
                           ensure_ascii=False, indent=2)):
            return
        self._active_endpoint = endpoint
        self.input.clear()
        self._append("Вы", text)
        self._history.append({"role": "user", "content": text})
        self._rounds = self._calls = 0
        self._in_turn = True
        self.send_button.setEnabled(False)
        self.key_input.setEnabled(False)
        self.model_input.setEnabled(False)
        self.consent.setEnabled(False)
        self._request()

    def _request(self):
        if not self.consent.isChecked():
            self._fail("Нет согласия на отправку данных")
            return
        if self._rounds >= MAX_ROUNDS_PER_TURN:
            self._fail("Лимит обменов с API за одно сообщение. Уточните вопрос.")
            return
        self._rounds += 1
        self.status.setText("Ожидаем ответ API…")
        worker = _ApiRequest(list(self._history), self.key_input.text(),
                             self.model_input.text().strip(),
                             self._active_endpoint, self)
        self._worker = worker
        worker.message.connect(self._received)
        worker.failure.connect(self._fail)
        worker.finished.connect(lambda w=worker: self._worker_finished(w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _worker_finished(self, worker):
        if self._worker is worker:
            self._worker = None

    def _confirm(self, title, explanation, details):
        """Показать ВСЕ аргументы/данные перед действием или отправкой."""
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(660, 440)
        layout = QVBoxLayout(dlg)
        label = QLabel(explanation)
        label.setWordWrap(True)
        layout.addWidget(label)
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setPlainText(details)
        layout.addWidget(preview)
        buttons = QDialogButtonBox(QDialogButtonBox.Yes | QDialogButtonBox.No)
        buttons.button(QDialogButtonBox.No).setDefault(True)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        return dlg.exec_() == QDialog.Accepted

    def _received(self, message):
        calls = message.get("tool_calls", [])
        if not calls:
            text = message.get("content") or "(Пустой ответ API)"
            self._history.append({"role": "assistant", "content": text})
            self._append("Модель", text)
            self._finish()
            return
        if (self._rounds >= MAX_ROUNDS_PER_TURN
                or self._calls + len(calls) > MAX_CALLS_PER_TURN):
            self._fail("Модель запросила слишком много вызовов. Инструменты не выполнены.")
            return
        # Не выполнять ни один вызов при повреждённом формате ответа.
        if any(not isinstance(c, dict) or not isinstance(c.get("id"), str)
               or not c.get("id") for c in calls):
            self._fail("Модель прислала вызов без идентификатора")
            return
        self._history.append(message)
        for call in calls:
            self._calls += 1
            call_id = call["id"]
            try:
                _, name, args = parse_tool_call(call)
            except ApiChatError as exc:
                self._history.append({"role": "tool", "tool_call_id": call_id,
                                      "content": "Отказ: " + str(exc)})
                continue
            preview = json.dumps(args, ensure_ascii=False, indent=2)
            allowed = self._confirm(
                "Разрешить инструмент AeroOpt?",
                "Модель просит выполнить %s. Выполнение может изменить "
                "проект или запустить расчёт. Разрешить?" % name, preview)
            if not allowed:
                result = "Отказ: пользователь запретил выполнение инструмента"
            else:
                try:
                    handler = self.window.mcp_handlers()[name]
                    payload = handler(args)  # UI-поток: диалоги и Qt безопасны
                    result = tool_result(payload)
                    if not self._confirm(
                            "Передать результат в выбранный API?",
                            "Результат %s (%d символов). Отправить на %s?" % (
                                name, len(result), self._active_endpoint), result):
                        result = "Отказ: пользователь запретил передачу результата"
                except Exception:
                    # Не пересылаем текст исключения: в нём могут быть пути/данные.
                    result = "Ошибка выполнения или результат слишком большой для передачи"
            self._history.append({"role": "tool", "tool_call_id": call_id,
                                  "content": result})
            self._append("AeroOpt", "%s: %s" % (
                name, "результат передан с разрешения пользователя"
                if allowed and result.startswith(("{", "["))
                else result))
        self._request()

    def _fail(self, message):
        self.status.setText(message)
        self._append("Ошибка", message)
        self._finish()

    def _finish(self):
        self._in_turn = False
        self.send_button.setEnabled(True)
        self.key_input.setEnabled(True)
        self.model_input.setEnabled(True)
        self.consent.setEnabled(True)
        if self.status.text().startswith("Ожидаем"):
            self.status.setText("Готово к отправке")

    def _clear(self):
        if self._in_turn:
            return
        self._history = [{"role": "system", "content": SYSTEM_TEXT}]
        self.transcript.clear()
        self.status.setText("История удалена из памяти")

    def reject(self):
        if self._in_turn or (self._worker is not None and self._worker.isRunning()):
            self.status.setText("Дождитесь завершения запроса")
            return
        self.key_input.clear()
        self._history.clear()
        super().reject()

    def closeEvent(self, event):
        if self._in_turn or (self._worker is not None and self._worker.isRunning()):
            event.ignore()
            self.status.setText("Дождитесь завершения запроса")
            return
        self.key_input.clear()
        self._history.clear()
        super().closeEvent(event)
