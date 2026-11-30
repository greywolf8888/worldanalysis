import json
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[4] / '_tools'))

from dsh_dedicated import DOWNLOAD_FIXTURE_URL, native_download_events
from dsh_download_receipt import download_provider
import dsh_dedicated


class NativeDownloadRunnerTest(unittest.TestCase):
    def setUp(self):
        self.browser = 'browser:original'
        self.sample = Path(__file__).parent / 'confirmed-sample.txt'
        self.events = [
            {'type': 'tool/call', 'callId': 'browser', 'tool': 'dsh_browser_session'},
            {'type': 'tool/result', 'callId': 'browser',
             'text': f'Session {self.browser}\n* tab:original {DOWNLOAD_FIXTURE_URL}'},
            {'type': 'tool/call', 'callId': 'save', 'tool': 'dsh_browser_download', 'arguments': json.dumps({
                'url': DOWNLOAD_FIXTURE_URL + 'sample.txt', 'savePath': str(self.sample)})},
            {'type': 'tool/result', 'callId': 'save', 'text': f'Downloaded to {self.sample}.'},
        ]

    def test_exact_browser_tool_and_saved_target(self):
        native_download_events(self.events, self.browser, self.sample)

    def test_claims_without_the_original_tool_result_are_rejected(self):
        for changed in (
            {**self.events[3], 'callId': 'another-call'},
            {**self.events[3], 'isError': True},
            {**self.events[3], 'text': 'Downloaded to another-file.'},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                native_download_events(self.events[:3] + [changed], self.browser, self.sample)
        wrapped = {**self.events[2], 'tool': 'run_code'}
        with self.assertRaises(ValueError):
            native_download_events(self.events[:2] + [wrapped, self.events[3]], self.browser, self.sample)

    def test_wrong_browser_or_inactive_fixture_is_rejected(self):
        with self.assertRaises(ValueError):
            native_download_events(self.events, 'browser:unrelated', self.sample)
        self.events[1]['text'] = self.events[1]['text'].replace('* tab:', '  tab:')
        with self.assertRaises(ValueError):
            native_download_events(self.events, self.browser, self.sample)

    def test_old_authorization_and_explicit_provider(self):
        self.assertEqual(download_provider({}), 'browser_skill_dsh')
        self.assertEqual(download_provider({'download_provider': 'dsh_builtin_browser'}), 'dsh_builtin_browser')
        for value in ('unregistered', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                download_provider({'download_provider': value})


@unittest.skipUnless(os.name == 'nt', 'Windows dedicated desktop')
class NativeIntakeTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parents[4] / '.runtime')
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name).resolve()
        self.stage = self.workspace / '下载暂存' / 'file.part'
        self.destination = self.workspace / '分析目标下载地址' / '类别' / '储存' / '项目' / 'file.txt'
        self.stage.parent.mkdir()
        self.destination.parent.mkdir(parents=True)
        self.payload = b'realistic single-file intake bytes'
        self.digest = sha256(self.payload).hexdigest()
        self.stage.write_bytes(self.payload)
        self.reservation = self.workspace / 'reserved.json'
        self.facts = {'expected_bytes': len(self.payload), 'output': str(self.destination),
                      'download_path': str(self.stage)}
        self.reservation.write_text(json.dumps({**self.facts, 'reserved_at': 'bound attempt'}), encoding='utf-8')
        context = patch.multiple(dsh_dedicated, PROJECT=self.workspace,
                                 authorized_download_file=lambda *_: (self.reservation, self.facts))
        context.start()
        self.addCleanup(context.stop)

    def test_promotion_uses_actual_verified_file(self):
        readback = dsh_dedicated.finalize_download_file('task', 'file.txt', self.digest)
        self.assertEqual(self.destination.read_bytes(), self.payload)
        self.assertFalse(self.stage.exists())
        self.assertEqual(readback['sha256'], self.digest)

    def test_rejects_changed_or_occupied_file(self):
        with self.assertRaises(ValueError):
            dsh_dedicated.finalize_download_file('task', 'file.txt', '0' * 64)
        self.assertFalse(self.destination.exists())
        self.destination.write_bytes(b'existing data')
        with self.assertRaises(FileExistsError):
            dsh_dedicated.finalize_download_file('task', 'file.txt', self.digest)
        self.assertEqual(self.destination.read_bytes(), b'existing data')
        self.assertEqual(self.stage.read_bytes(), self.payload)


if __name__ == '__main__':
    unittest.main()
