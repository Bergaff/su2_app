# -*- coding: utf-8 -*-
"""MCP-сервер AeroOpt: управление приложением извне ИИ-агентами.

Model Context Protocol (JSON-RPC 2.0, newline-delimited). Агенты
(Claude, DeepSeek и любые MCP-клиенты) подключаются через stdio-мост
:mod:`mcp.bridge`, который форвардит сообщения в работающее приложение
по TCP на 127.0.0.1 (наружу порт не открывается).

Реализация без внешних зависимостей: инструменты регистрируются
декоратором, транспорт — TCP в приложении и stdio в мосте.
"""
from .server import AeroMcpServer, TOOL_REGISTRY
from .bridge import main as bridge_main

__all__ = ["AeroMcpServer", "TOOL_REGISTRY", "bridge_main"]
