from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from native_reader import obsidian_href
from web_reader import Edition, asset_content, markdown_blocks, resolve_edition, web_book_id, web_read


class WebReaderTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.entry = self.root / "课件/教材.md"
        self.entry.parent.mkdir()
        self.markdown = (
            "# 课程\n\n正文与 **步骤**，\n"
            "[打开发放练习](../配套资料/练习.md)，[尝试越界](../../秘密.txt)。\n"
            "<!-- 内部出处 -->\n\n![样图|500](原图/图.png)\n"
            "\n<script>alert(1)</script>\n"
        )
        self.entry.write_text(self.markdown, encoding="utf-8", newline="\n")
        self.asset_name = "配套资料/练习.md"
        self.asset = self.root / self.asset_name
        self.asset.parent.mkdir()
        self.asset.write_text("| 条件 | 操作 |\n| --- | --- |\n| 满足 | 执行 |\n", encoding="utf-8")
        self.image_name = "课件/原图/图.png"
        self.image = self.root / self.image_name
        self.image.parent.mkdir()
        self.image.write_bytes(b"image bytes")
        href = obsidian_href(self.entry)
        self.edition = Edition(self.entry, "正式教材", href, web_book_id(href), self.digest(self.entry.read_bytes()),
                               self.markdown, {name: self.digest(path.read_bytes()) for name, path in
                                               ((self.asset_name, self.asset), (self.image_name, self.image))})

    @staticmethod
    def digest(raw):
        return sha256(raw).hexdigest()

    def test_blocks_reference_only_same_edition_assets_and_preserve_table(self):
        asset_id = self.digest(self.asset_name.encode("utf-8"))
        with patch("web_reader.resolve_edition", return_value=self.edition):
            body, mime = web_read(None, self.root, "content", urlencode({"book": self.edition.book}))
            self.assertEqual(mime, "application/json")
            self.assertEqual(body["edition_sha256"], self.edition.fingerprint)
            self.assertNotIn("内部出处", str(body))
            self.assertNotIn("秘密.txt", str(body))
            self.assertIn("<script>alert(1)</script>", str(body))  # Delivered only as a JSON text part.
            self.assertIn({"kind": "companion", "text": "打开发放练习", "target": asset_id},
                          body["blocks"][1]["parts"])
            image = body["blocks"][2]
            self.assertEqual((image["kind"], image["text"]), ("image", "样图"))
            result, mime = web_read(None, self.root, "asset", image["target"].split("?", 1)[1])
            self.assertEqual((result, mime), (b"image bytes", "image/png"))
            companion, _ = web_read(None, self.root, "content", urlencode({
                "book": self.edition.book, "edition": self.edition.fingerprint, "companion": asset_id,
            }))
            self.assertEqual(companion["blocks"][0]["kind"], "table")
            self.assertEqual(companion["blocks"][0]["rows"][0][1], [{"kind": "text", "text": "执行"}])

    def test_raw_paths_wrong_edition_and_changed_assets_are_rejected(self):
        with patch("web_reader.resolve_edition", return_value=self.edition) as resolve:
            with self.assertRaises(ValueError):
                web_read(None, self.root, "content", "book=" + str(self.entry))
            resolve.assert_not_called()
            with self.assertRaises(ValueError):
                web_read(None, self.root, "content", urlencode({
                    "book": self.edition.book, "edition": "0" * 64, "companion": self.digest(self.asset_name.encode()),
                }))
        self.asset.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            asset_content(self.edition, self.digest(self.asset_name.encode()))
        with self.assertRaises(ValueError):
            asset_content(self.edition, self.digest("任意文件".encode()))

    def test_entry_must_be_registered_currently_and_bytes_must_match(self):
        textbook = {"entry": str(self.entry), "current_sha256": self.edition.fingerprint}
        local = Mock()
        local.reader_data.return_value = {"projects": [{"textbook": textbook}]}
        local.project_view.return_value = {"web_book_id": self.edition.book,
                                           "obsidian_href": self.edition.href, "title": self.edition.title}
        with (patch("web_reader.reader_roots", return_value=[self.root]),
              patch("web_reader.publication_assets", return_value={})):
            observed = resolve_edition(local, self.root, self.edition.book)
            self.assertEqual(observed.markdown, self.markdown)
            with self.assertRaises(ValueError):
                resolve_edition(local, self.root, "f" * 64)
            self.entry.write_bytes(b"new")
            with self.assertRaises(ValueError):
                resolve_edition(local, self.root, self.edition.book)
