"""Historical web access reuses explicit publication identities, never title guesses."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from native_reader import obsidian_href
from web_reader import (HISTORICAL_INDEX, HISTORICAL_KIND, HISTORICAL_STATE,
                        asset_content, historical_edition, historical_web_book_id,
                        resolve_edition, web_book_id)


class HistoricalWebReaderTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / "分析目标下载地址/分类/分析结果"
        self.entry = self.vault / "历史课程/课件/历史课程.md"
        self.package = self.root / "整理结果/课程教材/原制作包"
        self.source = self.entry.parent.parent / "原始资料"
        self.source.mkdir(parents=True)
        self.entry.parent.mkdir()
        self.body = "# 历史课程\n\n![原图](原图/图.png)\n\n原有教学内容。\n"
        self.entry.write_text(self.body, encoding="utf-8", newline="\n")
        self.edition = sha256(self.entry.read_bytes()).hexdigest()
        self.image = self.entry.parent / "原图/图.png"
        self.image.parent.mkdir()
        self.image.write_bytes(b"fixture-image")
        self.image_hash = sha256(self.image.read_bytes()).hexdigest()
        intake = b'{"schema":1,"fixture":true}\n'
        self.write_bytes(self.package / ".course/ledger/intake.json", intake)
        self.write(self.package / ".course/project.json", {"schema": 1, "origin": str(self.source)})
        source_hash = "a" * 64
        identity = sha256(f"worldanalysis-historical-textbook-v1\0{source_hash}\0{self.edition}".encode()).hexdigest()
        self.row = {
            "id": "historical_" + identity, "status": HISTORICAL_STATE, "title": "历史课程",
            "entry": self.relative(self.entry), "vault": self.relative(self.vault),
            "source": self.relative(self.source), "package": self.relative(self.package),
            "edition_sha256": self.edition, "original_edition_sha256": self.edition,
            "source_sha256": source_hash, "intake_sha256": sha256(intake).hexdigest(),
            "publication_receipt": self.relative(self.package / f".course/ledger/publications/{self.edition}.json"),
            "reader_receipt": self.relative(self.package / ".course/ledger/obsidian-delivery.json"),
            "historical_readback_timestamp": "2026-11-21T13:41:34+00:00",
        }
        self.signed = {"schema": 1, "body": self.body,
                       "outputs": {"课件/00 开始学习.md": self.edition, "课件/原图/图.png": self.image_hash},
                       "review": {"snapshot": {"text_sha256": self.edition,
                                                "images": {"原图/图.png": self.image_hash}, "companions": {}}}}
        self.delivery = {"entry": str(self.entry), "uri": obsidian_href(self.entry), "sha256": self.edition,
                         "installed_at": self.row["historical_readback_timestamp"], "observation": {
                             "entry": str(self.entry), "sha256": self.edition, "mode": "preview",
                             "reopened": True, "reached_bottom": True}}
        self.write(self.root / self.row["publication_receipt"], self.signed)
        self.write(self.root / self.row["reader_receipt"], self.delivery)
        self.store([self.row])
        self.roots = patch("web_reader.reader_roots", return_value=(self.vault,))
        self.roots.start()
        self.addCleanup(self.roots.stop)

    def relative(self, path):
        return path.relative_to(self.root).as_posix()

    @staticmethod
    def write_bytes(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    @classmethod
    def write(cls, path, data):
        cls.write_bytes(path, json.dumps(data, ensure_ascii=False).encode())

    def store(self, rows):
        self.write(self.root / HISTORICAL_INDEX, {"schema": 1, "kind": HISTORICAL_KIND, "entries": rows})

    def test_registered_historical_edition_resolves_without_an_own_project_and_serves_pinned_image(self):
        expected = web_book_id(obsidian_href(self.entry))
        self.assertEqual(historical_web_book_id(self.root, self.row), expected)
        edition = resolve_edition(SimpleNamespace(reader_data=lambda: {"projects": []}), self.root, expected)
        self.assertEqual((edition.entry, edition.markdown, edition.fingerprint), (self.entry, self.body, self.edition))
        _, image = asset_content(edition, sha256("课件/原图/图.png".encode()).hexdigest())
        self.assertEqual(image, b"fixture-image")
        with self.assertRaises(ValueError):
            asset_content(edition, sha256("../秘密.txt".encode()).hexdigest())
        self.image.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            asset_content(edition, sha256("课件/原图/图.png".encode()).hexdigest())

    def test_a_title_or_unregistered_record_cannot_grant_access(self):
        altered = {**self.row, "title": "另一个标题"}
        self.assertIsNone(historical_web_book_id(self.root, altered))
        self.store([])
        self.assertIsNone(historical_web_book_id(self.root, self.row))

    def test_ambiguous_or_rebound_identity_cannot_grant_access(self):
        self.store([self.row, deepcopy(self.row)])
        self.assertIsNone(historical_web_book_id(self.root, self.row))
        changed = {**self.row, "source_sha256": "b" * 64}
        self.store([changed])
        self.assertIsNone(historical_web_book_id(self.root, changed))
        escaped = {**self.row, "entry": "../outside.md"}
        self.store([escaped])
        self.assertIsNone(historical_web_book_id(self.root, escaped))
        self.store([self.row, {"id": "unrelated-invalid-row", "entry": None}])
        edition = resolve_edition(SimpleNamespace(reader_data=lambda: {"projects": []}), self.root,
                                  web_book_id(obsidian_href(self.entry)))
        self.assertEqual(edition.fingerprint, self.edition)

    def test_changed_body_snapshot_reader_or_intake_is_rejected(self):
        self.entry.write_text(self.body + "变动", encoding="utf-8", newline="\n")
        self.assertIsNone(historical_web_book_id(self.root, self.row))
        self.entry.write_text(self.body, encoding="utf-8", newline="\n")
        self.signed["review"]["snapshot"]["text_sha256"] = "0" * 64
        self.write(self.root / self.row["publication_receipt"], self.signed)
        self.assertIsNone(historical_web_book_id(self.root, self.row))
        self.signed["review"]["snapshot"]["text_sha256"] = self.edition
        self.write(self.root / self.row["publication_receipt"], self.signed)
        self.delivery["observation"]["reached_bottom"] = False
        self.write(self.root / self.row["reader_receipt"], self.delivery)
        self.assertIsNone(historical_web_book_id(self.root, self.row))
        self.delivery["observation"]["reached_bottom"] = True
        self.write(self.root / self.row["reader_receipt"], self.delivery)
        (self.package / ".course/ledger/intake.json").write_bytes(b"changed")
        self.assertIsNone(historical_web_book_id(self.root, self.row))

    def test_missing_unreviewed_or_escaping_assets_never_become_web_permissions(self):
        self.signed["outputs"]["配套资料/../../秘密.txt"] = "0" * 64
        self.write(self.root / self.row["publication_receipt"], self.signed)
        self.assertIsNone(historical_web_book_id(self.root, self.row))
        del self.signed["outputs"]["配套资料/../../秘密.txt"]
        self.signed["review"]["snapshot"]["images"] = {}
        self.write(self.root / self.row["publication_receipt"], self.signed)
        self.assertIsNone(historical_web_book_id(self.root, self.row))
        self.signed["review"]["snapshot"]["images"] = {"原图/图.png": self.image_hash}
        del self.signed["outputs"]["课件/原图/图.png"]
        self.write(self.root / self.row["publication_receipt"], self.signed)
        self.assertIsNone(historical_web_book_id(self.root, self.row))
        self.signed["outputs"]["课件/原图/图.png"] = self.image_hash
        self.write(self.root / self.row["publication_receipt"], self.signed)
        self.image.unlink()
        self.assertIsNone(historical_web_book_id(self.root, self.row))

    def test_a_reuse_alias_with_no_own_project_does_not_fall_through_to_history(self):
        project = {"textbook": {"entry": str(self.entry), "relation": "same_source_reuse"}}
        with self.assertRaises(ValueError):
            resolve_edition(SimpleNamespace(reader_data=lambda: {"projects": [project]}), self.root,
                            web_book_id(obsidian_href(self.entry)))


if __name__ == "__main__":
    unittest.main()
