"""Проверка порта и конфигурации без Python для Windows-сборки."""
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path

from mcp.connection import agent_config, probe_local_mcp
from mcp.server import AeroMcpServer, TOOL_REGISTRY
from build_exe import bridge_build_command


class ConnectionTests(unittest.TestCase):
    def test_config_picks_bundled_bridge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'mcp').mkdir()
            (root/'mcp'/'bridge.py').write_text('pass')
            cfg, note = agent_config(str(root), 8765, frozen=True, python='python')
            self.assertEqual(cfg['mcpServers']['aeroopt']['command'], 'python')
            self.assertIn('Python', note)
            (root/'AeroOptMCP.exe').write_bytes(b'test')
            cfg, note = agent_config(str(root), 8766, frozen=True, python='python')
            self.assertEqual(cfg['mcpServers']['aeroopt']['command'],
                             str(root/'AeroOptMCP.exe'))
            self.assertEqual(cfg['mcpServers']['aeroopt']['args'], ['--port','8766'])
            self.assertIn('не требуется', note)
            cmd = bridge_build_command(str(root))
            self.assertIn('--onefile', cmd)
            self.assertIn('--console', cmd)
            self.assertNotIn('--windowed', cmd)

    def test_actual_handshake_and_offline(self):
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                engine = AeroMcpServer()
                for line in self.rfile:
                    reply = engine.handle_line(line.decode('utf-8'))
                    if reply:
                        self.wfile.write((reply+'\n').encode('utf-8'))
                        self.wfile.flush()
        with socketserver.TCPServer(('127.0.0.1', 0), Handler) as server:
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            ok, message = probe_local_mcp(port)
            self.assertTrue(ok, message)
            self.assertIn(str(len(TOOL_REGISTRY)), message)
            server.shutdown()
        ok, message = probe_local_mcp(port, timeout=.2)
        self.assertFalse(ok, message)


if __name__ == '__main__':
    unittest.main()
