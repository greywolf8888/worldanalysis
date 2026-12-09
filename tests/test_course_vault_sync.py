"""Check course installation and the reader catalog in temporary Obsidian vaults."""
from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote, unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_tools/course_production"))

from project import ENTRY, CourseProject, named_entry, put, sha, write
import vault_delivery
from vault_catalog import CATALOG, END, LEGACY_CATALOG, START, refresh_catalog
from vault_dates import same_edition


class CourseVaultSyncTest(unittest.TestCase):

    def reader_candidate(self, project, publication):
        tester = {"thread_id": "independent-fixture", "role": "测试agent", "reviewed_at": "2026-12-01T10:12:00+08:00"}
        parent = sha(project.entry)
        publication["review"] = {"independent_fact_review": {"reviewer": tester},
                                 "snapshot": {"evidence": {"ledger/intake.json": sha(project.intake)}}}
        publication["obsidian"] = {"checks": [{"document_sha256": parent, "reachedBottom": True}]}
        put(project.ledger / f"publications/{parent}.json", publication)
        body = self.root / "阅读精修.md"
        review = self.root / "阅读精修验收.json"
        write(body, publication["body"].replace("## 实操", "## 跟着做"))
        put(review, {"schema_version": 1, "record_type": "course_reader_revision_review",
                     "parent_body_sha256": sha(project.entry), "reader_body_sha256": sha(body),
                     "decision": "通过", "reviewer": tester, "review_note": "核对模拟教学内容、图和材料链接。"})
        return body, review


    def test_reader_revision_is_bound_to_independent_approval_and_kept_by_deliver(self):
        project, publication = self.course("阅读精修课")
        normal = vault_delivery.install(project, publication, self.vault)
        entry = Path(normal["entry"])
        exact = self.reader_candidate(project, publication)
        installed = vault_delivery.install(project, publication, reader_revision=exact)
        self.assertEqual(installed["entry"], str(entry))
        self.assertEqual(installed["publication_sha256"], sha(project.entry))
        self.assertEqual(installed["sha256"], sha(exact[0]))
        self.assertEqual(sha(entry), sha(exact[0]))
        self.assertIsNone(installed["observation"])
        self.assertEqual(vault_delivery.verify_installed(project, publication, installed), entry)
        self.assertEqual(vault_delivery.install(project, publication), installed)
        render = project.work / vault_delivery.RENDER_DIR / f"{installed['sha256']}.json"
        put(render, {"checks": [{"document_sha256": installed["sha256"],
            "file": entry.relative_to(self.vault).as_posix(), "images": [{"name": self.image.name}],
            "sections": ["跟着做"], "mode": "preview", "reachedBottom": True, "reopened": True,
            "horizontalOverflow": False, "visibleCitations": [], "closedAppendices": []}]})
        observation = vault_delivery.automated_observation(project, publication, installed, render)
        vault_delivery.confirm(project, publication, observation)
        status = vault_delivery.delivery_status(project, publication, required=True)
        self.assertEqual(status["status"], "已记录日常库重开")
        self.assertEqual(status["publication_sha256"], sha(project.entry))
        self.assertEqual(same_edition(project.folder, self.vault)["parent_sha256"], sha(project.entry))
        write(entry, "# 用户写了不同的内容\n")
        with self.assertRaisesRegex(ValueError, "保留读者修改"):
            vault_delivery.install(project, publication)
        self.assertEqual(entry.read_text(encoding="utf-8"), "# 用户写了不同的内容\n")
        newer = self.edition(project, "经独立核验的新父版")
        with self.assertRaisesRegex(ValueError, "原课程具名测试角色"):
            vault_delivery.install(project, newer, reader_revision=exact)


    def test_reader_revision_deliver_resumes_when_note_changed_but_state_write_was_interrupted(self):
        project, publication = self.course("中断时恢复精修")
        normal = vault_delivery.install(project, publication, self.vault)
        exact = self.reader_candidate(project, publication)
        with patch.object(vault_delivery, "put", side_effect=OSError("模拟保存交付状态前中断")):
            with self.assertRaisesRegex(OSError, "中断"):
                vault_delivery.install(project, publication, reader_revision=exact)
        entry = Path(normal["entry"])
        self.assertEqual(sha(entry), sha(exact[0]))
        self.assertEqual(vault_delivery.delivery(project), normal)
        self.assertEqual(vault_delivery.delivery_status(project, publication)["status"], "阅读库文件待核对")
        resumed = vault_delivery.install(project, publication)
        self.assertEqual(sha(entry), sha(exact[0]))
        self.assertEqual(vault_delivery.verify_installed(project, publication, resumed), entry)

    image = Path("课件/原图/操作图.png")
    original = Path("原始资料/说明.txt")

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.vault = self.root / "日常阅读库"
        (self.vault / ".obsidian").mkdir(parents=True)
        self.catalog = self.vault / CATALOG
        self.legacy_catalog = self.vault / LEGACY_CATALOG

    def course(self, name):
        source = self.root / "原件" / name
        write(source / "说明.txt", f"{name}的原始说明。\n")
        project = CourseProject.initialize(source, self.root / "课程包" / name)
        picture = project.folder / self.image
        picture.parent.mkdir(parents=True)
        picture.write_bytes(b"fixture image bytes used for publication hash checks")
        return project, self.edition(project, "发布稿")

    def edition(self, project, heading):
        body = (f"# {heading}\n\n## 实操\n\n"
                "![原图](原图/操作图.png)\n\n[原始说明](../原始资料/说明.txt)\n")
        write(project.entry, body)
        return {"body": body, "outputs": {ENTRY.as_posix(): sha(project.entry),
                                          self.image.as_posix(): sha(project.folder / self.image)}}

    def assert_present_in_catalog(self, name):
        entry = named_entry(self.vault / name)
        relative = "../" + entry.relative_to(self.vault).as_posix()
        page = self.catalog.read_text(encoding="utf-8")
        self.assertIn(f"]({quote(relative, safe='/')})", page)
        self.assertEqual((self.catalog.parent / relative).resolve(), entry)

    def write_legacy_catalog(self, trailing=""):
        page = (f"\ufeff# 项目总览\r\n\r\n{START}\r\n\r\n"
                "已发布 **1** 个项目。教材发布后自动加入本页，最近更新在前。\r\n\r\n"
                "- [旧测试](旧测试/课件/旧测试.md) · 10-01 08:30:00\r\n\r\n"
                f"{END}\r\n{trailing}")
        data = page.encode("utf-8")
        self.legacy_catalog.write_bytes(data)
        return data

    def test_first_install_is_visible_only_as_a_complete_course(self):
        name = "第2项 图文练习"
        project, publication = self.course(name)
        target = self.vault / name
        copied = []
        copy = vault_delivery.copy_file

        def observe_copy(source, destination, digest):
            self.assertFalse(target.exists(), "a course folder became visible while preparing files")
            self.assertFalse(destination.is_relative_to(self.vault))
            copy(source, destination, digest)
            self.assertFalse(target.exists(), "a partially populated course folder was visible")
            copied.append(source)

        with patch.object(vault_delivery, "copy_file", side_effect=observe_copy):
            state = vault_delivery.install(project, publication, self.vault, name)

        self.assertEqual(CATALOG, Path("00 入口/00 项目总览.md"))
        self.assertFalse(self.legacy_catalog.exists())
        self.assertEqual(set(copied), {project.entry, project.folder / self.image, project.folder / self.original})
        self.assertEqual(Path(state["entry"]), named_entry(target))
        self.assertEqual(vault_delivery.verify_installed(project, publication, state), named_entry(target))
        self.assert_present_in_catalog(name)

    def test_failed_copy_keeps_partial_course_out_of_the_vault_and_catalog(self):
        existing, current = self.course("已发布的项目")
        vault_delivery.install(existing, current, self.vault)
        before = self.catalog.read_bytes()
        name = "没完整拷完的课程"
        project, publication = self.course(name)
        copy = vault_delivery.copy_file

        def fail_after_creating_a_partial_file(source, destination, digest):
            if destination.name == self.image.name:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(b"truncated")
                raise OSError("interrupted fixture copy")
            copy(source, destination, digest)

        with patch.object(vault_delivery, "copy_file", side_effect=fail_after_creating_a_partial_file):
            with self.assertRaisesRegex(OSError, "interrupted fixture copy"):
                vault_delivery.install(project, publication, self.vault)

        self.assertFalse((self.vault / name).exists())
        self.assertIsNone(vault_delivery.delivery(project))
        self.assertEqual(self.catalog.read_bytes(), before)
        self.assertNotIn(name, unquote(self.catalog.read_text(encoding="utf-8")))

        state = vault_delivery.install(project, publication, self.vault)
        self.assertEqual(vault_delivery.verify_installed(project, publication, state), named_entry(self.vault / name))
        self.assert_present_in_catalog(name)

    def test_first_install_creates_missing_business_category_and_version_parents(self):
        category = "技术工具与自动化"
        version = "rv_" + "1" * 64
        for parent, name in ((category, "首次归档项目"), (f"{category}/{version}", "同名版本项目")):
            with self.subTest(parent=parent):
                project, publication = self.course(name)
                folder = f"{parent}/{name}"
                target = self.vault / folder
                self.assertFalse(target.parent.exists())
                copy = vault_delivery.copy_file

                def observe_copy(source, destination, digest):
                    self.assertFalse(target.exists(), "a partial course became visible before installation")
                    copy(source, destination, digest)
                    self.assertFalse(target.exists(), "a partial course became visible during copying")

                with patch.object(vault_delivery, "copy_file", side_effect=observe_copy):
                    state = vault_delivery.install(project, publication, self.vault, folder)

                self.assertEqual(state["folder"], folder)
                self.assertEqual(vault_delivery.verify_installed(project, publication, state), named_entry(target))
                self.assert_present_in_catalog(folder)

    def test_category_redirected_under_install_lock_cannot_publish_outside_the_vault(self):
        refresh_catalog(self.vault)
        before = self.catalog.read_bytes()
        project, publication = self.course("被重定向的项目")
        category = self.vault / "技术工具与自动化"
        outside = self.root / "库外目录"
        outside.mkdir()
        lock = vault_delivery.file_lock

        @contextmanager
        def redirect_after_lock(*args, **kwargs):
            with lock(*args, **kwargs):
                if sys.platform == "win32":
                    import _winapi

                    _winapi.CreateJunction(str(outside), str(category))
                    self.addCleanup(category.rmdir)
                else:
                    category.symlink_to(outside, target_is_directory=True)
                yield

        with patch.object(vault_delivery, "file_lock", side_effect=redirect_after_lock):
            with self.assertRaisesRegex(ValueError, "链接|越界"):
                vault_delivery.install(project, publication, self.vault, f"{category.name}/{project.folder.name}")

        self.assertFalse((outside / project.folder.name).exists())
        self.assertIsNone(vault_delivery.delivery(project))
        self.assertEqual(self.catalog.read_bytes(), before)

    def test_changed_source_hash_does_not_publish_the_course(self):
        refresh_catalog(self.vault)
        before = self.catalog.read_bytes()
        project, publication = self.course("原件发生变化的项目")
        (project.folder / self.image).write_bytes(b"different from the approved edition")

        with self.assertRaisesRegex(ValueError, "复制期间原件发生变化"):
            vault_delivery.install(project, publication, self.vault)

        self.assertFalse((self.vault / project.folder.name).exists())
        self.assertIsNone(vault_delivery.delivery(project))
        self.assertEqual(self.catalog.read_bytes(), before)

    def test_catalog_updates_and_preserves_prose_outside_managed_section(self):
        first, publication = self.course("第2项 原件核验")
        vault_delivery.install(first, publication, self.vault)
        self.assert_present_in_catalog(first.folder.name)
        start, end = START.encode("utf-8"), END.encode("utf-8")
        original = self.catalog.read_bytes().replace(b"\n", b"\r\n")
        _, remainder = original.split(start, 1)
        managed, _ = remainder.split(end, 1)
        prefix = "\ufeff# 项目总览\r\n\r\n这份目录也用于我的学习记录。\r\n\r\n".encode("utf-8")
        suffix = "\r\n\r\n## 本地学习计划\r\n\r\n下周复查第 3 讲。".encode("utf-8")
        self.catalog.write_bytes(prefix + start + managed + end + suffix)

        second, other = self.course("第10项 纯文档项目")
        vault_delivery.install(second, other, self.vault)
        for project in (first, second):
            self.assert_present_in_catalog(project.folder.name)
        updated = self.catalog.read_bytes()
        self.assertEqual(updated.split(start, 1)[0], prefix)
        self.assertEqual(updated.split(end, 1)[1], suffix)

        revised = self.edition(first, "修订稿")
        self.assertEqual(vault_delivery.install(first, revised)["entry"], str(named_entry(self.vault / first.folder.name)))
        revised_catalog = self.catalog.read_bytes()
        self.assertEqual(revised_catalog.split(start, 1)[0], prefix)
        self.assertEqual(revised_catalog.split(end, 1)[1], suffix)
        for project in (first, second):
            self.assert_present_in_catalog(project.folder.name)
        self.assertEqual(refresh_catalog(self.vault), self.catalog)
        self.assertEqual(self.catalog.read_bytes(), revised_catalog)

    def test_user_owned_catalog_stays_untouched_when_a_course_is_installed(self):
        note = "# 我自己写的总览\r\n\r\n跟做计划与读书笔记。\r\n".encode("utf-8")
        legacy = self.write_legacy_catalog()
        self.catalog.parent.mkdir()
        self.catalog.write_bytes(note)
        project, publication = self.course("单独交付的项目")

        state = vault_delivery.install(project, publication, self.vault)

        self.assertEqual(vault_delivery.verify_installed(project, publication, state), named_entry(self.vault / project.folder.name))
        self.assertEqual(refresh_catalog(self.vault), self.catalog)
        self.assertEqual(self.catalog.read_bytes(), note)
        self.assertEqual(self.legacy_catalog.read_bytes(), legacy)

    def test_legacy_generated_catalog_moves_to_the_first_folder(self):
        legacy = self.write_legacy_catalog()
        project, publication = self.course("最新教材")

        state = vault_delivery.install(project, publication, self.vault)

        self.assertEqual(vault_delivery.verify_installed(project, publication, state), named_entry(self.vault / project.folder.name))
        self.assertFalse(self.legacy_catalog.exists())
        self.assert_present_in_catalog(project.folder.name)
        self.assertNotIn("旧测试", self.catalog.read_text(encoding="utf-8"))
        before = self.catalog.read_bytes()
        start, end = START.encode("utf-8"), END.encode("utf-8")
        self.assertEqual(before.split(start, 1)[0], legacy.split(start, 1)[0])
        self.assertEqual(before.split(end, 1)[1], legacy.split(end, 1)[1])
        self.assertNotIn(b"\n", before.replace(b"\r\n", b""))
        self.assertEqual(refresh_catalog(self.vault), self.catalog)
        self.assertEqual(self.catalog.read_bytes(), before)

    def test_legacy_private_root_note_is_preserved_when_generating_the_new_catalog(self):
        original = "\ufeff# 我在库根写的笔记\r\n\r\n[会议笔记](上周会议.md)\r\n".encode("utf-8")
        self.legacy_catalog.write_bytes(original)
        project, publication = self.course("新项目")

        vault_delivery.install(project, publication, self.vault)

        self.assertEqual(self.legacy_catalog.read_bytes(), original)
        self.assert_present_in_catalog(project.folder.name)

    def test_legacy_catalog_with_personal_links_remains_at_its_original_path(self):
        original = self.write_legacy_catalog("\r\n## 我的笔记\r\n[会议笔记](上周会议.md)\r\n")
        project, publication = self.course("已审阅的项目")

        vault_delivery.install(project, publication, self.vault)
        self.assertEqual(refresh_catalog(self.vault), self.catalog)

        self.assertEqual(self.legacy_catalog.read_bytes(), original)
        self.assert_present_in_catalog(project.folder.name)
        self.assertNotIn("会议笔记", self.catalog.read_text(encoding="utf-8"))

    def test_generated_catalog_at_new_path_allows_removing_redundant_generated_legacy_page(self):
        self.assertEqual(refresh_catalog(self.vault), self.catalog)
        before = self.catalog.read_bytes()
        self.write_legacy_catalog()

        self.assertEqual(refresh_catalog(self.vault), self.catalog)

        self.assertFalse(self.legacy_catalog.exists())
        self.assertEqual(self.catalog.read_bytes(), before)

    def test_catalog_requires_the_current_named_entry_and_preserves_old_delivery_path(self):
        deep = self.vault / "收纳" / "深层同名项目"
        write(named_entry(deep), "# 不是一级项目\n")
        write(self.vault / "草稿" / "课件/普通笔记.md", "# 未发布\n")
        name = "已使用的旧课程目录"
        target = self.vault / name
        old_entry = target / ENTRY
        write(old_entry, "# 已有旧教材\n")
        old_sha = sha(old_entry)
        project, publication = self.course("课程包名称和库目录不同")

        self.assertEqual(refresh_catalog(self.vault), self.catalog)
        before = unquote(self.catalog.read_text(encoding="utf-8"))
        for excluded in (deep.name, "草稿", name):
            self.assertNotIn(excluded, before)
        self.assertEqual(sha(old_entry), old_sha)

        state = vault_delivery.install(project, publication, self.vault, name, reviewed_previous=old_sha)

        self.assertEqual(Path(state["entry"]), named_entry(target))
        self.assertFalse(old_entry.exists())
        self.assertEqual(sha(project.ledger / "obsidian-previous" / old_sha / ENTRY.name), old_sha)
        self.assert_present_in_catalog(name)

    def test_catalog_accepts_only_the_exact_registered_historical_note_in_a_custom_folder(self):
        from vault_catalog import published_notes

        folder = "原历史分类/旧课程"
        entry = named_entry(self.vault / folder)
        other = named_entry(self.vault / "原历史分类/同结构但未登记")
        write(entry, "# 原已签历史课程\n")
        write(other, "# 同结构，未登记\n")
        manifest = self.root / "旧批次状态.json"
        put(manifest, {"vault": str(self.vault), "projects": [
            {"id": "historical-record", "status": "历史验收待复验", "name": "旧课程",
             "publication": {"entry": str(entry), "sha256": sha(entry)}}]})
        self.assertEqual(list(published_notes(self.vault)), [])
        refresh_catalog(self.vault, manifests=(manifest,))
        self.assertEqual(list(published_notes(self.vault)), [(entry, sha(entry))])
        self.assert_present_in_catalog(folder)
        self.assertNotIn(other.stem, unquote(self.catalog.read_text(encoding="utf-8")))

        write(entry, "# 当前正文已改变，旧回执不再绑定\n")
        refresh_catalog(self.vault)
        self.assertEqual(list(published_notes(self.vault)), [])

    def test_catalog_checks_a_custom_historical_registration_before_adding_it(self):
        from history_inventory import HISTORICAL_BINDINGS
        from vault_catalog import published_notes

        entry = named_entry(self.vault / "旧类名/原签教材")
        other = named_entry(self.vault / "旧类名/仅有条目")
        direct = named_entry(self.vault / "直属旧教材")
        for note in (entry, other, direct):
            write(note, f"# {note.stem}\n")
        relative = entry.relative_to(self.root).as_posix()
        put(self.root / HISTORICAL_BINDINGS, {"entries": [
            {"entry": relative}, {"entry": other.relative_to(self.root).as_posix()}]})

        with (patch("vault_catalog.WORKSPACE", self.root), patch("vault_relocation.business_categories", return_value={}),
              patch("history_inventory.read_historical_bindings", return_value={"entries": [
                  {"entry": relative, "edition_sha256": sha(entry)}]}) as verify):
            self.assertCountEqual(published_notes(self.vault), [(entry, sha(entry)), (direct, sha(direct))])
            verify.assert_called_once_with(self.root)
            verify.side_effect = PermissionError("历史索引暂不可读")
            self.assertEqual(list(published_notes(self.vault)), [(direct, sha(direct))])


if __name__ == "__main__":
    unittest.main()
