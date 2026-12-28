"""Универсальный OpenAI-compatible Chat Completions поверх MCP-инструментов.

Ключи не пишутся в проект, конфиг или логи. Внешние адреса — только HTTPS;
HTTP допускается исключительно на loopback. Редиректы запрещены.
"""
from __future__ import annotations

import ipaddress
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request

from mcp.server import TOOL_REGISTRY

API_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_MODEL = "deepseek-v4-flash"
PROVIDER_PRESETS = {
    "DeepSeek": (API_URL, DEFAULT_MODEL),
    "OpenAI": ("https://api.openai.com/v1/chat/completions", "gpt-4.1-mini"),
    "Локальный OpenAI-совместимый (Ollama)": (
        "http://127.0.0.1:11434/v1/chat/completions", "llama3.2"),
    "Другой OpenAI-совместимый API": ("", ""),
}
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


def validate_endpoint(endpoint):
    """Только явный Chat Completions URL; никакой подстановки адреса извне."""
    if (not isinstance(endpoint, str) or not endpoint or len(endpoint) > 2048
            or endpoint != endpoint.strip() or any(ord(c) < 32 for c in endpoint)):
        raise ApiChatError("Укажите полный адрес API без управляющих символов")
    try:
        url = urllib.parse.urlsplit(endpoint)
        host, port = url.hostname, url.port
    except ValueError:
        raise ApiChatError("Некорректный адрес API") from None
    if (url.scheme not in ("http", "https") or not host
            or url.username is not None or url.password is not None
            or url.query or url.fragment or not url.netloc
            or port == 0 or not url.path.rstrip("/").endswith("/chat/completions")):
        raise ApiChatError("Нужен полный URL .../chat/completions без логина, параметров и фрагмента")
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host.lower() == "localhost"
    if url.scheme == "http" and not local:
        raise ApiChatError("Внешний API должен использовать HTTPS; HTTP разрешён только на localhost")
    return urllib.parse.urlunsplit((url.scheme, url.netloc,
                                    url.path.rstrip("/"), "", "")), local


def send_chat(messages, api_key, model=DEFAULT_MODEL, *, endpoint=API_URL, opener=None):
    """Один запрос OpenAI-compatible API; инструменты здесь не исполняются."""
    url, local = validate_endpoint(endpoint)
    if not isinstance(api_key, str) or any(char in api_key for char in "\r\n"):
        raise ApiChatError("API-ключ не должен содержать переносы строк")
    if not api_key.strip() and not local:
        raise ApiChatError("Для внешнего API нужен ключ; без ключа разрешён только localhost")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", model):
        raise ApiChatError("Недопустимое имя модели")
    if not isinstance(messages, list) or not messages:
        raise ApiChatError("Чат пуст")
    body = json.dumps({"model": model, "messages": messages, "stream": False,
                       "tools": api_tools(), "tool_choice": "auto",
                       "max_tokens": 2048}, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_HISTORY_BYTES:
        raise ApiChatError("Чат слишком длинный: очистите историю перед отправкой")
    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = "Bearer " + api_key.strip()
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers=headers)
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
        raise ApiChatError("API вернул HTTP %d; проверьте ключ, доступ и модель" % exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ApiChatError("Нет соединения с API (%s)" % type(exc).__name__) from None
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        if isinstance(exc, ApiChatError):
            raise
        raise ApiChatError("API вернул ответ неожиданного формата") from None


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
