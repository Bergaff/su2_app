"""Прямой API-чат: фиксация HTTPS, единый MCP-реестр и запреты на автодействия."""
import io
import json
import unittest
import urllib.error
from unittest.mock import Mock

from mcp.api_chat import (API_URL, ApiChatError, api_tools, parse_tool_call,
                          send_chat, tool_result, validate_endpoint)
from mcp.server import TOOL_REGISTRY


class ApiChatTests(unittest.TestCase):
    def test_transport_does_not_put_secret_in_body(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size):
                return json.dumps({'choices': [{'message': {
                    'role': 'assistant', 'content': None,
                    'tool_calls': [{'id': 'call-1', 'type': 'function',
                                    'function': {'name': 'get_status', 'arguments': '{}'}}]}}]}).encode()
        opener = Mock()
        opener.open.return_value = Response()
        message = send_chat([{'role': 'user', 'content': 'Привет'}],
                            'secret-key', opener=opener)
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, API_URL)
        self.assertEqual(req.get_method(), 'POST')
        self.assertEqual(req.get_header('Authorization'), 'Bearer secret-key')
        body = json.loads(req.data)
        self.assertNotIn('secret-key', str(body))
        self.assertEqual({tool['function']['name'] for tool in body['tools']},
                         set(TOOL_REGISTRY))
        self.assertEqual(message['tool_calls'][0]['id'], 'call-1')
        self.assertEqual(len(api_tools()), len(TOOL_REGISTRY))

    def test_custom_https_and_keyless_loopback(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size):
                return b'{"choices":[{"message":{"content":"ok"}}]}'
        opener = Mock()
        opener.open.return_value = Response()
        custom = 'https://example.net/v1/chat/completions'
        self.assertEqual(validate_endpoint(custom), (custom, False))
        self.assertEqual(send_chat([{'role': 'user', 'content': 'a'}], 'key',
                                   'model-custom', endpoint=custom,
                                   opener=opener)['content'], 'ok')
        self.assertEqual(opener.open.call_args.args[0].full_url, custom)
        local = 'http://127.0.0.1:11434/v1/chat/completions'
        send_chat([{'role': 'user', 'content': 'a'}], '', 'local-model',
                  endpoint=local, opener=opener)
        self.assertIsNone(opener.open.call_args.args[0].get_header('Authorization'))
        self.assertEqual(opener.open.call_args.args[0].full_url, local)
        with self.assertRaises(ApiChatError):
            send_chat([{'role': 'user', 'content': 'a'}], '',
                      endpoint=custom, opener=opener)
        self.assertEqual(opener.open.call_count, 2)

    def test_reject_unsafe_endpoints(self):
        for url in ('http://example.com/v1/chat/completions',
                    'http://localhost.evil/v1/chat/completions',
                    'https://user:pass@example.com/v1/chat/completions',
                    'https://example.com/v1/chat/completions?key=x',
                    'https://example.com/v1/models',
                    'file:///tmp/chat/completions',
                    'https://example.com/v1/chat/completions#secret',
                    'https://example.com/v1/chat/completions\nX: x'):
            with self.subTest(url=url), self.assertRaises(ApiChatError):
                validate_endpoint(url)

    def test_tool_calls_strictly_validated(self):
        good = {'id': 'abc', 'type': 'function',
                'function': {'name': 'compare_measurements',
                             'arguments': '{"measurements": []}'}}
        self.assertEqual(parse_tool_call(good), ('abc', 'compare_measurements',
                                                 {'measurements': []}))
        for bad in [dict(good, function={'name': 'unregistered', 'arguments': '{}'}),
                    dict(good, function={'name': 'get_status', 'arguments': '{'}),
                    dict(good, function={'name': 'get_status',
                                         'arguments': '{"unknown":1}'}),
                    dict(good, function={'name': 'set_flight_conditions',
                                         'arguments': '{"speed":"fast"}'})]:
            with self.subTest(bad=bad), self.assertRaises(ApiChatError):
                parse_tool_call(bad)
        self.assertIn('cl', tool_result({'cl': 0.5}))
        with self.assertRaises(ApiChatError):
            tool_result({'value': 'x'*13000})

    def test_http_error_does_not_echo_server_body_or_key(self):
        error = urllib.error.HTTPError(API_URL, 401, 'secret-key', {},
                                       io.BytesIO(b'secret-key: invalid'))
        opener = Mock()
        opener.open.side_effect = error
        with self.assertRaises(ApiChatError) as caught:
            send_chat([{'role': 'user', 'content': 'a'}], 'secret-key',
                      opener=opener)
        self.assertNotIn('secret-key', str(caught.exception))
        self.assertIn('401', str(caught.exception))
        with self.assertRaises(ApiChatError):
            send_chat([{'role': 'user', 'content': 'a'}], 'a\nBearer bad',
                      opener=opener)
        opener.open.assert_called_once()


if __name__ == '__main__':
    unittest.main()
