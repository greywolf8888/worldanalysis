import io
import json
from email.message import Message
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from native_reader import ReaderLaunchError
from server import BASE, Handler, RequestError


class NativeReaderEndpointTest(unittest.TestCase):
    def handler(self, body, *, origin='http://127.0.0.1:8772'):
        handler = object.__new__(Handler)
        raw = json.dumps(body).encode('utf-8')
        headers = Message()
        headers['Origin'] = origin
        headers['Sec-Fetch-Site'] = 'same-origin'
        headers['Content-Type'] = 'application/json'
        headers['Content-Length'] = str(len(raw))
        handler.headers = headers
        handler.rfile = io.BytesIO(raw)
        handler.send = Mock()
        self.local = Mock()
        handler.server = SimpleNamespace(authority='127.0.0.1:8772', confirmation_enabled=True,
                                         path_workspace=BASE, snapshot=Mock())
        handler.server.snapshot.get.return_value = (None, None, self.local, False)
        return handler

    def test_cross_origin_is_rejected_before_resolving_a_reader(self):
        handler = self.handler({'href': 'registered'}, origin='http://localhost:8772')
        with patch('native_reader.open_obsidian') as launch, self.assertRaises(RequestError) as rejected:
            handler.open_textbook()
        self.assertEqual(rejected.exception.code, 403)
        self.local.textbook_reader.assert_not_called()
        launch.assert_not_called()

    def test_supplied_path_cannot_bypass_project_reader_validation(self):
        handler = self.handler({'href': 'obsidian://open?path=outside'})
        self.local.textbook_reader.side_effect = ValueError('unregistered')
        with (patch('server.os.name', 'nt'), patch('native_reader.open_obsidian') as launch,
              self.assertRaises(RequestError) as rejected):
            handler.open_textbook()
        self.assertEqual(rejected.exception.code, 422)
        self.assertIn('教材位置', rejected.exception.msg)
        launch.assert_not_called()

    def test_batch_reader_identity_and_native_launch_result(self):
        request_id = 'transfer-' + 'a' * 40
        handler = self.handler({'request_id': request_id, 'item_rank': 2})
        request = {'record_id': request_id}
        path = BASE / '正式教材.md'
        self.local.batch_reader.return_value = path
        with (patch('server.os.name', 'nt'), patch('server.read_record', return_value=(request, None)),
              patch('native_reader.open_obsidian', return_value='window_seen') as launch):
            handler.open_textbook()
        self.local.batch_reader.assert_called_once_with(BASE, request, 2)
        launch.assert_called_once_with(path)
        handler.send.assert_called_once_with(202, {'state': 'window_seen'})

    def test_launch_failure_gives_a_useful_message(self):
        handler = self.handler({'href': 'registered'})
        with (patch('server.os.name', 'nt'),
              patch('native_reader.open_obsidian', side_effect=ReaderLaunchError('请检查 Obsidian 安装。')),
              self.assertRaises(RequestError) as rejected):
            handler.open_textbook()
        self.assertEqual((rejected.exception.code, rejected.exception.msg), (422, '请检查 Obsidian 安装。'))
        handler.send.assert_not_called()
