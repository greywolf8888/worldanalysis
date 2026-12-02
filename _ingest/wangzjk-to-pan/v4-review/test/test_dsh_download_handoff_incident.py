import json
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

try:
    from compression import zstd
except ImportError:
    zstd = None

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / '_tools'))

import dsh_download_handoff_incident as incident


@unittest.skipIf(zstd is None, 'native DSH Zstandard transcript reader requires Python 3.14')
class DownloadHandoffIncident(unittest.TestCase):
    TASK = 'download-' + 'a' * 40
    SESSION = 'session-00000000-0000-4000-8000-000000000001'

    def setUp(self):
        scratch = ROOT / '.runtime'
        scratch.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / 'fixture.jsonl.zstd'
        self.rows = []
        for _, tool in incident.ABANDONED_TOOLS:
            self.add_event('tool/call', name=tool)
            self.add_event('tool/result')
        self.add_event('reasoning', note='fixture unpinned event')
        self.add_event('assistant/message')
        self.add_event('turn/end')

    def add_event(self, kind, **data):
        number = len(self.rows) + 100
        self.rows.append({'seq': number, 'time': number, 'type': kind, 'data': data})

    def write_archive(self):
        header = {'type': 'session', 'id': self.SESSION, 'cwd': str(self.root)}
        lines = [(json.dumps(row) + '\n').encode() for row in (header, *self.rows)]
        self.archive.write_bytes(zstd.compress(b''.join(lines)))
        return {
            'event_refs': {
                str(row['seq']): {'seq': row['seq'], 'sha256': sha256(raw).hexdigest()}
                for row, raw in zip(self.rows, lines[1:], strict=True)
                if row['type'] != 'reasoning'
            },
            'span_sha256': sha256(b''.join(lines[1:])).hexdigest(),
        }

    def verify_archive(self, witness):
        return incident._abandoned_events(self.archive, self.root, self.SESSION, witness)

    def test_private_pins_verify_a_different_event_range(self):
        witness = self.write_archive()
        rows, ordered = self.verify_archive(witness)
        self.assertEqual(len(rows), len(self.rows))
        self.assertEqual(ordered, [int(seq) for seq in witness['event_refs']])

    def test_unpinned_event_change_and_additional_tool_both_fail(self):
        witness = self.write_archive()
        self.rows[-3]['data']['note'] = 'changed'
        self.write_archive()
        with self.assertRaisesRegex(ValueError, '完整工具序列'):
            self.verify_archive(witness)
        self.rows[-3]['type'] = 'tool/call'
        forged = self.write_archive()
        del forged['event_refs'][str(self.rows[-3]['seq'])]
        with self.assertRaisesRegex(ValueError, '完整工具序列'):
            self.verify_archive(forged)

    def test_reboot_requires_canonical_and_current_private_record(self):
        path = f'_exchange/control/download-folder-attempts/{self.TASK}-restart-reconcile.json'
        ref = {'path': path, 'sha256': 'a' * 64}
        for invalid in (None, {**ref, 'path': 'other.json'}):
            with self.subTest(ref=invalid), self.assertRaisesRegex(ValueError, '缺少.*本地重启对账'):
                incident.verify_abandoned_handoff(
                    self.root, task_id=self.TASK, handoff_ref={}, reconciliation_ref=invalid)
        for record in (None, b'{}'):
            if record is not None:
                target = self.root / path
                target.parent.mkdir(parents=True)
                target.write_bytes(record)
            with self.subTest(record=record), self.assertRaisesRegex(ValueError, '已变更或找不到'):
                incident.verify_abandoned_handoff(
                    self.root, task_id=self.TASK, handoff_ref={}, reconciliation_ref=ref)

    def test_observation_rejects_native_confirmation(self):
        command = 'windows_client()\nGetWindowThreadProcessId(window)'
        incident._continued_native_observation({'command': command})
        with self.assertRaisesRegex(ValueError, '未核定的激活动作'):
            incident._continued_native_observation({'command': command + '\nSendInput(action)'})
