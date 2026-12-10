from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from native_reader import obsidian_href
from web_reader import Edition, asset_content, markdown_blocks, resolve_edition, web_book_id, web_read


class WebReaderTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(dir=Path(__file__).resolve().parent)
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
        textbook = {"relation": "own", "entry": str(self.entry), "current_sha256": self.edition.fingerprint}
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

    def test_folded_original_appendix_preserves_escaped_names_and_approved_companion(self):
        source = ("# 正文\n\n> [!info]- 原课与配套资料\n>\n"
                  r"> - 第25讲 · [\[25\]--讲解.mp4](../%E5%8E%9F%E5%A7%8B%E8%B5%84%E6%96%99/%5B25%5D.mp4)" "\n>\n"
                  "> ### 配套资料\n> [练习](../配套资料/练习.md)\n\n## 后续正文\n")
        blocks = markdown_blocks(self.edition, source)
        self.assertEqual([b['kind'] for b in blocks], ['heading', 'callout', 'heading'])
        appendix = blocks[1]
        self.assertTrue(appendix['collapsed'])
        self.assertEqual(appendix['source_block_count'], 6)
        self.assertEqual(appendix['title'], [{'kind': 'text', 'text': '原课与配套资料'}])
        original = appendix['blocks'][0]['items'][0][1]
        self.assertEqual(original, {'kind': 'desktop_only', 'text': '[25]--讲解.mp4'})
        companion = appendix['blocks'][2]['parts'][0]
        self.assertEqual(companion['kind'], 'companion')
        self.assertEqual(companion['target'], self.digest(self.asset_name.encode('utf-8')))
        self.assertNotIn('%E5%', str(blocks))
        self.assertNotIn(r'\[25\]', str(blocks))

    def test_code_stays_literal_open_callouts_and_deep_quotes_are_bounded(self):
        source = '```text\n> [!info]- 字面示例\n```\n> [!note]+ 使用提示\n> **保持条件**\n'
        blocks = markdown_blocks(self.edition, source)
        self.assertEqual(blocks[0], {'kind': 'code_block', 'text': '> [!info]- 字面示例'})
        self.assertFalse(blocks[1]['collapsed'])
        self.assertEqual(blocks[1]['blocks'][0]['parts'][0], {'kind': 'strong', 'text': '保持条件'})
        deep = '\n'.join('> ' * level + '[!info]- 说明' for level in range(1, 81))
        count, tree = 0, markdown_blocks(self.edition, deep)
        while tree and tree[0]['kind'] == 'callout':
            count += 1
            tree = tree[0]['blocks']
        self.assertEqual(count, 8)

    def test_preserved_web_edition_requires_same_batch_and_formal_child_receipt_and_matching_assets(self):
        def save(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        guide_image_name = "配套资料/同版指南图.png"
        guide_image = self.root / guide_image_name
        guide_image.write_bytes(b"registered guide image")
        self.asset.write_text(self.asset.read_text(encoding="utf-8")
                              + "\n![指南图](同版指南图.png)\n![未登记图](未登记.png)\n", encoding="utf-8")
        self.edition.assets.update({guide_image_name: self.digest(guide_image.read_bytes()),
                                    self.asset_name: self.digest(self.asset.read_bytes())})
        parent_body = "# Signed parent\n"
        parent = self.digest(parent_body.encode("utf-8"))
        child = self.edition.fingerprint
        package = self.root / "整理结果/课程包"
        ledger = package / ".course/ledger"
        manifest_path = self.root / "整理结果/批次.json"
        publication = {"entry": str(self.entry), "sha256": parent, "reader_sha256": child}
        save(manifest_path, {"projects": [{"id": "course", "package": str(package), "publication": publication}]})
        parent_only = "配套资料/仅父版.md"
        save(ledger / f"publications/{parent}.json", {"schema": 1, "body": parent_body,
            "review": {"snapshot": {"text_sha256": parent}}, "outputs": {**self.edition.assets, parent_only: "a" * 64}})
        preserved = ledger / "preservation" / child
        manifest = preserved / "独立成品清单.json"
        save(manifest, {"parent_body_sha256": parent, "derived_body_sha256": child,
                        "formal_entry": str(self.entry), "course_dir": self.root.name, "note": "课件/教材.md",
                        "retained": {
                            self.image_name: {"sha256": self.edition.assets[self.image_name], "role": "figure"},
                            self.asset_name: {"sha256": self.edition.assets[self.asset_name], "role": "companion"},
                            guide_image_name: {"sha256": self.edition.assets[guide_image_name], "role": "companion"},
                        }})
        save(preserved / "install.json", {"record_type": "course_preservation_install", "entry": str(self.entry),
            "parent_body_sha256": parent, "derived_body_sha256": child, "manifest_sha256": self.digest(manifest.read_bytes())})
        formal = preserved / "formal-reader.json"
        save(formal, {"checks": [{"file": f"{self.root.name}/课件/教材.md", "document_sha256": child,
                                  "mode": "preview", "reopened": True, "reachedBottom": True}]})
        book = {"relation": "own", "entry": str(self.entry), "current_sha256": child, "registered_sha256": parent,
                "state": "registered_independent_derivative_matches",
                "preservation": {"parent_body_sha256": parent, "derived_body_sha256": child,
                                 "formal_reader_state": "verified"}}
        local = Mock()
        local.reader_data.return_value = {"projects": [{"textbook": book, "local_project_id": "course",
                                                       "evidence": {"manifest": str(manifest_path)}}]}
        local.project_view.return_value = {"web_book_id": self.edition.book, "obsidian_href": self.edition.href,
            "title": self.edition.title, "textbook_integrity": "same_verified_independent_derivative"}
        with patch("web_reader.reader_roots", return_value=[self.root]):
            edition = resolve_edition(local, self.root, self.edition.book)
            self.assertEqual(edition.assets, self.edition.assets)
            companion, _ = web_read(local, self.root, "content", urlencode({
                "book": self.edition.book, "edition": child, "companion": self.digest(self.asset_name.encode("utf-8")),
            }))
            self.assertEqual(companion["blocks"][0]["kind"], "table")
            image = companion["blocks"][1]
            self.assertEqual((image["kind"], image["text"]), ("image", "指南图"))
            raw, mime = web_read(local, self.root, "asset", image["target"].split("?", 1)[1])
            self.assertEqual((raw, mime), (guide_image.read_bytes(), "image/png"))
            self.assertEqual(companion["blocks"][2]["parts"][0]["kind"], "desktop_only")
            guide_image.write_bytes(b"changed after publication")
            with self.assertRaisesRegex(ValueError, "版本已变化"):
                web_read(local, self.root, "asset", image["target"].split("?", 1)[1])
            with self.assertRaisesRegex(ValueError, "不属于本版"):
                asset_content(edition, self.digest(parent_only.encode("utf-8")))
            save(manifest_path, {"projects": [{"id": "course", "package": str(package),
                "publication": {**publication, "reader_sha256": "0" * 64}}]})
            with self.assertRaisesRegex(ValueError, "暂不可读"):
                resolve_edition(local, self.root, self.edition.book)
            save(manifest_path, {"projects": [{"id": "course", "package": str(package), "publication": publication}]})
            formal.unlink()
            with self.assertRaisesRegex(ValueError, "暂不可读"):
                resolve_edition(local, self.root, self.edition.book)
