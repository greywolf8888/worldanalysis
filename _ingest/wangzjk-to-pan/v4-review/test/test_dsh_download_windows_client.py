from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath, PureWindowsPath
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_cutover import ROOT, sender

sys.path.insert(0, str(ROOT / '_tools'))
from dsh_baidu_client_download import (ATTEMPTS, CLIENT_RECEIPT_TYPE, OBSERVATIONS, PROVIDER, UNIFIED_INTAKE_LAYOUT, copy_closed_file,
                                      folder_source_budget, frozen_folder_progress, signed_completed_transfer_observation,
                                      signed_visible_transfer_observation, staging_path,
                                      verify_completed_staging_amount,
                                      _accessible_completed_row_evidence, _capture_transfer_window, _completed_row_evidence,
                                      _staged_folder_metadata, _visible_transfer_row)
from dsh_download_receipt import RECEIPTS, latest_receipt
import dsh_baidu_folder_picker as picker
import dsh_dedicated as desktop
from lib.manual_verification import hold_id


class WindowsFolderDownloadTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.task = 'download-' + '4' * 40
        self.output = 'intake/分类/储存/母目录'
        self.staging = staging_path(self.task, '母目录')
        self.session = 'session-00000000-0000-4000-8000-000000000123'
        self.client = {'publisher': '北京百度网讯科技有限公司', 'binary_sha256': '7' * 64, 'version': 'test-1',
                       'pid': 200, 'window': '300'}
        self.now = datetime.now(timezone.utc)
        self.auth_ref = {'path': '_exchange/control/download-authorizations/' + self.task + '.json', 'sha256': '4' * 64}
        self.account = {'path': '_exchange/dsh/receipts/account.json', 'sha256': '3' * 64}
        self.auth = {'session_id': self.session, 'client_identity': self.client, 'client_account_ref': self.account,
                     'confirmed_at': self.stamp(900)}
        task_ref = self.record('_exchange/control/download-tasks/' + self.task + '.json', {'task': self.task})
        self.attempt_ref = self.record(ATTEMPTS + self.task + '.json', {'schema_version': 1,
            'record_type': 'dedicated_folder_download_attempt', 'state': 'reserved', 'task_id': self.task,
            'session_id': self.session, 'authorization_ref': self.auth_ref, 'task_sha256': task_ref['sha256'],
            'target_root_id': '4444', 'staging_folder': self.staging, 'output_folder': self.output,
            'reserved_at': self.stamp(850), 'client_identity': self.client})
        self.receipt = {'task_sha256': task_ref['sha256'], 'attempt_ref': self.attempt_ref, 'observed_at': self.stamp(1)}
        self.targets = {'母目录': '4444'}

    def stamp(self, seconds):
        return (self.now - timedelta(seconds=seconds)).isoformat()

    def record(self, path, row):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(sender.bytes_for(row))
        return {'path': path, 'sha256': sha256(target.read_bytes()).hexdigest()}

    def observation(self, name, state, *, file=None, seconds=50):
        return self.record(OBSERVATIONS + self.task + '-' + name + '.json', {'schema_version': 1,
            'record_type': 'official_client_transfer_observation', 'task_id': self.task, 'attempt_ref': self.attempt_ref,
            'scope': 'local_file' if file else 'whole_project_folder', 'file': file, 'state': state,
            'operation_id': 'official-one', 'staging_folder': self.staging, 'client_identity': self.client,
            'observed_at': self.stamp(seconds), 'started_at': self.stamp(820), 'progress_changed_at': self.stamp(500),
            'progress_percent': 45 if state == 'running' else 100})

    def source(self, name, content):
        source = self.root / self.staging / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)
        fingerprint = sha256(content).hexdigest()
        copy_closed_file(self.root, source, self.root / self.output / name, len(content), fingerprint)
        return {'file': name, 'bytes': len(content), 'sha256': fingerprint,
                'completed_at': self.stamp(40), 'official_closed': True}

    def check(self, client_state, closed, *, budget=30, exact=False, directories=None):
        observed = self.observation('parent', client_state)
        receipt = {**self.receipt, 'client_transfer': {'observation': 'official_windows_transfer_panel',
            'observation_ref': observed, 'scope': 'whole_project_folder', 'target_root_id': '4444',
            'staging_folder': self.staging, 'output_folder': self.output, 'account_ref': self.account,
            'client_identity': self.client, 'operation_id': 'official-one', 'state': client_state,
            'folder_selected_without_listing': True, 'started_at': self.stamp(820), 'progress_changed_at': self.stamp(500),
            'all_children_completed': client_state == 'complete', 'pending_count': 0, 'failed_count': 0,
            'closed_files': closed, 'closed_directories': directories if directories is not None else sorted({
                value.as_posix() for row in closed for value in PurePosixPath(row['file']).parents if value.parts})}}
        scope = {'bytes': budget, 'size_evidence': {'kind': 'exact_bytes' if exact else 'upper_bound'}}
        return frozen_folder_progress(self.root, vars(sender), self.auth, receipt, self.auth_ref, self.task, self.output,
                                      scope, self.targets)

    def test_visible_row_requires_exact_path_and_explicit_same_line_state(self):
        expected = PureWindowsPath(r'G:\Work\下载暂存\原尝试\母目录')

        def text(left, top, right, value, confidence=.98):
            return ([(left, top), (right, top), (right, top + 16), (left, top + 16)], value, confidence)

        panel = [text(120, 80, 200, '下载中 0'), text(220, 80, 300, '已完成 1000')]
        path_row = text(250, 240, 685, '保存位置：' + str(expected))
        cases = {'等待下载': 'queued', '正在下载': 'running', '已暂停': 'paused', '下载失败': 'failed',
                 '磁盘空间不足': 'failed', '已完成': 'complete'}
        for wording, status in cases.items():
            with self.subTest(status=status):
                percent = 100 if status == 'complete' else 45
                rows = panel + [path_row, text(715, 240, 799, wording), text(818, 240, 850, f'{percent}%')]
                self.assertEqual(_visible_transfer_row(rows, expected), {'state': status, 'progress_percent': percent})
        self.assertIsNone(_visible_transfer_row(panel + [path_row], expected))
        self.assertIsNone(_visible_transfer_row(panel + [path_row, text(715, 278, 799, '已完成')], expected))
        self.assertIsNone(_visible_transfer_row(panel + [path_row, text(715, 240, 799, '暂停')], expected))
        self.assertIsNone(_visible_transfer_row(panel + [path_row, text(715, 240, 799, '已完成', .70)], expected))
        self.assertEqual(_visible_transfer_row(panel + [path_row, text(715, 240, 799, '已完成', '0.98')], expected),
                         {'state': 'complete', 'progress_percent': None})
        self.assertIsNone(_visible_transfer_row(panel + [path_row, text(715, 240, 799, '已完成'),
            text(820, 240, 870, '下载失败')], expected))
        self.assertIsNone(_visible_transfer_row(panel + [text(250, 240, 685, str(expected) + ' (1)'),
            text(715, 240, 799, '已完成')], expected))

    def test_native_picker_only_waits_for_same_foreground_before_its_first_input(self):
        hwnd = 5247974
        unrelated = 602
        pid = self.client['pid']
        constants = SimpleNamespace(GA_ROOTOWNER=3, VK_MENU=0x12)
        for change_pid in (False, True):
            with self.subTest(change_pid=change_pid):
                gui = Mock()
                gui.GetClassName.return_value = '#32770'
                gui.GetWindowText.return_value = '选择下载目录'
                gui.GetAncestor.return_value = hwnd
                gui.GetForegroundWindow.side_effect = [unrelated, hwnd, hwnd, unrelated]
                processes = Mock()
                if change_pid:
                    processes.GetWindowThreadProcessId.side_effect = [(10, pid), (10, pid + 1)]
                else:
                    processes.GetWindowThreadProcessId.return_value = (10, pid)
                user32 = Mock()
                user32.SendInput.side_effect = lambda count, inputs, size: count
                error = '已验签进程已改变' if change_pid else '失去前景'
                with patch.dict(sys.modules, {'win32gui': gui, 'win32process': processes, 'win32con': constants}), \
                        patch.object(picker, 'staging_parent_path', return_value=self.root), \
                        patch.object(picker.ctypes, 'WinDLL', return_value=user32, create=True), \
                        patch('dsh_baidu_web_handoff.focus_official_download_client', return_value={
                            'foreground': True, 'active_window': str(hwnd), 'client_identity': self.client}) as focus:
                    with self.assertRaisesRegex(ValueError, error):
                        picker.choose_official_download_parent(hwnd, self.root)
                focus.assert_called_once_with(owned_window=hwnd)
                self.assertEqual(user32.SendInput.call_count, 0 if change_pid else 1)
                self.assertEqual(gui.GetForegroundWindow.call_count, 0 if change_pid else 4)

    def test_accessible_exact_row_does_not_capture_and_rejects_swapped_window(self):
        expected = PureWindowsPath(r'G:\Work\下载暂存\原尝试\母目录')
        status = {'state': 'running', 'progress_percent': 72}
        with patch('dsh_baidu_client_download.windows_client', return_value=self.client), \
                patch('dsh_baidu_client_download._accessible_transfer_row', return_value=status) as accessible, \
                patch('dsh_baidu_client_download._capture_transfer_window') as capture:
            actual = signed_visible_transfer_observation(self.client, expected)
        accessible.assert_called_once_with(self.client, expected)
        capture.assert_not_called()
        self.assertEqual(actual, {**status, 'path': str(expected), 'evidence': {'method': 'signed_client_accessible_row'}})
        with patch('dsh_baidu_client_download.windows_client', side_effect=[self.client, {**self.client, 'pid': 9}]), \
                patch('dsh_baidu_client_download._accessible_transfer_row', return_value=status):
            with self.assertRaisesRegex(ValueError, '读回期间已变化'):
                signed_visible_transfer_observation(self.client, expected)

    def test_background_only_leaves_the_attempt_waiting_without_a_screen_capture(self):
        expected = PureWindowsPath(r'G:\Work\下载暂存\原尝试\母目录')
        with patch('dsh_baidu_client_download.windows_client', return_value=self.client), \
                patch('dsh_baidu_client_download._accessible_transfer_row', return_value=None), \
                patch('dsh_baidu_client_download._capture_transfer_window') as capture:
            with self.assertRaisesRegex(ValueError, '保持原任务'):
                signed_visible_transfer_observation(self.client, expected, allow_visible_fallback=False)
        capture.assert_not_called()

    def test_background_completion_waits_for_the_original_folder_write(self):
        from dsh_baidu_client_download import NativeObservationUnavailable

        target = self.root / ('rv_' + 'b' * 64) / '母目录'
        target.parent.mkdir()
        binding = {'layout': UNIFIED_INTAKE_LAYOUT}
        task = {'staging_folder': target.relative_to(self.root).as_posix(), 'intake_layout': UNIFIED_INTAKE_LAYOUT}
        attempt = {'reserved_at': self.stamp(30), 'client_identity': self.client}
        with (patch.object(desktop, 'PROJECT', self.root),
              patch.object(desktop, 'official_folder_attempt',
                           return_value=(task, {'intake_binding': binding}, attempt, self.auth_ref, self.attempt_ref)),
              patch.object(desktop, 'transfer_policy'),
              patch.object(desktop, 'create_record') as write,
              patch('dsh_baidu_client_download.windows_client', return_value=self.client),
              patch('dsh_baidu_client_download._read_accessible_completed_rows', return_value=None),
              patch('dsh_baidu_client_download._capture_transfer_window') as capture,
              patch('dsh_baidu_client_download.unified_folder_path', return_value=target),
              patch('dsh_baidu_client_download.__file__', str(self.root / '_tools/module.py'))):

            def observe():
                return desktop.observe_download_folder(self.task, None, None, None, None,
                                                       completed_row=True, background_only=True)

            absent = observe()
            target.mkdir()
            empty = observe()
            unfinished = target / '正文.bdtmp'
            unfinished.write_bytes(b'writing')
            partial = observe()
            for result in (absent, empty, partial):
                self.assertEqual(result['state'], 'awaiting_client_display')
                self.assertEqual(result['attempt_ref'], self.attempt_ref)
                self.assertNotIn('observation_ref', result)

            original_stat = Path.lstat
            for path, expected in ((target.parent, FileNotFoundError), (target, PermissionError)):
                def error_at(current, *args, **kwargs):
                    if current == path:
                        raise expected(5, 'fixture read failure', str(current))
                    return original_stat(current, *args, **kwargs)

                with self.subTest(path=path.name), patch.object(Path, 'lstat', error_at), self.assertRaises(expected):
                    observe()

            def reparse(current, *args, **kwargs):
                if current == unfinished:
                    return SimpleNamespace(st_mode=stat.S_IFREG,
                                           st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return original_stat(current, *args, **kwargs)

            with patch.object(Path, 'lstat', reparse), self.assertRaisesRegex(ValueError, '重解析点') as rejection:
                observe()
            self.assertNotIsInstance(rejection.exception, NativeObservationUnavailable)
        capture.assert_not_called()
        write.assert_not_called()

    def test_completed_row_binds_selected_tab_exact_attempt_and_rounded_actual_bytes(self):
        from PIL import Image, ImageDraw

        image = Image.new('RGB', (1463, 175), 'white')
        draw = ImageDraw.Draw(image)
        draw.rectangle((214, 16, 242, 36), fill=(37, 137, 254))
        draw.rectangle((234, 79, 283, 118), fill=(254, 185, 26))
        expected = '123-20261130-合成测试资料母目录'
        parent = 'download-' + '3' * 40
        same_prefix = 'download-' + '3' + '4' * 39
        now = datetime.fromisoformat('2026-11-30T17:04:00+08:00')
        reserved = datetime.fromisoformat('2026-11-30T16:32:42+08:00')
        created = datetime.fromisoformat('2026-11-30T17:01:30+08:00')

        def text(x, y, right, label, score=.86):
            return ([(x, y), (right, y), (right, y + 21), (x, y + 21)], label, score)

        frame = [text(60, 14, 163, '下载中(0)'), text(213, 14, 323, '已完成(1000)'),
                 text(313, 88, 613, '123-20261130-合成测试资料..'), text(849, 88, 966, 'download-3...'),
                 text(1009, 88, 1089, '57.81 MB'), text(1262, 88, 1335, '17:01:40')]

        def verify(*, picture=image, rows=frame, siblings=(parent,), size=60616729, birth=created):
            return _completed_row_evidence(picture, rows, expected, parent, siblings, size, birth, reserved, now)

        self.assertEqual(verify()['client_row_time'], '2026-11-30T17:01:40+08:00')
        self.assertEqual(verify()['staging_parent_prefix'], 'download-3')
        self.assertIsNone(verify(siblings=(parent, same_prefix)))
        self.assertIsNone(verify(size=60600000))
        self.assertIsNone(verify(birth=reserved - timedelta(seconds=1)))
        self.assertIsNone(verify(rows=frame[:5] + [text(1262, 88, 1335, '16:31:40')]))
        self.assertIsNone(verify(rows=frame[:5] + [text(1262, 130, 1335, '17:01:40')]))
        self.assertIsNone(verify(rows=frame[:3] + [text(849, 88, 966, 'download-...')] + frame[4:]))
        self.assertIsNone(verify(rows=frame + [text(693, 88, 779, '下载失败')]))
        wrong_selection = image.copy()
        ImageDraw.Draw(wrong_selection).rectangle((213, 14, 323, 36), fill='white')
        self.assertIsNone(verify(picture=wrong_selection))

    def test_unified_completed_row_matches_observed_ocr_variants_against_unique_native_parent(self):
        from PIL import Image, ImageDraw

        image = Image.new('RGB', (2582, 1550), 'white')
        draw = ImageDraw.Draw(image)
        draw.rectangle((545, 193, 582, 212), fill=(37, 137, 254))
        draw.rectangle((408, 443, 469, 480), fill=(254, 185, 26))
        parent = 'rv_' + 'abc120d02ef3c4a596b'.ljust(64, '8')
        name = '示例母文件夹旧名回读测试'
        reserved = datetime.fromisoformat('2026-04-01T13:54:00+00:00')
        created = datetime.fromisoformat('2026-04-01T14:03:00+00:00')
        now = datetime.fromisoformat('2026-04-01T22:13:00+08:00')

        def box(x1, y1, x2, y2, value, score=.9):
            return ([(x1, y1), (x2, y1), (x2, y2), (x1, y2)], value, score)

        def verify(location, *, siblings=(parent,), size='5.25 MB'):
            rows = [box(383, 187, 486, 215, '下载中(0)'), box(536, 188, 686, 215, '已完成(1000)'),
                    box(504, 449, 1491, 472, name), box(1530, 450, 1778, 470, location),
                    box(1815, 449, 1890, 470, size), box(2359, 447, 2436, 471, '22:03:11')]
            return _completed_row_evidence(image, rows, name, parent, siblings, 5505024, created, reserved, now)

        self.assertEqual(verify('rv abc120d02ef3c4a596b...')['staging_parent_prefix'], 'rv_abc120d02ef3c4a596b')
        self.assertEqual(verify('rv_abc120do...', size='5.25MB')['staging_parent_prefix'], 'rv_abc120d0')
        self.assertIsNone(verify('rv_abc120do...', siblings=(parent, 'rv_abc120d0' + '7' * 56)))
        self.assertIsNone(verify('rv-abc120d02ef3c4a596b...'))
        self.assertIsNone(verify('rv_abc120do...', size='5.26 MB'))

        live = datetime.now(timezone.utc).astimezone()
        stored = live - timedelta(seconds=10)
        fresh_reservation = live - timedelta(seconds=20)
        recent = live - timedelta(seconds=5)
        frame = [box(383, 187, 486, 215, '下载中(0)'), box(536, 188, 686, 215, '已完成(1000)'),
                 box(504, 449, 1491, 472, name), box(1530, 450, 1778, 470, 'rv abc120d02ef3c4a596b...', .73),
                 box(1815, 449, 1890, 470, '5.25 MB', .72), box(2359, 447, 2436, 471, recent.strftime('%H:%M:%S'))]
        numpy = SimpleNamespace(asarray=lambda value: value)
        read = Mock(return_value=(frame, None))
        ocr = SimpleNamespace(RapidOCR=Mock(return_value=read))
        fixed = self.root / parent / name
        with patch.dict(sys.modules, {'numpy': numpy, 'rapidocr_onnxruntime': ocr}), \
                patch('dsh_baidu_client_download.windows_client', return_value=self.client) as signed, \
                patch('dsh_baidu_client_download._read_accessible_completed_rows', return_value=None), \
                patch('dsh_baidu_client_download._capture_transfer_window', return_value=(image, 144)) as capture, \
                patch('dsh_baidu_client_download.unified_folder_path', return_value=fixed), \
                patch('dsh_baidu_client_download._staged_folder_metadata', return_value=([parent], 5505024, 10, stored)):
            accepted = signed_completed_transfer_observation(self.client, fixed, fresh_reservation,
                intake_binding={'layout': UNIFIED_INTAKE_LAYOUT})
        self.assertEqual(accepted['evidence']['ocr_reading'], 'unified_same_frame')
        self.assertEqual(accepted['evidence']['ocr_minimum_confidence'], .70)
        read.assert_called_once_with(image, text_score=.70)
        capture.assert_called_once_with(self.client)
        self.assertEqual(signed.call_count, 2)

        diagnostics = {}
        self.assertIsNone(_completed_row_evidence(image, frame, name, parent, [parent], 5505024, stored,
                                                   fresh_reservation, live, diagnostics=diagnostics))
        self.assertTrue(diagnostics['completed_tab_selected'])
        self.assertEqual(diagnostics['candidates'][0]['sizes'], 0)
        self.assertNotIn(parent, str(diagnostics))

    def test_unified_completed_row_requires_unique_version_for_unmarked_title_prefix(self):
        from PIL import Image, ImageDraw

        image = Image.new('RGB', (1463, 240), 'white')
        draw = ImageDraw.Draw(image)
        draw.rectangle((214, 16, 242, 36), fill=(37, 137, 254))
        draw.rectangle((234, 79, 283, 118), fill=(254, 185, 26))
        name = '123-20260402-AI+示例项目，使用样本制作课程材料，验证正式下载母文件夹名称过长时的截断与位置核对'
        parent = 'rv_' + 'abc120d02ef3c4a596b' + '8' * 45
        reserved = datetime.fromisoformat('2026-04-02T02:03:39.480732+08:00')
        created = datetime.fromisoformat('2026-04-02T02:06:17.329900+08:00')
        now = datetime.fromisoformat('2026-04-02T02:07:00+08:00')

        def text(left, top, right, label, confidence=.90):
            return ([(left, top), (right, top), (right, top + 21), (left, top + 21)], label, confidence)

        tabs = [text(60, 14, 163, '下载中(0)'), text(213, 14, 323, '已完成(1000)')]
        title = name[:47]
        location = 'rv_abc120d02ef3c4a596b...'
        self.assertLess(len(title), len(name))

        def verify(*, title_text=title, parent_name=parent, location_text=location, extra_rows=(), size=124801,
                   allow=True):
            rows = tabs + [text(313, 88, 803, title_text), text(849, 88, 966, location_text),
                           text(1009, 88, 1089, '121.88 KB'), text(1262, 88, 1335, '02:06:19'), *extra_rows]
            return _completed_row_evidence(image, rows, name, parent_name, [parent_name], size, created, reserved, now,
                                           allow_unmarked_title_prefix=allow)

        result = verify()
        self.assertEqual(result['title_prefix'], title)
        self.assertEqual(result['title_reading'], 'exact_clip_without_ocr_ellipsis')
        self.assertEqual(result['staging_parent_prefix'], location.removesuffix('...'))
        self.assertEqual(result['client_row_time'], '2026-04-02T02:06:19+08:00')
        self.assertIsNone(verify(allow=False))
        legacy = 'download-' + 'b' * 40
        self.assertIsNone(verify(parent_name=legacy, location_text=legacy[:24] + '...'))
        self.assertIsNone(verify(title_text=name[:31]))
        self.assertIsNone(verify(title_text='0' + title[1:]))
        self.assertIsNone(verify(location_text='rv_abc120d02ef...'))
        for confidence in (.90, .73):
            with self.subTest(duplicate_location_confidence=confidence):
                duplicate = (text(313, 130, 803, '另一项'), text(849, 130, 966, location, confidence),
                             text(1009, 130, 1089, '25.30 KB'), text(1262, 130, 1335, '02:00:30'))
                self.assertIsNone(verify(extra_rows=duplicate))
        for wrong_size in (124799, 124811):
            with self.subTest(wrong_size=wrong_size):
                self.assertIsNone(verify(size=wrong_size))

        observation = {'state': 'complete', 'observation_evidence': {
            **result, 'method': 'signed_client_completed_row', 'staging_files': 2, 'staging_bytes': 124801}}
        verify_completed_staging_amount(observation, 2, 124801)
        with self.assertRaisesRegex(ValueError, '文件数量或字节数'):
            verify_completed_staging_amount(observation, 2, 124802)

    def test_accessible_completion_requires_one_full_row_with_amount_and_completion_status(self):
        parent = 'rv_' + 'a' * 64
        target = PureWindowsPath('G:/Work/统一收件') / parent / '正式示例母目录'
        full_row = [target.name, parent, '121.88 KB', '02:06:19']
        now = datetime.fromisoformat('2026-04-02T02:10:00+08:00')
        reserved = datetime.fromisoformat('2026-04-02T02:03:39+08:00')
        created = datetime.fromisoformat('2026-04-02T02:06:17+08:00')

        def verify(*rows, complete=True, amount=124801, birth=created):
            snapshot = {'complete_selected': complete, 'rows': [{'values': row} for row in rows]}
            return _accessible_completed_row_evidence(snapshot, target, [parent], amount, birth, reserved, now)

        positive = verify(full_row)
        self.assertEqual(positive['method'], 'signed_client_accessible_completed_row')
        self.assertEqual(positive['client_row_time'], '2026-04-02T02:06:19+08:00')
        self.assertEqual(verify([target.name, str(target.parent), *full_row[2:]]), positive)
        self.assertEqual(verify([*full_row, '已完成'], complete=False), positive)
        self.assertIsNone(verify(full_row, complete=False))
        self.assertIsNone(verify([*full_row, '下载失败']))
        self.assertIsNone(verify([*full_row, '92%']))
        self.assertIsNone(verify([target.name + '...', *full_row[1:]]))
        self.assertIsNone(verify([target.name, parent[:22] + '...', *full_row[2:]]))
        self.assertIsNone(verify([target.name, str(target.parent.parent / '其他版本'), *full_row[2:]]))
        self.assertIsNone(verify(full_row[:2], full_row[2:]))
        self.assertIsNone(verify(full_row, ['同一位置的另一个母项', parent]))
        self.assertIsNone(verify(full_row, amount=124700))
        self.assertIsNone(verify(full_row, birth=reserved - timedelta(seconds=1)))
        self.assertIsNone(verify([*full_row[:3], '02:02:00']))

    def test_signed_accessible_completion_skips_screen_capture_and_preserves_exact_receipt_check(self):
        version = 'rv_' + 'f' * 64
        target = self.root / version / '正式母目录'
        now = datetime.now(timezone.utc).astimezone()
        completed = (now - timedelta(seconds=5)).strftime('%H:%M:%S')
        ui = {'complete_selected': True,
              'rows': [{'values': [target.name, version, '121.88 KB', completed]}]}
        binding = {'layout': UNIFIED_INTAKE_LAYOUT}
        with patch('dsh_baidu_client_download.windows_client', return_value=self.client) as signed, \
                patch('dsh_baidu_client_download._read_accessible_completed_rows', return_value=ui) as accessible, \
                patch('dsh_baidu_client_download._capture_transfer_window') as capture, \
                patch('dsh_baidu_client_download.unified_folder_path', return_value=target), \
                patch('dsh_baidu_client_download._staged_folder_metadata',
                      return_value=([version], 124801, 2, now - timedelta(seconds=10))):
            actual = signed_completed_transfer_observation(self.client, target, now - timedelta(seconds=30),
                                                           intake_binding=binding)
        accessible.assert_called_once_with(self.client, target)
        capture.assert_not_called()
        self.assertEqual(signed.call_count, 2)
        self.assertEqual(actual['state'], 'complete')
        self.assertEqual(actual['evidence']['method'], 'signed_client_accessible_completed_row')
        observation = {'state': 'complete', 'observation_evidence': actual['evidence']}
        verify_completed_staging_amount(observation, 2, 124801)
        with self.assertRaisesRegex(ValueError, '文件数量或字节数'):
            verify_completed_staging_amount(observation, 2, 124802)

    def folder_observers(self, state, method):
        target = self.root / self.staging
        task = {'staging_folder': self.staging}
        attempt = {'client_identity': self.client, 'reserved_at': self.stamp(850)}
        self.enterContext(patch.object(desktop, 'PROJECT', self.root))
        self.enterContext(patch.object(desktop, 'transfer_policy', return_value=SimpleNamespace()))
        self.enterContext(patch.object(desktop, 'official_folder_attempt',
                                      return_value=(task, self.auth, attempt, self.auth_ref, self.attempt_ref)))
        client = self.enterContext(patch('dsh_baidu_client_download.windows_client', return_value=self.client))
        explicit = self.enterContext(patch('dsh_baidu_client_download.client_transfer_observation', return_value={
            'state': state, 'path': str(target), 'progress_percent': 100 if state == 'complete' else 45}))
        completed = self.enterContext(patch('dsh_baidu_client_download.signed_completed_transfer_observation', return_value={
            'state': 'complete', 'path': str(target), 'progress_percent': 100,
            'evidence': {'method': method, 'staging_files': 2, 'staging_bytes': 124801, 'displayed_size': '121.88 KB',
                         'staging_created_at': self.stamp(800), 'client_row_time': self.stamp(3)}}))
        return client, explicit, completed

    def observe_explicit(self, row='row'):
        return desktop.observe_download_folder(self.task, 'pane', row, 'state', 'path')

    def observe_completed(self, background_only=False):
        return desktop.observe_download_folder(self.task, None, None, None, None,
                                               completed_row=True, background_only=background_only)

    def test_signed_background_completion_carries_the_explicit_running_operation(self):
        _, _, completed = self.folder_observers('running', 'signed_client_accessible_completed_row')
        earlier = self.observe_explicit()
        finished = self.observe_completed(background_only=True)
        self.assertEqual(finished['operation_id'], earlier['operation_id'])
        self.assertEqual(finished['state'], 'complete')
        self.assertEqual(self.observe_completed(background_only=True), finished)
        completed.assert_called_with(self.client, self.root / self.staging, self.stamp(850), allow_visible_fallback=False)
        self.assertEqual(len(list((self.root / OBSERVATIONS).glob('*.json'))), 2)

        def observed(result):
            return desktop.read_json(self.root / result['observation_ref']['path'])

        self.assertEqual(observed(finished)['started_at'], observed(earlier)['started_at'])
        self.assertEqual(observed(finished)['observation_evidence']['method'], 'signed_client_accessible_completed_row')
        verify_completed_staging_amount(observed(finished), 2, 124801)
        completed.return_value['evidence'] = {**completed.return_value['evidence'], 'staging_bytes': 124802}
        with self.assertRaisesRegex(ValueError, '完成回证已有变化'):
            self.observe_completed(background_only=True)
        self.assertEqual(len(list((self.root / OBSERVATIONS).glob('*.json'))), 2)

    def test_signed_visual_completion_carries_the_explicit_paused_operation(self):
        _, _, completed = self.folder_observers('paused', 'signed_client_completed_row')
        earlier = self.observe_explicit()
        finished = self.observe_completed()
        self.assertEqual(finished['operation_id'], earlier['operation_id'])
        self.assertEqual(finished['state'], 'complete')
        completed.assert_called_once_with(self.client, self.root / self.staging, self.stamp(850))

    def test_unknown_or_different_explicit_row_does_not_rebind(self):
        self.folder_observers('unknown', 'signed_client_accessible_completed_row')
        self.observe_explicit()
        with self.assertRaisesRegex(ValueError, '不同传输行'):
            self.observe_explicit(row='unrelated')
        with self.assertRaisesRegex(ValueError, '不同传输行'):
            self.observe_completed(background_only=True)
        self.assertEqual(len(list((self.root / OBSERVATIONS).glob('*.json'))), 1)

    def test_unqualified_completion_or_changed_client_or_path_leaves_original_observation(self):
        client, _, completed = self.folder_observers('running', 'signed_client_completed_row')
        self.observe_explicit()
        with self.assertRaisesRegex(ValueError, '不同传输行'):
            self.observe_completed(background_only=True)
        completed.return_value['path'] = str(self.root / self.staging / '另一项')
        with self.assertRaisesRegex(ValueError, '实际落盘位置与预留目标不同'):
            self.observe_completed()
        client.return_value = {**self.client, 'binary_sha256': '8' * 64}
        with self.assertRaisesRegex(ValueError, '官方客户端已换版本'):
            self.observe_completed()
        self.assertEqual(len(list((self.root / OBSERVATIONS).glob('*.json'))), 1)

    def test_previous_terminal_row_does_not_rebind_or_downgrade(self):
        _, explicit, _ = self.folder_observers('complete', 'signed_client_accessible_completed_row')
        self.observe_explicit()
        with self.assertRaisesRegex(ValueError, '不同传输行'):
            self.observe_completed(background_only=True)
        explicit.return_value = {**explicit.return_value, 'state': 'running', 'progress_percent': 45}
        with self.assertRaisesRegex(ValueError, '已有完成回证'):
            self.observe_explicit()
        self.assertEqual(len(list((self.root / OBSERVATIONS).glob('*.json'))), 1)

    @unittest.skipUnless(sys.platform == 'win32', 'native desktop check is a Windows API')
    def test_completed_screen_fallback_refuses_secure_or_unavailable_input_desktop(self):
        for handle in (0, 100):
            with self.subTest(desktop_handle=handle):
                user32 = Mock()
                user32.OpenInputDesktop.return_value = handle

                def name_input_desktop(desktop, selector, name, size, length):
                    name.value = 'Winlogon'
                    return True

                user32.GetUserObjectInformationW.side_effect = name_input_desktop
                with patch('dsh_baidu_client_download.ctypes.WinDLL', return_value=user32):
                    with self.assertRaisesRegex(ValueError, '解锁'):
                        _capture_transfer_window(self.client)
                user32.PrintWindow.assert_not_called()
                user32.SetThreadDpiAwarenessContext.assert_not_called()

    def test_completed_row_requires_same_exact_observed_local_amount_at_receipt(self):
        evidence = {'method': 'signed_client_completed_row', 'staging_bytes': 60616729,
                    'staging_files': 11, 'displayed_size': '57.81 MB'}
        observation = {'state': 'complete', 'observation_evidence': evidence}
        verify_completed_staging_amount(observation, 11, 60616729)
        with self.assertRaisesRegex(ValueError, '文件数量或字节数'):
            verify_completed_staging_amount(observation, 11, 60616730)
        with self.assertRaisesRegex(ValueError, '文件数量或字节数'):
            verify_completed_staging_amount(observation, 12, 60616729)

    @unittest.skipUnless(sys.platform == 'win32', 'NTFS folder birth time is required by the Windows observer')
    def test_completed_observer_reads_only_safe_local_metadata(self):
        target = self.root / self.staging
        target.mkdir(parents=True)
        (target / 'closed.txt').write_bytes(b'files')
        names, size, files, created = _staged_folder_metadata(self.root, target)
        self.assertEqual((names, size, files), ([self.task], 5, 1))
        self.assertIsNotNone(created.utcoffset())
        (target / 'still-downloading.baiduyun.p.downloading').touch()
        with self.assertRaisesRegex(ValueError, '仍有未完成'):
            _staged_folder_metadata(self.root, target)

    def test_complete_checks_exact_local_tree_not_just_official_state(self):
        row = self.source('说明/讲义.txt', b'stable files')
        accepted = self.check('complete', [row], budget=12, exact=True)
        self.assertTrue(accepted['download_complete'])
        self.assertTrue(accepted['stable_scope_verified'])
        self.assertEqual(accepted['files'][0]['bytes'], 12)
        self.assertTrue((self.root / self.staging / '说明/讲义.txt').is_file())
        self.assertTrue((self.root / self.output / '说明/讲义.txt').is_file())
        (self.root / self.output / '空目录').mkdir()
        with self.assertRaisesRegex(ValueError, '未核文件'):
            self.check('complete', [row], budget=12, exact=True)
        self.assertTrue(self.check('complete', [row], budget=12, exact=True,
                                  directories=['说明', '空目录'])['download_complete'])
        (self.root / self.output / 'unknown.part').write_bytes(b'not mine')
        with self.assertRaisesRegex(ValueError, '未核文件'):
            self.check('complete', [row], budget=12, exact=True, directories=['说明', '空目录'])

    def test_unified_complete_receipt_reuses_the_same_officially_downloaded_file(self):
        self.assert_unified_complete_receipt({'bytes': 40, 'size_evidence': {'kind': 'upper_bound'}})

    def unknown_folder_scope(self):
        return {'bytes': None, 'size_evidence': {'kind': 'unknown',
                'evidence_class': 'normal_ui_official_folder_size_unavailable', 'observed_at': self.stamp(940)},
                'capacity_policy_ref': {'path': '_exchange/control/decisions/transfer-' + 'e' * 40 + '-elastic-capacity.json',
                                        'sha256': 'f' * 64}}

    def test_unified_unknown_scope_retains_official_stable_completion_without_inventing_size(self):
        scope = self.unknown_folder_scope()
        with self.assertRaisesRegex(ValueError, '容量依据'):
            folder_source_budget(scope, unified=False)
        with self.assertRaisesRegex(ValueError, '容量依据'):
            folder_source_budget({**scope, 'capacity_policy_ref': None}, unified=True)
        self.assertIsNone(folder_source_budget(scope, unified=True))
        self.assert_unified_complete_receipt(scope)

    def test_reserved_unknown_folder_reads_g_volume_and_preserves_original_attempt_when_full(self):
        parent = self.root / '统一来件' / ('rv_' + 'a' * 64)
        parent.mkdir(parents=True)
        path = (parent / '母目录').relative_to(self.root).as_posix()
        task = {'source_folder': path, 'staging_folder': path, 'folder_budget_bytes': None}
        auth = {'intake_binding': {'layout': UNIFIED_INTAKE_LAYOUT}}
        attempt = {'staging_folder': path}
        details = (task, auth, attempt, self.auth_ref, self.attempt_ref)
        with patch.object(desktop, 'PROJECT', self.root), patch.object(desktop, 'official_folder_attempt', return_value=details), \
                patch('dsh_baidu_client_download.shutil.disk_usage', side_effect=[
                    SimpleNamespace(free=9, total=100), SimpleNamespace(free=0, total=100)]) as usage:
            available = desktop.download_folder_space(self.task)
            exhausted = desktop.download_folder_space(self.task)
        self.assertEqual(usage.call_args_list[0].args, (parent,))
        self.assertEqual(available['state'], 'space_available')
        self.assertIsNone(available['folder_budget_bytes'])
        self.assertEqual(exhausted['state'], 'disk_full')
        self.assertEqual(exhausted['action'], 'pause_original_and_reconcile')
        self.assertEqual(available['attempt_ref'], exhausted['attempt_ref'])

    def assert_unified_complete_receipt(self, scope):
        self.output = '统一来件/rv_' + 'a' * 64 + '/母目录'
        self.staging = self.output
        self.auth.update(intake_binding={'layout': UNIFIED_INTAKE_LAYOUT}, download_provider=PROVIDER,
                         browser_session='browser:fixture', transfer_task_ref={'path': 'fixture-transfer.json'})
        original, _ = sender.pin(self.attempt_ref, ATTEMPTS, root=self.root)
        self.attempt_ref = self.record(self.attempt_ref['path'], {**original, 'output_folder': self.output,
                                                                 'staging_folder': self.staging})
        source = self.root / self.output / '完整原件.txt'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'official local bytes')
        original_identity = source.stat().st_ino
        observed = self.observation('complete', 'complete')
        parent, _ = sender.pin(observed, OBSERVATIONS, root=self.root)
        size = source.stat().st_size
        parent['observation_evidence'] = {'method': 'signed_client_accessible_completed_row',
                                          'staging_files': 1, 'staging_bytes': size, 'displayed_size': f'{size} B'}
        observed = self.record(observed['path'], parent)
        task = {'source_folder': self.output, 'staging_folder': self.staging, 'folder_budget_bytes': scope['bytes']}
        details = (task, self.auth, original, self.auth_ref, self.attempt_ref)
        real_pin = sender.pin

        def pin(ref, directory, limit, root=self.root):
            return real_pin(ref, directory, limit, root)

        with patch.object(desktop, 'PROJECT', self.root), \
                patch.object(desktop, 'official_folder_attempt', return_value=details), \
                patch.object(desktop, 'transfer_policy', return_value=sender), \
                patch.object(desktop, 'task_file', return_value=(None, observed, parent)), \
                patch.object(sender, 'pin', side_effect=pin), \
                patch.object(sender, 'Journal'), \
                patch('dsh_download_receipt.verified_transfer', return_value=(None, None, scope, self.targets)), \
                patch('dsh_baidu_client_download.windows_client', side_effect=AssertionError('no window needed')), \
                patch('dsh_baidu_client_download._capture_transfer_window', side_effect=AssertionError('no screen needed')), \
                patch('dsh_baidu_client_download.copy_closed_file') as copy:
            result = desktop.receive_download_folder(self.task, 'complete', [])
            repeated = desktop.receive_download_folder(self.task, 'complete', [])
        self.assertTrue(result['download_complete'])
        self.assertEqual(result['received_files'], 1)
        self.assertEqual(result['received_bytes'], size)
        self.assertEqual(repeated, {'state': 'already_received', 'receipt_ref': result['receipt_ref']})
        self.assertEqual(source.stat().st_ino, original_identity)
        copy.assert_not_called()

    def test_partial_uses_a_separate_official_local_finished_row(self):
        stable = self.source('folder/close.txt', b'known')
        unknown = self.root / self.staging / 'still-writing.part'
        unknown.write_bytes(b'partial content')
        with self.assertRaisesRegex(ValueError, 'EXACT_REFERENCE_REQUIRED'):
            self.check('running', [stable])
        stable['observation_ref'] = self.observation('leaf', 'complete', file=stable['file'], seconds=40)
        verified = self.check('running', [stable])
        self.assertEqual(verified['state'], 'partial')
        self.assertTrue(verified['stable_scope_verified'])
        self.assertFalse(verified['download_complete'])
        self.assertTrue(verified['stalled'])
        self.assertFalse((self.root / self.output / unknown.name).exists())

    def test_retry_cannot_overwrite_existing_bytes_or_the_old_receipt(self):
        self.source('single.txt', b'first')
        source = self.root / self.staging / 'single.txt'
        source.write_bytes(b'other')
        with self.assertRaisesRegex(ValueError, '指纹已变化'):
            copy_closed_file(self.root, source, self.root / self.output / 'single.txt', 5, sha256(b'other').hexdigest())
        first = self.record(RECEIPTS + self.task + '-000001.json', {'state': 'running'})
        newer = self.record(RECEIPTS + self.task + '-000002.json', {'state': 'complete'})
        self.assertEqual(latest_receipt(self.root, self.task, PROVIDER), newer)
        self.assertEqual(sender.pin(first, RECEIPTS, root=self.root)[0], {'state': 'running'})

    def test_new_click_is_available_only_on_creating_the_original_attempt(self):
        self.assert_one_start_for_folder(100)

    def test_unknown_size_folder_does_not_consume_its_only_start_on_full_g_volume(self):
        self.assert_one_start_for_folder(None)

    def assert_one_start_for_folder(self, budget):
        task_id = 'download-' + '6' * 40
        unified = budget is None
        staging = '统一来件/rv_' + 'a' * 64 + '/母目录' if unified else staging_path(task_id, '母目录')
        (self.root / staging).parent.mkdir(parents=True)
        task_ref = {'path': '_exchange/control/download-tasks/' + task_id + '.json', 'sha256': '0' * 64}
        auth_ref = {'path': '_exchange/control/download-authorizations/' + task_id + '.json', 'sha256': '8' * 64}
        task = {'download_provider': PROVIDER, 'acquisition_scope': 'project_folder', 'authorization_ref': auth_ref,
                'session_id': self.session, 'client_identity': self.client, 'route_revision': 7, 'browser_binding': {'tab': 'pin'},
                'source_folder': staging if unified else self.output, 'staging_folder': staging, 'target_roots': self.targets,
                'folder_budget_bytes': budget, **({'intake_layout': UNIFIED_INTAKE_LAYOUT} if unified else {})}
        auth = {'transfer_task_ref': {'path': 'incoming-task.json', 'sha256': '3' * 64}, 'confirmed_at': self.stamp(5)}
        if unified:
            auth['intake_binding'] = {'layout': UNIFIED_INTAKE_LAYOUT}
        lock = self.root / '.runtime/download/.active-dispatch.json'
        self.record(f'.runtime/download/{task_id}.accepted.json', {'kind': 'dedicated_download', 'accepted': True,
                    'sessionId': self.session, 'sha256': task_ref['sha256'], 'taskId': task_id})
        policy = Mock()
        policy.execution_route.return_value = {'revision': 7, 'task_ref': auth['transfer_task_ref'],
                                               'session_id': self.session, 'browser_binding': task['browser_binding']}
        policy.fresh.return_value = True
        with patch.multiple(desktop, PROJECT=self.root, DISPATCH_LOCK=lock), \
            patch.object(desktop, 'transfer_policy', return_value=policy), \
            patch.object(desktop, 'task_file', side_effect=[(None, task_ref, task), (None, auth_ref, auth)] * (3 if unified else 2)), \
            patch.object(desktop, 'read_desktop_binding', return_value={'session_id': self.session}), \
            patch.object(desktop, 'desktop_preflight', return_value={'session': {'state': 'busy', 'role_verified': True,
                                                                                'identity_verified': True}}), \
            patch.object(desktop, 'download_status', return_value={'download_gate': 'awaiting_verified_runner',
                                                                    'folder_budget_bytes': budget}), \
            patch.object(desktop, 'verify_download_runner'), \
            patch('dsh_baidu_client_download.windows_client', return_value=self.client):
            if unified:
                with patch('dsh_baidu_client_download.shutil.disk_usage', return_value=SimpleNamespace(free=0, total=204)):
                    with self.assertRaisesRegex(ValueError, '实际可用空间'):
                        desktop.reserve_download_folder(task_id)
                self.assertFalse((self.root / ATTEMPTS / (task_id + '.json')).exists())
            original = desktop.reserve_download_folder(task_id)
            retry = desktop.reserve_download_folder(task_id)
        self.assertEqual(original['action'], 'start_once')
        self.assertEqual(retry['action'], 'watch_existing_only')
        self.assertEqual(original['attempt_ref'], retry['attempt_ref'])

    def test_saved_scope_ignores_only_its_exact_old_hold_and_keeps_global_stop(self):
        old = {'scope': 'platform:baidu', 'resolved': False, 'reason': 'original isolated', 'sequence': 1}
        view = {'control_phase':'paused', 'lease':{'held':False}, 'blocks':[old], 'invalid':[]}
        route = {'mode':'dedicated'}
        scope = {'article_id':'166295', 'source_sha256':'0'*64, 'permission':{'hold_id':hold_id(old)}}
        with patch.object(desktop, 'DISPATCH_LOCK', self.root / 'dispatch.lock'):
            self.assertEqual(desktop.download_stage_gate(sender, view, route), 'platform_hold')
            self.assertEqual(desktop.download_stage_gate(sender, view, route, scope), 'awaiting_verified_runner')
            changed = {**old, 'reason':'new official challenge'}
            self.assertEqual(desktop.download_stage_gate(sender, {**view,'blocks':[changed]}, route, scope), 'platform_hold')
            target = {'scope':'article:166295','resolved':False}
            self.assertEqual(desktop.download_stage_gate(sender, {**view,'blocks':[old,target]}, route, scope), 'project_hold')

    def test_post_save_readback_prepares_same_task_without_authorizing_any_effect(self):
        frozen_scope = {'transfer_task_ref':{'path':'original','sha256':'0'*64},'operation_id':'op-'+'1'*64}
        fake = Mock(TASKS='_exchange/control/tasks/', RECEIPTS='_exchange/dsh/receipts/')
        fake.bytes_for.side_effect = sender.bytes_for
        verified = (None,None,{'session_id':self.session},None,None,None,None)
        with patch.multiple(desktop, PROJECT=self.root), patch.object(desktop,'transfer_policy',return_value=fake), \
            patch('dsh_download_authorize.reviewed_transfer',return_value=verified), \
            patch('dsh_download_authorize.require_download_gate'), \
            patch('dsh_download_authorize.saved_download_readback_scope',return_value=frozen_scope):
            first = desktop.prepare_saved_download_readback('fixture-transfer',1,frozen_scope['operation_id'])
            retry = desktop.prepare_saved_download_readback('fixture-transfer',1,frozen_scope['operation_id'])
        self.assertEqual(first,retry)
        record = desktop.read_json(self.root / first['task_path'])
        self.assertFalse(record['execution_allowed'])
        self.assertIsNone(record['authorization_ref'])
        self.assertEqual(record['inputs']['download_readback_scope'],frozen_scope)

    def test_saved_native_readback_notification_is_fenced_by_the_original_attempt(self):
        scope = {'transfer_task_ref':{'path':'original','sha256':'0'*64},'operation_id':'op-'+'1'*64}
        task_id = desktop.saved_download_readback_id(sender, scope)
        identity = {'task_id':task_id, 'download_task_id':self.task, 'operation_id':scope['operation_id']}
        lock = self.root / 'dispatch' / '.active-dispatch.json'
        lock.parent.mkdir()

        def notify(ident):
            self.assertEqual(ident, task_id)
            _, ref, task = desktop.task_file(ident, sender.TASKS)
            self.assertIs(task['execution_allowed'], False)
            self.assertIsNone(task['authorization_ref'])
            self.record('dispatch/'+ident+'.attempt.json', {'taskId':ident, 'sha256':ref['sha256'],
                'sessionId':self.session, 'kind':'dedicated_download_runner_readback'})
            raise ValueError('host result unknown')

        context = (sender, {'mode':'dedicated'}, {}, {}, scope, identity)
        with patch.multiple(desktop, PROJECT=self.root, DISPATCH_LOCK=lock), \
                patch.object(desktop,'_native_saved_download_context',return_value=context), \
                patch.object(sender,'execution_route',return_value=context[1]), \
                patch.object(desktop,'read_desktop_binding',return_value={'session_id':self.session}), \
                patch.object(desktop,'desktop_preflight',return_value={'session':{'read_only_ready':True}}), \
                patch('dsh_download_authorize.require_download_gate'), \
                patch.object(desktop,'notify_readback',side_effect=notify) as delivery:
            self.assertTrue(desktop.saved_download_readback_pending('fixture-transfer'))
            lock.write_bytes(b'busy')
            self.assertEqual(desktop.ensure_saved_download_readback('fixture-transfer')['dispatch_state'], 'dispatch_busy')
            self.assertFalse((self.root / sender.TASKS / f'{task_id}.json').exists())
            lock.unlink()
            self.assertEqual(desktop.ensure_saved_download_readback('fixture-transfer')['dispatch_state'], 'reconcile_required')
            self.assertFalse(desktop.saved_download_readback_pending('fixture-transfer'))
            self.assertEqual(desktop.ensure_saved_download_readback('fixture-transfer')['dispatch_state'], 'reconcile_required')
            _, ref, _ = desktop.task_file(task_id, sender.TASKS)
            self.record('dispatch/'+task_id+'.accepted.json', {'accepted':True, 'taskId':task_id, 'sha256':ref['sha256'],
                                                              'sessionId':self.session})
            self.assertEqual(desktop.ensure_saved_download_readback('fixture-transfer')['dispatch_state'], 'notification_accepted')
            self.record(sender.RECEIPTS + task_id + '.json', {'task_id':task_id, 'task_sha256':ref['sha256'],
                'session_id':self.session, 'producer':'dsh', 'record_type':'dsh_receipt', 'plan_version':'V4',
                'schema_version':1, 'execution_allowed':False})
            self.assertEqual(desktop.ensure_saved_download_readback('fixture-transfer')['dispatch_state'], 'response_received')
            self.assertFalse(desktop.saved_download_readback_pending('fixture-transfer'))
            delivery.assert_called_once_with(task_id)
        self.assertFalse((self.root / self.auth_ref['path']).exists())

    def test_current_runner_uses_pinned_fresh_successor_without_changing_approval(self):
        scope = {'operation_id':'op-'+'1'*64}
        original = {'path':'_exchange/dsh/receipts/original.json','sha256':'2'*64}
        refreshed = {'path':'_exchange/dsh/receipts/refreshed.json','sha256':'3'*64}
        auth = {'download_readback_scope':scope,'runner_receipt_ref':original,'account_readback_ref':original}
        readback = {'execution_allowed':False,'authorization_ref':None,'inputs':{
            'download_readback_scope':scope,'previous_download_readback_ref':original}}
        observed = [(None,None,readback),(None,refreshed,{}),FileNotFoundError()]
        with patch.object(desktop,'task_file',side_effect=observed), patch.object(desktop,'verify_download_runner') as verify:
            self.assertEqual(desktop.verify_current_download_runner(auth,sender,{'session_id':self.session}),original)
        validated = verify.call_args.args[0]
        self.assertEqual(validated['runner_receipt_ref'],refreshed)
        self.assertEqual(validated['account_readback_ref'],refreshed)
        self.assertEqual(auth['runner_receipt_ref'],original)

    def saved_runner_fixture(self):
        prior = {'browserSession': 'browser:10000000-0000-4000-8000-000000000001',
                 'accountTab': 'tab:10000000-0000-4000-8000-000000000002',
                 'panTab': 'tab:10000000-0000-4000-8000-000000000003'}
        current = {'browserSession': 'browser:20000000-0000-4000-8000-000000000001',
                   'accountTab': 'tab:20000000-0000-4000-8000-000000000002'}
        scope = {'browser_binding': prior, 'target_root_id': '4444', 'target': '/apps/课程/收件', 'root_name': '母目录'}
        proof = {'download_readback_scope': scope, 'browser_binding': current, 'official_account_logged_in': True,
                 'official_challenge_visible': False, 'verified_web_root_id': '4444', 'verified_client_root_name': '母目录',
                 'root_download_control_read_only': True, 'cloud_subdirectories_entered_or_listed': False,
                 'client_identity': self.client, 'provider': PROVIDER, 'transfer_panel_verified': True,
                 'folder_download_controls_verified': True, 'client_account_ref': self.account, 'same_account_verified': True,
                 'cloud_submissions': 0, 'observed_at': self.stamp(10),
                 'browser_recovery': {'prior_browser_session': prior['browserSession'], 'prior_instance_unavailable': True,
                                      'target_tab_id': current['accountTab'], 'direct_parent_only': True},
                 'same_account_evidence': {'basis': 'official_stable_identity_match', 'web_account_sha256': 'a' * 64,
                                           'client_account_sha256': 'a' * 64}}
        return scope, proof

    def verify_saved_runner_fixture(self, scope, proof, *, authorization=None, handler=None):
        runner_ref = {'path': '_exchange/dsh/receipts/confirmed.json', 'sha256': 'b' * 64}
        task_ref = {'path': '_exchange/control/tasks/confirmed.json', 'sha256': 'c' * 64}
        auth = {**self.auth, 'download_provider': PROVIDER, 'download_readback_scope': scope,
                'runner_receipt_ref': runner_ref, 'account_readback_ref': runner_ref, **(authorization or {})}
        task = {'inputs': {'kind': 'dedicated_download_runner_readback', 'download_provider': PROVIDER,
                           'download_readback_scope': scope}}
        receipt = {'task_sha256': task_ref['sha256'], 'session_id': self.session, 'cwd': str(self.root),
                   'execution_allowed': False, 'state': 'ready_for_review', 'result': {CLIENT_RECEIPT_TYPE: proof}}
        policy = Mock(TASKS='_exchange/control/tasks/', RECEIPTS='_exchange/dsh/receipts/')
        policy.pin.return_value = (receipt, b'fixture')
        policy.fresh.side_effect = sender.fresh
        with patch.object(desktop, 'PROJECT', self.root), \
                patch.object(desktop, 'task_file', return_value=(None, task_ref, task)), \
                patch.object(desktop, 'preflight_task', return_value={'dispatch_state': 'response_received'}), \
                patch('dsh_baidu_client_download.windows_client', return_value=self.client), \
                patch('dsh_baidu_web_handoff.registered_baidu_browser_handoff', return_value=handler):
            return desktop.verify_download_runner(auth, policy, {'session_id': self.session}, clock=self.now)

    def test_restart_download_accepts_same_official_account_or_exact_private_object_on_current_parent(self):
        scope, proof = self.saved_runner_fixture()
        self.assertEqual(self.verify_saved_runner_fixture(scope, proof)['path'], '_exchange/dsh/receipts/confirmed.json')
        object_match = {'basis': 'official_private_target_object_match', 'web_target_root_id': '4444',
                        'client_target_root_id': '4444', 'web_target_parent': scope['target'], 'client_target_parent': scope['target']}
        self.verify_saved_runner_fixture(scope, {**proof, 'same_account_evidence': object_match})
        old = {key: value for key, value in proof.items() if key not in ('browser_recovery', 'same_account_evidence')}
        self.verify_saved_runner_fixture(scope, {**old, 'browser_binding': scope['browser_binding']})
        self.assertEqual(scope['browser_binding']['browserSession'], 'browser:10000000-0000-4000-8000-000000000001')

    def test_official_web_download_uses_exact_saved_parent_and_verified_client_g_destination(self):
        scope, proof = self.saved_runner_fixture()
        operation = 'op-' + 'a' * 64
        child = 'transfer-' + 'b' * 40
        auth = {'folder_initiation': desktop.WEB_FOLDER_HANDOFF, 'operation_id': operation, 'item_rank': 1,
                'transfer_task_ref': {'path': f'_exchange/control/tasks/{child}.json'}}
        download_id = 'download-' + sha256(f'{child}:1:{operation}'.encode()).hexdigest()[:40]
        parent = (self.root / staging_path(download_id, scope['root_name'])).parent
        handler = {'running_client_pinned': True, 'client_binary_sha256': self.client['binary_sha256']}
        handoff = {'method': desktop.WEB_FOLDER_HANDOFF, 'web_target_parent': scope['target'],
                   'web_root_id': scope['target_root_id'], 'staging_parent_readback': str(parent),
                   'configured_destination_confirmed': True, 'other_downloads_active': False, 'handler': handler}
        proof.update(web_client_handoff=handoff, verified_client_root_name=None, same_account_verified=False,
                     same_account_evidence=None, folder_download_controls_verified=False)
        self.verify_saved_runner_fixture(scope, proof, authorization=auth, handler=handler)
        for changes in ({'staging_parent_readback': str(parent.parent)}, {'web_root_id': '5555'},
                        {'other_downloads_active': True}, {'handler': {**handler, 'running_client_pinned': False}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.verify_saved_runner_fixture(scope, {**proof, 'web_client_handoff': {**handoff, **changes}},
                                                 authorization=auth, handler=handler)

    def test_restart_download_rejects_unproven_account_target_or_freshness(self):
        scope, proof = self.saved_runner_fixture()
        for changes in (
            {'same_account_evidence': {'basis': 'matching_folder_name'}},
            {'same_account_evidence': {**proof['same_account_evidence'], 'client_account_sha256': 'b' * 64}},
            {'same_account_evidence': {'basis': 'official_private_target_object_match', 'web_target_root_id': '4444',
                                       'client_target_root_id': '5555', 'web_target_parent': scope['target'],
                                       'client_target_parent': scope['target']}},
            {'browser_recovery': {**proof['browser_recovery'], 'direct_parent_only': False}},
            {'browser_recovery': {**proof['browser_recovery'], 'target_tab_id': 'tab:20000000-0000-4000-8000-000000000005'}},
            {'verified_web_root_id': '5555'},
            {'official_challenge_visible': True},
            {'observed_at': self.stamp(301)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.verify_saved_runner_fixture(scope, {**proof, **changes})
