# -*- coding: utf-8 -*-
"""MCP-сервер AeroOpt: протокол, мост и интеграция с окном.

Проверяются: initialize/tools list/call, ошибки протокола, stdio-мост
(mcp/bridge.py) против настоящего TCP-сервера, маршалинг в главный
поток Qt (_McpInvoker). Запуск: python tests/test_mcp.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_passed = 0
_failed = []


def check(name, cond, extra=None):
    global _passed
    if cond:
        _passed += 1
        print("  ✅ %s" % name)
    else:
        _failed.append(name)
        print("  ❌ %s%s" % (name, "" if extra is None else " %s" % (extra,)))


print("== Протокол (unit) ==")
from mcp.server import AeroMcpServer, TOOL_REGISTRY

srv = AeroMcpServer(executor=lambda name, args: {"echo": name, "args": args})

r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"}})
check("initialize отвечает протоколом",
      r["result"]["protocolVersion"] == "2024-11-05"
      and r["result"]["serverInfo"]["name"] == "aeroopt", r)

r = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
tools = r["result"]["tools"]
check("tools/list: %d инструментов" % len(TOOL_REGISTRY),
      len(tools) == len(TOOL_REGISTRY)
      and all("inputSchema" in t for t in tools))
check("ключевые инструменты на месте",
      {"get_status", "build_mesh", "run_solver_point", "run_doe_optimization",
       "add_design_rule", "check_design_rules", "list_results"}
      <= {t["name"] for t in tools})

r = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "get_status", "arguments": {}}})
text = r["result"]["content"][0]["text"]
check("tools/call отдаёт JSON результата", '"echo"' in text and "get_status" in text)

r = srv.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "нет_такого"}})
check("неизвестный инструмент → -32602", r["error"]["code"] == -32602)

r = srv.handle({"jsonrpc": "2.0", "id": 5, "method": "ничего_такого"})
check("неизвестный метод → -32601", r["error"]["code"] == -32601)

check("уведомление без ответа",
      srv.handle({"jsonrpc": "2.0",
                  "method": "notifications/initialized"}) is None)

check("битый JSON → -32700",
      "-32700" in (srv.handle_line("{битый") or ""))

# обработчик упал → isError, а не краш сервера
srv2 = AeroMcpServer(executor=lambda *a: 1 / 0)
srv2.handle({"jsonrpc": "2.0", "id": 8, "method": "initialize"})
r = srv2.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                 "params": {"name": "get_status"}})
check("исключение обработчика → isError",
      r["result"].get("isError") is True)

print("== stdio-мост против TCP-сервера (end-to-end) ==")
from ui.main_window import McpTcpServer


class FakeInvoker:
    """Без Qt: выполняет инструменты сразу (для проверки транспорта)."""

    def __init__(self):
        self.calls = []

    def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "get_status":
            return {"project": "тест", "bodies": [], "mcp": "1.0"}
        return {"tool": name, "ok": True}


import socket as _socket
with _socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]

inv = FakeInvoker()
tcp = McpTcpServer(inv, "127.0.0.1", free_port)
tcp.start()
time.sleep(0.6)
check("TCP-сервер поднялся", tcp.is_alive() and tcp.port == free_port)

env = dict(os.environ)
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
proc = subprocess.Popen(
    [sys.executable, os.path.join(root, "mcp", "bridge.py"),
     "--port", str(free_port)],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    stderr=subprocess.PIPE, text=True, encoding="utf-8", cwd=root)

def rpc(payload):
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    return json.loads(line) if line.strip() else None

try:
    r = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    check("мост: initialize", r["result"]["serverInfo"]["name"] == "aeroopt", r)
    from mcp.connection import probe_local_mcp
    ok, message = probe_local_mcp(free_port, timeout=2)
    check("диагностика отвечает при подключённом агенте", ok, message)
    proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                 "method": "notifications/initialized"}) + "\n")
    proc.stdin.flush()
    r = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "get_status"}})
    check("мост: tools/call доехал до сервера",
          "тест" in r["result"]["content"][0]["text"], r)
    check("инструмент выполнен на фасаде", ("get_status", {}) in inv.calls)
    r = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "run_solver_point",
                        "arguments": {"aoa": 4.5}}})
    check("мост: аргументы переданы", inv.calls[-1] == ("run_solver_point",
                                                        {"aoa": 4.5}), inv.calls[-1])
finally:
    try:
        proc.stdin.close()
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    tcp.stop()
    tcp.join(timeout=2)
    check("TCP-сервер остановлен", not tcp.is_alive())

print("== Маршалинг в главный поток Qt ==")
try:
    from PyQt5.QtCore import QCoreApplication, QEventLoop, QTimer
    _app = QCoreApplication.instance() or QCoreApplication([])
    from ui.main_window import _McpInvoker

    from PyQt5.QtCore import QObject as _QObject

    class Host(_QObject):
        def handler(self, args):
            return {"got": args}

    host = Host()
    inv2 = _McpInvoker(host)
    # connect напрямую к слоту-лямбде: queued из другого потока → главный
    inv2.trigger.connect(lambda payload, q: q.put(host.handler(payload["args"])))
    # из основного потока emission — direct; для проверки queue-механики
    # достаточно dispatch без additional event loop.
    res = inv2.dispatch("x", {"v": 42})
    check("dispatch вернул результат обработчика", res == {"got": {"v": 42}}, res)
except Exception as e:
    check("маршалинг Qt", False, e)

print()
print("Пройдено: %d" % _passed)
if _failed:
    print("ПРОВАЛЕНО: %d -> %s" % (len(_failed), _failed))
    raise SystemExit(1)
print("ВСЕ ПРОВЕРКИ MCP ПРОЙДЕНЫ")
