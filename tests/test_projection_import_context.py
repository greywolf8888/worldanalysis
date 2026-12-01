"""Exercise formal-reader lazy imports without loading a production worktree."""
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch


PROJECTOR = Path(__file__).resolve().parents[1] / "_tools/v4-local-status-preservation.py"
MODULES = ("preservation_delivery", "vault_dates", "reader_revision")


class ProjectionImportContextTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.formal = self.root / ".runtime/course-production-worktree/_tools/course_production"
        self.formal.mkdir(parents=True)
        for name in ("project.py", "preservation.py", "preservation_delivery.py"):
            (self.formal / name).write_text("# Isolated formal-reader fixture.\n", encoding="utf-8")
        (self.formal / "reader_revision.py").write_text("MARKER = 'formal lazy dependency'\n", encoding="utf-8")
        (self.formal / "vault_dates.py").write_text(
            "import sys\n"
            "def same_edition(*args, **kwargs):\n"
            "    import reader_revision\n"
            "    if kwargs.get('fail'):\n"
            "        raise ValueError('fixture reader rejected edition')\n"
            "    return {'marker': reader_revision.MARKER, 'args': args,\n"
            "            'path': list(sys.path), 'no_bytecode': sys.dont_write_bytecode}\n",
            encoding="utf-8",
        )
        self.reader = run_path(str(PROJECTOR))["formal_edition_reader"]
        settings = patch.dict(self.reader.__wrapped__.__globals__, ROOT=self.root, FORMAL_CODE=self.formal)
        settings.start()
        self.addCleanup(settings.stop)
        modules = patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        for name in MODULES:
            sys.modules.pop(name, None)
        self.addCleanup(self.reader.cache_clear)

    def test_delayed_dependency_uses_formal_path_and_restores_import_environment(self):
        before_path = list(sys.path)
        with patch.object(sys, "dont_write_bytecode", False):
            same_edition = self.reader()
            self.assertTrue(callable(same_edition))
            self.assertNotIn("reader_revision", sys.modules)
            self.assertEqual(sys.path, before_path)
            self.assertFalse(sys.dont_write_bytecode)

            arguments = (self.root / "package", self.root / "vault", {"course.md": "a" * 64})
            edition = same_edition(*arguments)

            self.assertEqual(edition["marker"], "formal lazy dependency")
            self.assertEqual(edition["args"], arguments)
            self.assertEqual(edition["path"][0], str(self.formal))
            self.assertTrue(edition["no_bytecode"])
            self.assertEqual(sys.path, before_path)
            self.assertFalse(sys.dont_write_bytecode)
        self.assertFalse((self.formal / "__pycache__").exists())

    def test_reader_rejection_restores_environment_and_does_not_become_success(self):
        before_path = list(sys.path)
        before_bytecode = sys.dont_write_bytecode
        same_edition = self.reader()

        with self.assertRaisesRegex(ValueError, "fixture reader rejected edition"):
            same_edition(fail=True)

        self.assertEqual(sys.path, before_path)
        self.assertEqual(sys.dont_write_bytecode, before_bytecode)
        self.assertFalse((self.formal / "__pycache__").exists())

    def test_cached_module_from_a_different_worktree_is_rejected(self):
        before_path = list(sys.path)
        before_bytecode = sys.dont_write_bytecode
        for name in ("preservation_delivery", "vault_dates"):
            with self.subTest(module=name):
                foreign = ModuleType(name)
                foreign.__file__ = str(self.root / "other-worktree" / f"{name}.py")
                self.reader.cache_clear()
                with patch.dict(sys.modules, {name: foreign}):
                    self.assertIsNone(self.reader())
                self.assertEqual(sys.path, before_path)
                self.assertEqual(sys.dont_write_bytecode, before_bytecode)

    def test_incomplete_formal_worktree_is_rejected(self):
        (self.formal / "preservation.py").unlink()

        self.assertIsNone(self.reader())
        self.assertNotIn("vault_dates", sys.modules)


if __name__ == "__main__":
    unittest.main()
