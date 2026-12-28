# -*- coding: utf-8 -*-
"""Ядро MCP-сервера AeroOpt: протокол и регистр инструментов.

Model Context Protocol — JSON-RPC 2.0, сообщения разделяются переводом
строки (stdio-транспорт спецификации MCP). Этот модуль не знает ни о Qt,
ни о сокетах: :class:`AeroMcpServer` принимает dict-запросы и возвращает
dict-ответы, транспорт (TCP-поток в приложении, stdio в мосте) выше.

Инструменты описаны в :data:`TOOL_REGISTRY` (имя → {description, schema,
long_op}). Сами обработчики привязывает приложение: каждый инструмент
однозначно мапится на метод MainWindow ``_mcp_<имя>(args) -> dict``.
Долгие операции (построение сетки, расчёт) запускаются как кнопки —
не блокируя поток, возвращают ``{"started": true}``; состояние опрашивается
``get_status``/``get_doe_status``.
"""

from __future__ import annotations

import json
import traceback

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "aeroopt", "version": "1.0.0"}

TOOL_REGISTRY = {
    "get_status": {
        "description": "Состояние AeroOpt: проект, тела, сетка, расчёт, "
                       "последние результаты.",
        "schema": {"type": "object", "properties": {}},
    },
    "list_results": {
        "description": "Таблица результатов расчётов (AoA, Cl, Cd, Cm, K, "
                       "сходимость).",
        "schema": {"type": "object", "properties": {}},
    },
    "get_log_tail": {
        "description": "Последние строки журнала приложения.",
        "schema": {"type": "object", "properties": {
            "n": {"type": "integer", "description": "Сколько строк, 1..500"}}},
    },
    "set_flight_conditions": {
        "description": "Задать условия полёта: скорость (м/с), высота (м), "
                       "угол атаки (°).",
        "schema": {"type": "object", "properties": {
            "speed": {"type": "number"}, "altitude": {"type": "number"},
            "aoa": {"type": "number"}}},
    },
    "list_design_rules": {
        "description": "Текущий набор правил проектирования.",
        "schema": {"type": "object", "properties": {}},
    },
    "add_design_rule": {
        "description": "Добавить правило проектирования (цель/ограничение): "
                       "параметр, оператор, значение, жёсткость. "
                       "Параметры: span, chord_root, chord_tip, sweep, "
                       "twist, aspect_ratio, taper_ratio, area, mass, "
                       "cl, cd, cm, k, mach, reynolds. Единицы — базовые "
                       "(м, °, м², кг).",
        "schema": {"type": "object", "properties": {
            "name": {"type": "string"},
            "parameter": {"type": "string"},
            "operator": {"type": "string",
                         "enum": ["<=", ">=", "<", ">", "==", "!=", "BETWEEN"]},
            "value": {"description": "число или [min, max] для BETWEEN"},
            "severity": {"type": "string",
                         "enum": ["Жёсткое", "Мягкое", "Информ."]},
            "rule_type": {"type": "string",
                          "enum": ["Геометрия", "Аэродинамика", "Прочее"]},
        }, "required": ["name", "parameter", "operator", "value"]},
    },
    "remove_design_rule": {
        "description": "Удалить правило по имени.",
        "schema": {"type": "object", "properties": {
            "name": {"type": "string"}}, "required": ["name"]},
    },
    "check_design_rules": {
        "description": "Проверить текущую геометрию по правилам (штраф, "
                       "нарушения).",
        "schema": {"type": "object", "properties": {}},
    },
    "build_mesh": {
        "description": "Запустить построение расчётной сетки (как кнопка "
                       "«Построить»). Долгая операция: возвращается сразу.",
        "schema": {"type": "object", "properties": {}},
    },
    "run_solver_point": {
        "description": "Запустить расчёт точки (как кнопка «Запуск»); "
                       "aoa — необязательный угол атаки. Долгая операция.",
        "schema": {"type": "object", "properties": {
            "aoa": {"type": "number"}}},
    },
    "run_doe_optimization": {
        "description": "Запустить перебор вариантов/оптимизацию по таблице "
                       "и правилам. Долгая операция.",
        "schema": {"type": "object", "properties": {}},
    },
    "set_wing_geometry": {
        "description": "Установить размеры параметрического крыла: span, chord_root, chord_tip (м), sweep, twist (град), naca (код). Только параметры; для создания вызовите generate_wing.",
        "schema": {"type": "object", "properties": {
            "span": {"type": "number"}, "chord_root": {"type": "number"},
            "chord_tip": {"type": "number"}, "sweep": {"type": "number"},
            "twist": {"type": "number"}, "naca": {"type": "string"}}},
    },
    "set_flap_geometry": {
        "description": "Установить закрылок: enabled, kind=plain/slotted, angle (°), slide (доля хорды), span_end (доля полуразмаха), chord (доля хорды), gap/radius/min_te (м), hinge (0..1 по толщине). Затем generate_wing. Для щели проверьте итоговую сетку.",
        "schema": {"type": "object", "properties": {
            "enabled": {"type": "boolean"}, "kind": {"type": "string", "enum": ["plain", "slotted"]},
            "angle": {"type": "number"}, "slide": {"type": "number"},
            "span_end": {"type": "number"}, "chord": {"type": "number"},
            "gap": {"type": "number"}, "radius": {"type": "number"},
            "min_te": {"type": "number"}, "hinge": {"type": "number"}}},
    },
    "generate_wing": {
        "description": "Создать замкнутое крыло с физически вырезанным закрылком и проверками пересечения; сетка/расчёт отдельно через build_mesh/run_solver_point.",
        "schema": {"type": "object", "properties": {}},
    },
    "set_optimization_points": {
        "description": "Заменить таблицу точек: [{name, aoa, weight, target_cl, target_k, speed_kmh, altitude_m, mass_kg, flap_angle, flap_slide, flap_kind}]. Пропущенные поля наследуют условия проекта. Масса даёт CL_min=mg/(qS); каждое положение закрылка получает свою геометрию и сетку.",
        "schema": {"type": "object", "properties": {
            "points": {"type": "array", "items": {"type": "object"}}}, "required": ["points"]},
    },
    "get_optimization_points": {
        "description": "Прочитать точки и физические цели CL для указанных масс и скоростей.",
        "schema": {"type": "object", "properties": {}},
    },
    "get_geometry_report": {
        "description": "Состояние тел, замкнутость оболочек и проектный зазор механизации; проверка CFD-сетки отдельно.",
        "schema": {"type": "object", "properties": {}},
    },
    "load_measurements_csv": {
        "description": "Открыть диалог выбора CSV на компьютере с AeroOpt (пользователь сам выбирает файл). Столбцы: aoa, speed_kmh или speed_m_s, cl/cd/cm; опционально altitude_m, flap_angle, uncertainty_cl/cd/cm, geometry_ref, source. Результат проекта хранится отдельно от экспериментальных точек.",
        "schema": {"type": "object", "properties": {}},
    },
    "get_measurements": {
        "description": "Прочитать загруженные пользователем измерения и их источник для анализа агентом.",
        "schema": {"type": "object", "properties": {}},
    },
    "compare_measurements": {
        "description": "Сопоставить опытные точки и расчёт по AoA/скорости/высоте/углу закрылка без интерполяции. measurements — список объектов или csv_text — текст CSV; при отсутствии используются загруженные в проект измерения. Даёт дельты, RMSE, неопределённость и флаги качества; не сертификация CFD.",
        "schema": {"type": "object", "properties": {
            "measurements": {"type": "array", "items": {"type": "object"}},
            "csv_text": {"type": "string"},
            "aoa_tolerance": {"type": "number"},
            "speed_tolerance": {"type": "number"}}},
    },
    "get_doe_status": {
        "description": "Статус перебора/оптимизации и строки результатов.",
        "schema": {"type": "object", "properties": {}},
    },
}


