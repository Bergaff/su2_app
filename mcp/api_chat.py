"""Прямой DeepSeek Chat Completions API поверх существующих инструментов MCP.

Никаких ключей в проекте, MCP-конфиге, логах или истории. Транспорт HTTPS
строго фиксирован; вызывающая сторона должна показать пользователю и
подтвердить каждый вызов инструмента и отправку его результата наружу.
"""
from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request

from mcp.server import TOOL_REGISTRY

API_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_MODEL = "deepseek-v4-flash"
MAX_HISTORY_BYTES = 96_000
MAX_RESULT_CHARS = 12_000
MAX_CALLS_PER_TURN = 5
MAX_ROUNDS_PER_TURN = 3


class ApiChatError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None  # никогда не отправлять Authorization на другой адрес


def api_tools():
    """Тот же реестр, что у MCP, без второго набора инструментов."""
    return [{"type": "function", "function": {
        "name": name, "description": spec["description"],
        "parameters": spec["schema"]}}
        for name, spec in TOOL_REGISTRY.items()]


def send_chat(messages, api_key, model=DEFAULT_MODEL, *, opener=None):
    """Один HTTPS-запрос; никакого исполнения инструментов в сетевом потоке."""
    if not isinstance(api_key, str) or not api_key.strip() or any(
            char in api_key for char in "\r\n"):
        raise ApiChatError("Нужен действующий API-ключ без переносов строк")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", model):
        raise ApiChatError("Недопустимое имя модели")
    if not isinstance(messages, list) or not messages:
        raise ApiChatError("Чат пуст")
    body = json.dumps({"model": model, "messages": messages, "stream": False,
                       "tools": api_tools(), "tool_choice": "auto",
                       "max_tokens": 2048}, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_HISTORY_BYTES:
        raise ApiChatError("Чат слишком длинный: очистите историю перед отправкой")
    request = urllib.request.Request(
        API_URL, data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + api_key.strip()})
    try:
        transport = opener or urllib.request.build_opener(_NoRedirect())
        with transport.open(request, timeout=60) as response:
            # Лимит на размер ответа защищает GUI от неожиданного объёма.
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ApiChatError("Слишком большой ответ API")
        data = json.loads(raw)
        message = data["choices"][0]["message"]
        if not isinstance(message, dict) or not isinstance(message.get("content"), (str, type(None))):
            raise ValueError("Некорректный формат сообщения")
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list):
            raise ValueError("Некорректный формат вызовов инструментов")
        return {"role": "assistant", "content": message.get("content") or "",
                **({"tool_calls": calls} if calls else {})}
    except urllib.error.HTTPError as exc:
        # Не показываем тело HTTP-ошибки: сервис/прокси может вернуть секреты.
        raise ApiChatError("DeepSeek API вернул HTTP %d; проверьте ключ, баланс и модель" % exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ApiChatError("Нет соединения с DeepSeek API (%s)" % type(exc).__name__) from None
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        if isinstance(exc, ApiChatError):
            raise
        raise ApiChatError("DeepSeek API вернул ответ неожиданного формата") from None


def _reject_constant(value):
    raise ValueError("Неконечное число: " + value)


def parse_tool_call(call):
    """Не доверять аргументам модели; разрешены только зарегистрированные инструменты."""
    if not isinstance(call, dict) or call.get("type") != "function":
        raise ApiChatError("Неизвестный тип вызова инструмента")
    call_id = call.get("id")
    function = call.get("function")
    if not isinstance(call_id, str) or not call_id or not isinstance(function, dict):
        raise ApiChatError("Нет идентификатора или описания вызова")
    name = function.get("name")
    if not isinstance(name, str) or name not in TOOL_REGISTRY:
        raise ApiChatError("Инструмент не зарегистрирован в AeroOpt")
    raw = function.get("arguments", "{}")
    if not isinstance(raw, str) or len(raw) > 16_000:
        raise ApiChatError("Некорректные или слишком длинные аргументы")
    try:
        args = json.loads(raw, parse_constant=_reject_constant)
    except ValueError:
        raise ApiChatError("Аргументы инструмента — не JSON") from None
    if not isinstance(args, dict):
        raise ApiChatError("Аргументы инструмента должны быть объектом")
    schema = TOOL_REGISTRY[name]["schema"]
    if not set(schema.get("required", ())).issubset(args):
        raise ApiChatError("Не хватает обязательных аргументов инструмента")
    properties = schema.get("properties", {})
    for field, value in args.items():
        if field not in properties:
            raise ApiChatError("Неизвестный аргумент инструмента: " + field)
        spec = properties[field]
        typ = spec.get("type")
        if ((typ == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))))
                or (typ == "integer" and (isinstance(value, bool) or not isinstance(value, int)))
                or (typ == "string" and not isinstance(value, str))
                or (typ == "boolean" and not isinstance(value, bool))
                or (typ == "array" and not isinstance(value, list))):
            raise ApiChatError("Неверный тип аргумента: " + field)
        if isinstance(value, float) and not math.isfinite(value):
            raise ApiChatError("Неконечное значение: " + field)
        if "enum" in spec and value not in spec["enum"]:
            raise ApiChatError("Недопустимое значение: " + field)
    return call_id, name, args


def tool_result(payload):
    """Короткая JSON-строка для внешнего API; полный результат — только в GUI."""
    text = json.dumps(payload, ensure_ascii=False, default=str, allow_nan=False)
    if len(text) > MAX_RESULT_CHARS:
        raise ApiChatError("Результат слишком большой для отправки через API")
    return text
