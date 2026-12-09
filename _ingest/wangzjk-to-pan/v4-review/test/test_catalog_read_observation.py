from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[4] / '_tools'))
from dsh_download_receipt import local_file, verify_download_receipt


class CatalogReadObservation(unittest.TestCase):
    def test_browsing_uses_metadata_but_execution_rejects_corrupt_equal_length_content(self):
        with TemporaryDirectory(dir=Path(__file__).parent) as scratch:
            root=Path(scratch).resolve()
            file=root/'asset.bin'
            file.write_bytes(b'changed!')
            expected=sha256(b'original').hexdigest()
            with patch('dsh_download_receipt.sha256',side_effect=AssertionError('browsing hashed content')):
                self.assertEqual(local_file(root,file,size=8,fingerprint=expected,verify_bytes=False)['bytes'],8)
            with self.assertRaisesRegex(ValueError,'指纹'):
                local_file(root,file,size=8,fingerprint=expected)
            with self.assertRaisesRegex(ValueError,'执行门禁'):
                verify_download_receipt(root,authorization_ref=None,transfer_task_ref=None,
                    expected_session='unused',verify_bytes=False,for_execution_gate=True)


if __name__ == '__main__': unittest.main()
