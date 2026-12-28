"""Подключение MCP-клиентов без GUI: конфигурация и диагностика localhost."""
import json
import os
import socket
import sys


def agent_config(install_dir, port=8765, *, frozen=False, python=None):
    """Возвращает (конфиг клиента, сообщение о зависимости).

    В onedir-сборке предпочтителен отдельный консольный AeroOptMCP.exe:
    основной AeroOpt.exe собран --windowed и НЕ имеет stdio для MCP.
    """
    root = os.path.abspath(install_dir)
    executable = os.path.join(root, "AeroOptMCP.exe")
    if frozen and os.path.isfile(executable):
        cmd, args = executable, ["--port", str(int(port))]
        note = "Python не требуется: в папке сборки есть AeroOptMCP.exe."
    else:
        bridge = os.path.join(root, "mcp", "bridge.py")
        if frozen and not os.path.isfile(bridge):
            bridge = os.path.join(root, "_internal", "mcp", "bridge.py")
        if not os.path.isfile(bridge):
            raise FileNotFoundError("mcp/bridge.py не найден в сборке")
        # sys.executable в frozen-сборке — AeroOpt.exe без stdio, НЕ Python.
        cmd, args = python or ("python" if frozen else sys.executable), [
            bridge, "--port", str(int(port))]
        note = ("В сборке нет AeroOptMCP.exe: на машине агента нужен Python 3.9+. "
                "Пересоберите приложение для подключения без Python."
                if frozen else "Запуск из исходников: используется текущий Python.")
    return {"mcpServers": {"aeroopt": {"command": cmd, "args": args}}}, note


def probe_local_mcp(port=8765, timeout=2):
    """Проверяет реальный initialize + tools/list, не вызывая Qt-обработчики.

    Безопасно вызывать из GUI-потока: запросы обрабатывает TCP-поток,
    инструменты приложения не вызываются. Не доказывает импорт конфига
    в конкретный агент и не передаёт данные наружу.
    """
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout) as conn:
            conn.settimeout(timeout)
            stream = conn.makefile("r", encoding="utf-8")
            def request(req):
                conn.sendall((json.dumps(req) + "\n").encode("utf-8"))
                reply = stream.readline()
                if not reply:
                    raise OSError("соединение закрыто")
                return json.loads(reply)
            hello = request({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                             "params": {"protocolVersion": "2024-11-05",
                                        "capabilities": {},
                                        "clientInfo": {"name": "aeroopt-probe", "version": "1"}}})
            if hello.get("result", {}).get("serverInfo", {}).get("name") != "aeroopt":
                raise ValueError("ответил не AeroOpt")
            tools = request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            count = len(tools["result"]["tools"])
            return True, f"Сервер отвечает: initialize + tools/list, {count} инструментов."
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return False, f"MCP недоступен на 127.0.0.1:{port}: {exc}"