class AeroMcpServer:
    """JSON-RPC/MCP-диспетчер. ``executor(name, args)`` — обработчик,
    предоставленный приложением (или None → инструменты недоступны)."""

    def __init__(self, executor=None):
        self.executor = executor
        self.initialized = False

    # ------------------------------------------------------------------
    def _rpc_error(self, req_id, code, message):
        return {"jsonrpc": "2.0", "id": req_id,
                "error": {"code": code, "message": message}}

    def _rpc_result(self, req_id, result):
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _tools_payload(self):
        return [{"name": name, "description": spec["description"],
                 "inputSchema": spec["schema"]}
                for name, spec in TOOL_REGISTRY.items()]

    # ------------------------------------------------------------------
    def handle(self, request):
        """Обрабатывает dict-запрос, возвращает dict-ответ (или None для
        уведомлений). Ошибки обработчиков уходят в JSON-RPC error —
        агент видит текст исключения, приложение не падает."""
        try:
            return self._handle(request)
        except Exception as exc:
            return self._rpc_error(
                request.get("id"), -32603,
                "Внутренняя ошибка: %s" % exc)

    def _handle(self, request):
        if not isinstance(request, dict):
            return self._rpc_error(None, -32600, "Запрос не является объектом")
        method = request.get("method")
        req_id = request.get("id")
        if method is None:
            return None                      # уведомление — без ответа
        params = request.get("params") or {}

        if method == "initialize":
            self.initialized = True
            return self._rpc_result(req_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": dict(SERVER_INFO),
            })
        if method == "notifications/initialized":
            return None
        if method == "ping":
            return self._rpc_result(req_id, {})

        if not self.initialized:
            return self._rpc_error(
                req_id, -32002, "Сначала вызовите initialize")

        if method == "tools/list":
            return self._rpc_result(req_id, {"tools": self._tools_payload()})

        if method == "tools/call":
            name = (params or {}).get("name")
            args = (params or {}).get("arguments") or {}
            if name not in TOOL_REGISTRY:
                return self._rpc_error(
                    req_id, -32602,
                    "Неизвестный инструмент: %r. Доступны: %s"
                    % (name, ", ".join(TOOL_REGISTRY)))
            if self.executor is None:
                return self._rpc_result(req_id, {
                    "content": [{"type": "text",
                                 "text": "Приложение AeroOpt не подключено: "
                                         "запустите AeroOpt и включите "
                                         "MCP-сервер в меню «ИИ (MCP)»."}],
                    "isError": True})
            try:
                payload = self.executor(name, args)
                if not isinstance(payload, dict):
                    payload = {"result": payload}
            except Exception as exc:
                return self._rpc_result(req_id, {
                    "content": [{"type": "text",
                                 "text": "Ошибка инструмента %s: %s\n%s"
                                         % (name, exc,
                                            traceback.format_exc(limit=3))}],
                    "isError": True})
            text = json.dumps(payload, ensure_ascii=False, default=str)
            return self._rpc_result(req_id, {
                "content": [{"type": "text", "text": text}]})

        if str(method).startswith("notifications/"):
            return None
        return self._rpc_error(req_id, -32601,
                               "Метод не найден: %r" % method)

    # ------------------------------------------------------------------
    def handle_line(self, line):
        """Строка JSON → строка JSON (None → уведомление без ответа)."""
        line = (line or "").strip()
        if not line:
            return None
        try:
            request = json.loads(line)
        except ValueError as exc:
            return json.dumps(
                self._rpc_error(None, -32700, "Некорректный JSON: %s" % exc),
                ensure_ascii=False)
        reply = self.handle(request)
        if reply is None:
            return None
        return json.dumps(reply, ensure_ascii=False, default=str)
