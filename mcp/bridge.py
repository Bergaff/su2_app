# -*- coding: utf-8 -*-
"""stdio-мост: подключение ИИ-агентов к работающему AeroOpt.

MCP-клиенты (Claude Desktop, DeepSeek, Cline, …) запускают локальный
процесс и общаются с ним по stdio (newline-delimited JSON-RPC). Этот
скрипт — тот самый процесс: он транслирует свои stdio-сообщения в TCP
сокет запущенного AeroOpt (127.0.0.1, порт задаётся) и обратно.

Включите сервер в AeroOpt: меню «ИИ (MCP)» → «Запустить сервер».
Пример конфига для агента:

    {"mcpServers": {"aeroopt": {
        "command": "python",
        "args": ["C:/su2_app/mcp/bridge.py", "--port", "8765"]}}}

Запуск:  python mcp/bridge.py [--host 127.0.0.1] [--port 8765]
"""
import argparse
import json
import socket
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="AeroOpt MCP stdio-мост: агент ↔ AeroOpt")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        server.connect((args.host, args.port))
    except OSError as exc:
        # Агент получил понятную ошибку вместо тишины: AeroOpt не запущен
        # или сервер выключен.
        sys.stdout.write(json.dumps({
            "jsonrpc": "2.0", "id": None,
            "error": {"code": -32000, "message":
                      "AeroOpt недоступен на %s:%d (%s). Запустите "
                      "AeroOpt и включите MCP-сервер в меню «ИИ (MCP)»."
                      % (args.host, args.port, exc)}}) + "\n")
        sys.stdout.flush()
        return 1

    sock_file = server.makefile("r", encoding="utf-8", newline="\n")
    # Читаем stdin построчно; каждый запрос ждёт ответ от приложения.
    # Ответы с сервера приходят в порядке запросов (соединение одно,
    # обработка последовательная) — это упрощает и клиент, и сервер.
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            server.sendall((line + "\n").encode("utf-8"))
            # MCP notifications (нет id) не получают ответа. Иначе мост
            # зависал после notifications/initialized и блокировал tools/list.
            if isinstance(request, dict) and "id" not in request:
                continue
            reply = sock_file.readline()
            if not reply:
                raise OSError("AeroOpt закрыл соединение")
        except (OSError, ValueError) as exc:
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32000,
                          "message": "Соединение с AeroOpt потеряно: %s" % exc}}) + "\n")
            sys.stdout.flush()
            return 1
        if reply:
            sys.stdout.write(reply if reply.endswith("\n") else reply + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
