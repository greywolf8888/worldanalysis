"""OFFLINE SYNTHETIC ONLY: execute a COPY below this branch/tests/tmp.

Never run the production helper in claim mode. The copied helper derives ROOT
from its own temporary filename, STATE is below that ROOT, and PYTHONPATH only
imports this branch's read-only libraries. Cloud-looking paths are local JSON
fixtures, not permissions; no browser, network, SQL or scheduling is used.
"""
from __future__ import annotations

import ast
import base64
import hashlib
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid

sys.dont_write_bytecode = True
BRANCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRANCH))
from lib.crawl import CrawlQueue, HOME
from lib.journal import Journal

TARGET = "/apps/教育分析学习/wangzjk.com"
CATEGORY = "01_SYNTHETIC_ONLY"
DESTINATION = TARGET + "/" + CATEGORY
SHARE_A = "https://pan.baidu.com/s/1SYNTHETIC_QUICK_A"
SHARE_B = "https://pan.baidu.com/s/1SYNTHETIC_QUICK_B"
STAMP = "2020-01-01T00:00:00Z"


def article(aid="900001", share=SHARE_A, **extra):
    return {"article_id": aid, "url": HOME + aid + ".html", "title": "SYNTHETIC ONLY " + aid,
        "categories": ["SYNTHETIC ONLY"], "classification": {"folder": CATEGORY, "reason": "synthetic fixture"},
        "access_state": "public", "shares": [{"url": share}], "published_at": "2026-11-15", **extra}


class QuickCheckpointSyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_root = BRANCH / "tests" / "tmp"
        cls.tmp_root.mkdir(exist_ok=True)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="quick-checkpoint-synthetic-", dir=self.tmp_root)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.script = self.root / "quick-checkpoint.py"
        shutil.copyfile(BRANCH / "quick-checkpoint.py", self.script)
        self.state = self.root / "state"
        self.journal = Journal(self.state)
        self.q = CrawlQueue(self.state)
        self.state.mkdir()
        target = self.root / "synthetic-target-confirmation.json"
        target.write_text(json.dumps({"kind": "target_confirmation", "path": TARGET,
            "confirmed": True, "synthetic": True}), encoding="utf-8")
        self.journal.set_target(TARGET, target)
        self.primary = article()
        self.other = article("900002", SHARE_B, published_at="2026-11-14")
        self.write_catalog([self.primary, self.other])

    def write_catalog(self, articles):
        value = {"schema": "wangzjk-intake-catalog.v1", "articles": {x["article_id"]: x for x in articles},
            "listings": {HOME: {"articles": articles, "next_pages": []}}, "coverage": {"whole_site_complete": False}}
        (self.state / "catalog.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def claim_data(self, name="SYNTHETIC raw root", **changes):
        roots = [{"source_id": "SYNTH-SOURCE-900001", "name": name, "is_dir": True, "size": 0, "checked": True}]
        value = {"article_id": "900001", "account_matches": True, "declared_count": 1,
            "selected_destination": DESTINATION, "child_paths": [],
            "target_inventory": {"schema":"wangzjk-target-occupancy.v1","complete":True,"includes_files":True,
                "evidence_class":"normal_ui_dom","page_url":"https://pan.baidu.com/disk/main",
                "account_ref":"pan-current-authorized-account","destination":DESTINATION,
                "observed_at":datetime.now(timezone.utc).isoformat(),"total_children":0,"children":[]},
            "source": {"share_url": SHARE_A, "roots": roots, "observed_at": STAMP, "share_root_path": "/"}}
        value.update(changes)
        return value

    def referenced(self, value=None, raw=None):
        value = deepcopy(self.claim_data() if value is None else value)
        inventory = value.pop("target_inventory")
        payload = json.dumps(inventory, ensure_ascii=False, indent=2).encode("utf-8") + b"\n" if raw is None else raw
        relative = "state/evidence/target-occupancy-" + str(uuid.uuid4()) + ".json"
        path = self.root / relative
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(payload)
        value["target_inventory_ref"] = {"path": relative, "sha256": hashlib.sha256(payload).hexdigest()}
        return value, path

    def response_data(self, count=5, page_size=2, terminal="short_page"):
        value = self.claim_data()
        counts = [page_size] * (count // page_size)
        if count % page_size or terminal == "short_page" or not counts:
            counts.append(count % page_size)
        now = datetime.now(timezone.utc)
        pages = []
        for index, size in enumerate(counts):
            started = now - timedelta(milliseconds=(len(counts) - index) * 100)
            pages.append({"page": index + 1, "count": size, "http_status": 200, "errno": 0,
                "has_more": False if terminal == "explicit_no_more" and index == len(counts) - 1 else None,
                "request_started_at": started.isoformat(),
                "response_observed_at": (started + timedelta(milliseconds=10)).isoformat()})
        value["target_inventory"].update(evidence_class="normal_ui_read_response", total_children=count,
            observed_at=pages[0]["request_started_at"], children=[
                {"target_id": "SYNTHETIC-READ-" + str(i), "name": "other child " + str(i), "is_dir": bool(i % 2), "size": 0}
                for i in range(count)], coverage={"kind": "normal_ui_list_pagination", "page_size": page_size,
                "page_count": len(pages), "returned_count": count, "terminal": terminal, "all_types": True,
                "directory": DESTINATION, "document_id": "SYNTHETIC-DOCUMENT-ONLY", "pages": pages})
        return value

    def reference_loader(self):
        # Execute only the definition prefix of the COPY, never the CLI or the
        # production helper. This permits read-count/reparse fault injection.
        tree = ast.parse(self.script.read_text(encoding="utf-8"))
        definitions = []
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "p" for t in node.targets):
                break
            definitions.append(node)
        else:
            self.fail("Expected the copied helper's CLI boundary")
        namespace = {"__file__": str(self.script), "__name__": "synthetic_checkpoint_definitions"}
        exec(compile(ast.Module(body=definitions, type_ignores=[]), str(self.script), "exec"), namespace)
        self.assertEqual(namespace["STATE"], self.state)
        return namespace

    def run_helper(self, mode, value):
        # Fail closed if a future refactor accidentally points at production.
        self.assertTrue(self.script.is_relative_to(self.tmp_root.resolve()))
        self.assertEqual(self.script.parent, self.root)
        self.assertEqual(self.state, self.script.parent / "state")
        self.assertNotEqual(self.script.resolve(), (BRANCH / "quick-checkpoint.py").resolve())
        payload = base64.b64encode(json.dumps(value, ensure_ascii=False).encode("utf-8")).decode("ascii")
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
        env.update(PYTHONPATH=str(BRANCH), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
            TMP=str(self.root), TEMP=str(self.root), TMPDIR=str(self.root))
        result = subprocess.run([sys.executable, "-B", str(self.script), mode, "--data", payload],
            cwd=self.root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20)
        parsed = json.loads(result.stdout) if result.returncode == 0 else None
        return result, parsed

    def successful(self, mode, value):
        result, parsed = self.run_helper(mode, value)
        self.assertEqual(result.returncode, 0, result.stderr)
        return parsed

    def journal_bytes(self):
        return self.journal.path.read_bytes()

    def evidence_files(self):
        return sorted((self.state / "evidence").glob("quick-*.json"))

    def assert_claim_rejected_without_mutation(self, value):
        before = self.journal_bytes()
        files = self.evidence_files()
        result, _ = self.run_helper("claim", value)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.journal_bytes(), before)
        self.assertEqual(self.evidence_files(), files)
        return result

    def submitted(self, name="SYNTHETIC raw root"):
        claimed = self.successful("claim", self.claim_data(name))
        submitted = self.successful("receipt", {"operation_id": claimed["operation_id"], "actual_ui_success": True})
        self.assertEqual(submitted["state"], "submitted")
        return claimed

    def readback(self, operation, name=None, **changes):
        row = {"target_id": "SYNTH-TARGET-900001", "name": name or operation["roots"][0]["name"],
            "is_dir": True, "size": 0, "source_id": "SYNTH-SOURCE-900001"}
        value = {"account_matches": True, "destination": DESTINATION, "rows": [row], "observed_at": STAMP}
        value.update(changes)
        return value

    def test_full_claim_receipt_verify_lifecycle_is_local_and_preserves_target(self):
        catalog = (self.state / "catalog.json").read_bytes()
        target = deepcopy(self.journal.status()["target"])
        claimed = self.successful("claim", self.claim_data())
        self.assertEqual(claimed["state"], "submission_unknown")
        self.assertTrue(claimed["ever_claimed"])
        self.assertEqual(claimed["destination"], DESTINATION)
        self.assertEqual(claimed["account_ref"], "pan-current-authorized-account")
        receipt = self.successful("receipt", {"operation_id": claimed["operation_id"], "actual_ui_success": True})
        self.assertEqual(receipt["state"], "submitted")
        verified = self.successful("verify", self.readback(claimed))
        self.assertEqual(len(verified["verified"]), 1)
        self.assertFalse(verified["recursive_verified"])
        saved = self.journal.get(claimed["operation_id"])
        self.assertEqual(saved["state"], "saved_root_verified")
        self.assertEqual(saved["verified_rows"][0]["target_id"], "SYNTH-TARGET-900001")
        self.assertFalse(saved["recursive_verified"])
        self.assertEqual(self.journal.status()["target"], target)
        self.assertEqual((self.state / "catalog.json").read_bytes(), catalog)
        self.assertEqual(len(self.evidence_files()), 4)
        self.assertTrue(all(p.resolve().is_relative_to(self.root) for p in self.evidence_files()))

    def test_scoped_destination_requires_v4_guard_and_keeps_old_journal_root(self):
        destination = "/Worldanalysis"
        old_roots = [{"source_id": "SYNTH-OLD", "name": "synthetic previous", "is_dir": True, "size": 0}]
        old = self.journal.prepare("900002", SHARE_B, DESTINATION, old_roots, CATEGORY,
                                   "pan-current-authorized-account")
        old_target = deepcopy(self.journal.status()["target"])
        fixture_v4 = self.root / "v4-confirmed.py"
        fixture_v4.write_text('''
TASKS="_exchange/control/tasks/"
PLANS="_exchange/dsh/plans/"
DECISIONS="_exchange/control/decisions/"
TASK_ID="transfer-" + "a" * 40
REQUEST_ID="transfer-" + "b" * 40
TASK={"path": TASKS + TASK_ID + ".json", "sha256": "a" * 64}
PLAN={"path": PLANS + TASK_ID + ".json", "sha256": "b" * 64}
REQUEST={"path": "_exchange/control/transfer-requests/" + REQUEST_ID + ".json", "sha256": "c" * 64}
ACCOUNT={"path": DECISIONS + REQUEST_ID + "-current-account.json", "sha256": "d" * 64}
TARGET="/Worldanalysis"
def claim_guard(data, queue, journal):
    if data["v4"].get("accept_fixture_guard") is not True:
        raise ValueError("FIXTURE_GUARD_REJECTED")
    return {"task_ref": TASK, "plan_ref": PLAN, "item_rank": 1, "acquisition_scope": "project_folder"}, {
        "classification": {"folder": "synthetic"}, "url": "https://www.wangzjk.com/900001.html", "title": "synthetic",
        "shares": [{"url": "https://pan.baidu.com/s/1SYNTHETIC_QUICK_A"}]}, TARGET
def pin(ref, prefix, limit):
    if (ref, prefix)==(TASK,TASKS):
        return {"execution_allowed":True,"target_session_id":"fixture","inputs":{"acquisition_scope":"project_folder",
                 "receive_target":TARGET,"transfer_request_ref":REQUEST,"current_account_ref":ACCOUNT}}, b""
    if (ref, prefix)==(PLAN,PLANS):
        return {"confirmation_task_ref": TASK, "items": [{"article_id":"900001", "receive_target":TARGET}]}, b""
    if (ref, prefix)==(ACCOUNT,DECISIONS):
        return {"record_type":"user_current_dsh_account", "request_ref": REQUEST,
                    "target":TARGET, "desktop_session_id":"fixture"}, b""
    raise AssertionError("unexpected fixture reference")
''', encoding="utf-8")
        args = self.claim_data(selected_destination=destination, v4={"accept_fixture_guard": False})
        args["target_inventory"]["destination"] = destination
        denied = self.assert_claim_rejected_without_mutation(args)
        self.assertIn("FIXTURE_GUARD_REJECTED", denied.stderr)
        args["v4"]["accept_fixture_guard"] = True
        claimed = self.successful("claim", args)
        self.assertEqual(claimed["state"], "submission_unknown")
        self.assertEqual(claimed["destination"], destination)
        self.assertEqual(self.journal.status()["target"], old_target)
        self.assertEqual(self.journal.get(old["operation_id"]), old)
        proof = claimed["v4_destination_evidence"]
        proof_path = BRANCH / proof["path"]
        body = json.loads(proof_path.read_bytes())
        self.assertEqual(body["operation_id"], claimed["operation_id"])
        self.assertEqual(body["current_account_ref"]["sha256"], "d" * 64)
        self.assertEqual(self.successful("claim", args)["existing_operation"], claimed)
        self.successful("receipt", {"operation_id": claimed["operation_id"], "actual_ui_success": True})
        self.successful("verify", self.readback(claimed, destination=destination))
        self.assertEqual(self.journal.get(claimed["operation_id"])["state"], "saved_root_verified")
        proof_path.write_text(json.dumps({**body, "destination": "/another"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Checkpoint evidence changed"):
            self.journal.get(claimed["operation_id"])

    def test_duplicate_claim_never_reclaims_in_flight_submitted_or_saved(self):
        claimed = self.successful("claim", self.claim_data())
        for expected in ["submission_unknown", "submitted", "saved_root_verified"]:
            with self.subTest(state=expected):
                before = self.journal_bytes(); files = self.evidence_files()
                result, reply = self.run_helper("claim", self.claim_data())
                # A read-only existing_operation response OR safe queue rejection
                # is acceptable. Neither may create/claim a second operation.
                if result.returncode == 0:
                    self.assertEqual(reply["existing_operation"]["operation_id"], claimed["operation_id"])
                self.assertEqual(self.journal_bytes(), before)
                self.assertEqual(self.evidence_files(), files)
                self.assertEqual(self.journal.get(claimed["operation_id"])["state"], expected)
                self.assertEqual(len(self.journal.operations()), 1)
            if expected == "submission_unknown":
                self.successful("receipt", {"operation_id": claimed["operation_id"], "actual_ui_success": True})
            elif expected == "submitted":
                self.successful("verify", self.readback(claimed))

    def test_account_must_be_exact_true(self):
        for matches in [False, None, 1, "true"]:
            with self.subTest(account_matches=matches):
                self.assert_claim_rejected_without_mutation(self.claim_data(account_matches=matches))

    def test_declared_count_requires_exact_integer_and_complete_roots(self):
        for count in [0, 2, True, False, 1.0, "1", None]:
            with self.subTest(count=count):
                self.assert_claim_rejected_without_mutation(self.claim_data(declared_count=count))

    def test_unchecked_file_or_nonzero_root_is_not_whole_complete_selection(self):
        for change in [{"checked": False}, {"checked": 1}, {"is_dir": False}, {"size": 1}]:
            value = self.claim_data(); value["source"]["roots"][0].update(change)
            with self.subTest(change=change):
                self.assert_claim_rejected_without_mutation(value)
        value = self.claim_data(); value["source"]["roots"] = []
        self.assert_claim_rejected_without_mutation(value)

    def test_wrong_or_sibling_destination_cannot_claim(self):
        for destination in [TARGET, DESTINATION + "-sibling", "/SYNTHETIC_OTHER", DESTINATION + "/child"]:
            with self.subTest(destination=destination):
                self.assert_claim_rejected_without_mutation(self.claim_data(selected_destination=destination))

    def test_source_share_must_be_bound_to_exact_catalog_article(self):
        value = self.claim_data(); value["source"]["share_url"] = SHARE_B
        self.assert_claim_rejected_without_mutation(value)

    def test_target_occupancy_missing_partial_or_folders_only_refuses_without_mutation(self):
        for change in [None, {'complete': False}, {'includes_files': False}, {'total_children': 1}, {'destination': DESTINATION+'-other'}, {'observed_at': STAMP}]:
            value=self.claim_data()
            if change is None: value.pop('target_inventory')
            else: value['target_inventory'].update(change)
            self.assert_claim_rejected_without_mutation(value)

    def test_inventory_ref_loads_full_utf8_object_and_keeps_lifecycle_exact(self):
        value = self.claim_data(name="SYNTHETIC 原名")
        inventory = value["target_inventory"]
        inventory.update(total_children=2, children=[
            {"target_id": "SYNTHETIC-FILE", "name": "其它普通文件", "is_dir": False, "size": 123},
            {"target_id": "SYNTHETIC-FOLDER", "name": "其它目录", "is_dir": True, "size": 0}])
        inventory["synthetic_extra_metadata"] = {"raw": "原始占位", "padding": "x" * 20000}
        value, path = self.referenced(value)
        original = path.read_bytes()
        self.assertGreater(len(original), 16000)  # No large inventory in argv.
        self.assertLess(len(json.dumps(value)), 2000)
        claimed = self.successful("claim", value)
        self.assertTrue(claimed["ever_claimed"])
        self.assertEqual(claimed["roots"][0]["name"], "SYNTHETIC 原名")
        saved_inventory = next((self.state / "evidence").glob("quick-target-occupancy-*.json"))
        self.assertEqual(json.loads(saved_inventory.read_text(encoding="utf-8"))["inventory"], inventory)
        self.assertEqual(path.read_bytes(), original)
        self.successful("receipt", {"operation_id": claimed["operation_id"], "actual_ui_success": True})
        verified = self.successful("verify", self.readback(claimed))
        self.assertEqual(verified["verified"][0]["target_ids"], ["SYNTH-TARGET-900001"])
        self.assertEqual(self.journal.get(claimed["operation_id"])["state"], "saved_root_verified")

    def test_inventory_ref_exact_four_mib_boundary_is_accepted(self):
        value = self.claim_data()
        raw = json.dumps(value["target_inventory"], ensure_ascii=False).encode("utf-8")
        raw += b" " * (4 * 1024 * 1024 - len(raw))
        value, path = self.referenced(value, raw=raw)
        self.assertEqual(path.stat().st_size, 4 * 1024 * 1024)
        self.assertTrue(self.successful("claim", value)["ever_claimed"])
        self.assertEqual(path.read_bytes(), raw)

    def test_inventory_ref_over_four_mib_refuses_before_claim(self):
        value, _ = self.referenced(raw=b" " * (4 * 1024 * 1024 + 1))
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("TARGET_OCCUPANCY_REF_TOO_LARGE", result.stderr)

    def test_inventory_ref_wrong_digest_refuses_before_claim(self):
        value, _ = self.referenced()
        value["target_inventory_ref"]["sha256"] = "0" * 64
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("TARGET_OCCUPANCY_REF_HASH_MISMATCH", result.stderr)

    def test_inventory_ref_schema_and_lowercase_digest_are_strict(self):
        value, _ = self.referenced()
        ref = value["target_inventory_ref"]
        bad_refs = [None, False, [], {}, {"path": ref["path"]}, {"sha256": ref["sha256"]},
            {**ref, "inline": {}}, {**ref, "path": None}]
        bad_refs.extend({**ref, "sha256": digest} for digest in
            [None, False, 12, "a" * 63, "a" * 65, "g" * 64, "AB" * 32])
        for reference in bad_refs:
            with self.subTest(reference=reference):
                result = self.assert_claim_rejected_without_mutation({**value, "target_inventory_ref": reference})
                self.assertIn("TARGET_OCCUPANCY_REF_INVALID", result.stderr)

    def test_inventory_ref_and_inline_are_mutually_exclusive_by_key_presence(self):
        value, _ = self.referenced()
        for inline in [None, {}, self.claim_data()["target_inventory"]]:
            with self.subTest(inline=inline):
                result = self.assert_claim_rejected_without_mutation({**value, "target_inventory": inline})
                self.assertIn("TARGET_OCCUPANCY_INPUTS_MUTUALLY_EXCLUSIVE", result.stderr)
        value = self.claim_data(target_inventory_ref=None)
        self.assert_claim_rejected_without_mutation(value)

    def test_inventory_ref_path_is_fixed_relative_canonical_uuid_only(self):
        value, path = self.referenced()
        ref = value["target_inventory_ref"]
        relative = ref["path"]
        unsafe_paths = [str(path), path.as_posix(), path.as_uri(), "/" + relative, "./" + relative,
            "../" + relative, relative.replace("evidence/", "evidence/../evidence/"),
            relative.replace("/", "\\"), "C:/" + relative, "C:" + relative,
            "\\\\SYNTHETIC.invalid\\share\\" + path.name,
            relative + ":alternate", relative + "\n", relative.upper(),
            "state/evidence/subdir/" + path.name, "state/evidence/target-occupancy-not-a-uuid.json",
            "state/evidence/target-occupancy-" + uuid.uuid4().hex + ".json"]
        for unsafe in unsafe_paths:
            with self.subTest(path=unsafe):
                result = self.assert_claim_rejected_without_mutation({**value,
                    "target_inventory_ref": {**ref, "path": unsafe}})
                self.assertIn("TARGET_OCCUPANCY_REF_INVALID", result.stderr)

    def test_inventory_ref_missing_file_and_directory_refuse_before_claim(self):
        value, path = self.referenced()
        path.unlink()
        self.assert_claim_rejected_without_mutation(value)
        path.mkdir()
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("TARGET_OCCUPANCY_REF_REGULAR_UNLINKED_FILE_REQUIRED", result.stderr)

    def test_inventory_ref_hardlink_is_not_local_evidence_authorization(self):
        value, path = self.referenced()
        origin = self.root / "SYNTHETIC-original-inventory.json"
        path.rename(origin)
        try:
            os.link(origin, path)
        except OSError as error:
            self.skipTest("Synthetic hardlinks unavailable: " + str(error))
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("TARGET_OCCUPANCY_REF_REGULAR_UNLINKED_FILE_REQUIRED", result.stderr)

    def test_inventory_ref_symlink_file_refuses_even_with_matching_digest(self):
        value, path = self.referenced()
        origin = self.root / "SYNTHETIC-original-inventory.json"
        path.rename(origin)
        try:
            path.symlink_to(origin)
        except OSError as error:
            self.skipTest("Synthetic file symlinks unavailable: " + str(error))
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("TARGET_OCCUPANCY_REF_LINK_FORBIDDEN", result.stderr)

    def test_inventory_ref_symlink_parent_refuses_even_inside_synthetic_root(self):
        value, path = self.referenced()
        directory = path.parent
        original = self.root / "SYNTHETIC-original-evidence"
        directory.rename(original)
        try:
            directory.symlink_to(original, target_is_directory=True)
        except OSError as error:
            self.skipTest("Synthetic directory symlinks unavailable: " + str(error))
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("TARGET_OCCUPANCY_REF_LINK_FORBIDDEN", result.stderr)

    @unittest.skipUnless(os.name == "nt", "Windows junction/reparse fixture")
    def test_inventory_ref_windows_junction_parent_refuses_before_claim(self):
        value, path = self.referenced()
        directory = path.parent
        original = self.root / "SYNTHETIC-original-evidence"
        directory.rename(original)
        system = os.environ.get("SystemRoot", "C:/Windows")
        result = subprocess.run([str(Path(system) / "System32/cmd.exe"), "/d", "/c", "mklink", "/J",
            str(directory), str(original)], cwd=self.root, capture_output=True, timeout=10)
        if result.returncode != 0:
            self.skipTest("Synthetic Windows junction unavailable (exit " + str(result.returncode) + ")")
        self.assertTrue(directory.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("TARGET_OCCUPANCY_REF_LINK_FORBIDDEN", result.stderr)

    def test_inventory_ref_requires_strict_utf8_json_and_original_inventory_object(self):
        raws = [b'{"invalid":"\xff"}', b'{"invalid":"\xc0\xaf"}', b"not-json",
            b"\xef\xbb\xbf{}", b"[]", b"null", b"true", b"1", b'"text"', b"{}",
            b'{"inventory":{"complete":true}}']
        for raw in raws:
            with self.subTest(raw=raw):
                value, _ = self.referenced(raw=raw)
                self.assert_claim_rejected_without_mutation(value)

    def test_inventory_ref_keeps_every_original_proof_and_freshness_check(self):
        future = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
        changes = [{"schema": "wrong"}, {"complete": False}, {"complete": 1},
            {"includes_files": False}, {"includes_files": 1}, {"evidence_class": "synthetic_claim"},
            {"page_url": "https://pan.baidu.com/s/SYNTHETIC"}, {"account_ref": "other-account"},
            {"destination": DESTINATION + "-sibling"}, {"total_children": 1},
            {"total_children": True}, {"total_children": -1}, {"total_children": 100001},
            {"total_children": "0"}, {"children": {}}, {"observed_at": STAMP},
            {"observed_at": future}, {"observed_at": "not-a-time"}]
        for change in changes:
            with self.subTest(change=change):
                value = self.claim_data()
                value["target_inventory"].update(change)
                value, _ = self.referenced(value)
                self.assert_claim_rejected_without_mutation(value)

    def test_inventory_ref_keeps_exact_metadata_and_unique_target_id_checks(self):
        row = {"target_id": "SYNTHETIC-FILE", "name": "different file", "is_dir": False, "size": 8}
        changes = [{"target_id": ""}, {"target_id": 1}, {"name": ""}, {"name": "x/y"},
            {"name": "x\\y"}, {"is_dir": 1}, {"size": True}, {"size": 1.5}, {"size": -1}]
        children = [[{**row, **change}] for change in changes] + [[row, {**row, "name": "another"}], [None]]
        for rows in children:
            with self.subTest(rows=rows):
                value = self.claim_data()
                value["target_inventory"].update(total_children=len(rows), children=rows)
                value, _ = self.referenced(value)
                self.assert_claim_rejected_without_mutation(value)

    def test_inventory_ref_files_and_directories_keep_nfkc_casefold_collision_guard(self):
        for is_dir in [False, True]:
            with self.subTest(is_dir=is_dir):
                value = self.claim_data(name="ai广告挂机")
                value["target_inventory"].update(total_children=1, children=[
                    {"target_id": "SYNTHETIC-COLLISION", "name": "ＡＩ广告挂机", "is_dir": is_dir, "size": 0}])
                value, _ = self.referenced(value)
                result = self.assert_claim_rejected_without_mutation(value)
                self.assertIn("SAME_NAME_TARGET_ALREADY_VISIBLE", result.stderr)

    def test_inventory_ref_is_not_authorization_and_cannot_bypass_claim_guards(self):
        for change in [{"account_matches": False}, {"selected_destination": DESTINATION + "-other"},
                {"declared_count": 0}]:
            with self.subTest(change=change):
                value, _ = self.referenced(self.claim_data(**change))
                self.assert_claim_rejected_without_mutation(value)
        self.q.block_scope("share:" + SHARE_A, "SYNTHETIC share gate")
        value, _ = self.referenced()
        self.assert_claim_rejected_without_mutation(value)
        self.q.set_phase("paused", "SYNTHETIC paused")
        value, _ = self.referenced()
        self.assert_claim_rejected_without_mutation(value)

    def test_inventory_ref_uses_one_bounded_binary_content_read(self):
        value, _ = self.referenced()
        namespace = self.reference_loader()
        original = namespace["os"].fdopen
        reads = []

        def open_spy(*args, **kwargs):
            stream = original(*args, **kwargs)
            read = stream.read
            def read_spy(size=-1):
                reads.append(size)
                return read(size)
            stream.read = read_spy
            return stream

        with mock.patch.object(namespace["os"], "fdopen", side_effect=open_spy):
            inventory = namespace["load_target_inventory_ref"](value["target_inventory_ref"])
        self.assertEqual(inventory["schema"], "wangzjk-target-occupancy.v1")
        self.assertEqual(reads, [4 * 1024 * 1024 + 1])

    def test_inventory_ref_post_read_change_is_rejected_without_second_read(self):
        value, path = self.referenced()
        namespace = self.reference_loader()
        original = namespace["os"].fdopen
        reads = []

        def open_spy(*args, **kwargs):
            stream = original(*args, **kwargs)
            read = stream.read
            def read_spy(size=-1):
                reads.append(size)
                content = read(size)
                with path.open("ab") as changed:
                    changed.write(b" ")
                return content
            stream.read = read_spy
            return stream

        with mock.patch.object(namespace["os"], "fdopen", side_effect=open_spy):
            with self.assertRaisesRegex(ValueError, "TARGET_OCCUPANCY_REF_CHANGED"):
                namespace["load_target_inventory_ref"](value["target_inventory_ref"])
        self.assertEqual(reads, [4 * 1024 * 1024 + 1])
        self.assertEqual(self.journal.operations(), [])

    def test_inventory_ref_reparse_on_any_ancestor_refuses_before_content_open(self):
        value, path = self.referenced()
        namespace = self.reference_loader()
        original = Path.lstat
        for blocked in [path, path.parent, self.state, self.root, self.root.parent]:
            with self.subTest(ancestor=blocked.name):
                def lstat_spy(part):
                    info = original(part)
                    if part == blocked:
                        return mock.Mock(st_mode=info.st_mode, st_file_attributes=0x400)
                    return info
                with mock.patch.object(Path, "lstat", autospec=True, side_effect=lstat_spy), \
                        mock.patch.object(namespace["os"], "open") as opened:
                    with self.assertRaisesRegex(ValueError, "TARGET_OCCUPANCY_REF_LINK_FORBIDDEN"):
                        namespace["load_target_inventory_ref"](value["target_inventory_ref"])
                    opened.assert_not_called()
        self.assertEqual(self.journal.operations(), [])

    def test_normal_read_response_inline_is_compatible_with_strict_short_page_coverage(self):
        self.assertTrue(self.successful("claim", self.response_data())["ever_claimed"])

    def test_normal_read_response_ref_retains_full_pagination_coverage(self):
        value = self.response_data()
        inventory = deepcopy(value["target_inventory"])
        value, _ = self.referenced(value)
        self.assertTrue(self.successful("claim", value)["ever_claimed"])
        saved = next((self.state / "evidence").glob("quick-target-occupancy-*.json"))
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8"))["inventory"], inventory)

    def test_normal_read_response_ref_explicit_no_more_accepts_full_last_page(self):
        value, _ = self.referenced(self.response_data(count=4, terminal="explicit_no_more"))
        self.assertTrue(self.successful("claim", value)["ever_claimed"])

    def test_normal_read_response_ref_full_pages_require_final_empty_short_page(self):
        value = self.response_data(count=4)
        self.assertEqual([page["count"] for page in value["target_inventory"]["coverage"]["pages"]], [2, 2, 0])
        value, _ = self.referenced(value)
        self.assertTrue(self.successful("claim", value)["ever_claimed"])

    def test_normal_read_response_ref_real_empty_listing_requires_coverage(self):
        value, _ = self.referenced(self.response_data(count=0))
        self.assertTrue(self.successful("claim", value)["ever_claimed"])

    def test_normal_read_response_ref_coverage_structure_is_strict(self):
        changes = [{"kind": "dom_scroll_end"}, {"page_size": 0}, {"page_size": True}, {"page_size": 2.0},
            {"page_count": 0}, {"page_count": True}, {"page_count": 2}, {"returned_count": True},
            {"returned_count": 4}, {"terminal": "dom_empty"}, {"all_types": False}, {"all_types": 1},
            {"directory": DESTINATION + "/child"}, {"document_id": ""}, {"document_id": "  "},
            {"document_id": 1}, {"pages": []}, {"pages": None}]
        for change in [None, *changes]:
            with self.subTest(change=change):
                value = self.response_data()
                if change is None:
                    value["target_inventory"].pop("coverage")
                else:
                    value["target_inventory"]["coverage"].update(change)
                value, _ = self.referenced(value)
                self.assert_claim_rejected_without_mutation(value)

    def test_normal_read_response_ref_page_sequence_network_and_counts_are_strict(self):
        changes = [(0, {"page": 0}), (0, {"page": True}), (0, {"page": 2}),
            (1, {"page": 1}), (0, {"count": 1}), (0, {"count": True}), (0, {"count": -1}),
            (0, {"count": 3}), (0, {"count": 2.0}), (0, {"http_status": 201}),
            (0, {"http_status": 200.0}), (0, {"errno": 1}), (0, {"errno": False}),
            (0, {"errno": "0"}), (0, {"has_more": 0}), (0, {"has_more": "false"}),
            (0, {"has_more": False}), (2, {"has_more": True}), (2, {"count": 2}), (2, {"count": 0})]
        for index, change in changes:
            with self.subTest(page=index + 1, change=change):
                value = self.response_data()
                value["target_inventory"]["coverage"]["pages"][index].update(change)
                value, _ = self.referenced(value)
                self.assert_claim_rejected_without_mutation(value)
        value = self.response_data()
        value["target_inventory"]["coverage"]["pages"][0].pop("has_more")
        value, _ = self.referenced(value)
        self.assert_claim_rejected_without_mutation(value)

    def test_normal_read_response_ref_explicit_termination_requires_false_has_more(self):
        for more in [None, True, 0]:
            with self.subTest(has_more=more):
                value = self.response_data(count=4, terminal="explicit_no_more")
                value["target_inventory"]["coverage"]["pages"][-1]["has_more"] = more
                value, _ = self.referenced(value)
                self.assert_claim_rejected_without_mutation(value)

    def test_normal_read_response_ref_all_timestamps_are_ordered_fresh_and_bound(self):
        future = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
        changes = [(0, {"request_started_at": STAMP}), (0, {"response_observed_at": STAMP}),
            (0, {"request_started_at": future}), (0, {"response_observed_at": future}),
            (0, {"request_started_at": None}), (0, {"request_started_at": "invalid"}),
            (0, {"response_observed_at": "invalid"}), (0, {"request_started_at": "2026-11-17T23:00:00"})]
        for index, change in changes:
            with self.subTest(change=change):
                value = self.response_data()
                value["target_inventory"]["coverage"]["pages"][index].update(change)
                value, _ = self.referenced(value)
                self.assert_claim_rejected_without_mutation(value)
        value = self.response_data()
        page = value["target_inventory"]["coverage"]["pages"][1]
        page["response_observed_at"] = value["target_inventory"]["observed_at"]
        value, _ = self.referenced(value)
        self.assert_claim_rejected_without_mutation(value)
        value = self.response_data()
        value["target_inventory"]["observed_at"] = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        value, _ = self.referenced(value)
        self.assert_claim_rejected_without_mutation(value)

    def test_normal_read_response_ref_retains_original_full_object_and_collision_checks(self):
        changes = [{"complete": False}, {"includes_files": False}, {"account_ref": "other-account"},
            {"destination": DESTINATION + "-sibling"}, {"total_children": 6},
            {"schema": "wrong"}, {"page_url": "https://pan.baidu.com/s/SYNTHETIC"}]
        for change in changes:
            with self.subTest(change=change):
                value = self.response_data()
                value["target_inventory"].update(change)
                value, _ = self.referenced(value)
                self.assert_claim_rejected_without_mutation(value)
        value = self.response_data()
        value["target_inventory"]["children"][0]["name"] = value["source"]["roots"][0]["name"].upper()
        value, _ = self.referenced(value)
        result = self.assert_claim_rejected_without_mutation(value)
        self.assertIn("SAME_NAME_TARGET_ALREADY_VISIBLE", result.stderr)

    def test_casefold_visible_target_refuses_without_mutation(self):
        value=self.claim_data(name='ai广告挂机')
        value['child_paths']=[DESTINATION+'/AI广告挂机']
        self.assert_claim_rejected_without_mutation(value)

    def test_complete_inventory_ordinary_file_reserves_name(self):
        value=self.claim_data(name='ai广告挂机')
        value['target_inventory'].update(total_children=1,children=[{'target_id':'SYNTHETIC-FILE','name':'AI广告挂机','is_dir':False,'size':8}])
        self.assert_claim_rejected_without_mutation(value)

    def test_receipt_persists_safe_response_in_same_transaction(self):
        op=self.successful('claim',self.claim_data())
        row={'operation_id':op['operation_id'],'at':STAMP,'http_status':200,'errno':0,'message':'not persisted','original_http_body_bytes_preserved':False}
        marked=self.successful('receipt',{'operation_id':op['operation_id'],'actual_ui_success':True,'business_responses':[row]})
        self.assertTrue(marked['receipt_success'])
        evidence=[json.loads(p.read_text(encoding='utf-8')) for p in self.evidence_files() if 'receipt-' in p.name]
        self.assertEqual(evidence[0]['business_responses'][0]['http_status'],200)
        self.assertNotIn('message',evidence[0]['business_responses'][0])

    def test_receipt_rejects_response_bound_to_other_operation_without_mutation(self):
        op=self.successful('claim',self.claim_data());before=self.journal_bytes()
        row={'operation_id':'op-'+'f'*64,'at':STAMP,'http_status':200,'errno':0}
        result,_=self.run_helper('receipt',{'operation_id':op['operation_id'],'actual_ui_success':True,'business_responses':[row]})
        self.assertNotEqual(result.returncode,0);self.assertEqual(self.journal_bytes(),before)

    def test_visible_same_name_collision_refuses_claim(self):
        value = self.claim_data(); value["child_paths"] = [DESTINATION + "/" + value["source"]["roots"][0]["name"]]
        self.assert_claim_rejected_without_mutation(value)

    def test_journal_same_name_other_share_refuses_claim(self):
        self.journal.prepare("900002", SHARE_B, DESTINATION,
            [{"source_id": "SYNTH-OTHER-SOURCE", "name": "SYNTHETIC raw root", "is_dir": True, "size": 0}],
            CATEGORY, "pan-current-authorized-account")
        self.assert_claim_rejected_without_mutation(self.claim_data())

    def test_deferred_share_is_rejected_while_other_work_remains_active(self):
        self.q.block_scope("share:" + SHARE_A, "SYNTHETIC share gate")
        self.assertEqual(self.q.status()["phase"], "active")
        self.assert_claim_rejected_without_mutation(self.claim_data())

    def test_platform_block_is_rejected_even_when_other_site_work_is_active(self):
        other = article("900002", SHARE_B, access_state="not_checked", shares=[])
        self.write_catalog([self.primary, other])
        self.q.block_scope("platform:baidu", "SYNTHETIC errno113 platform gate")
        self.assertEqual(self.q.status()["phase"], "active")
        self.assert_claim_rejected_without_mutation(self.claim_data())

    def test_paused_control_and_external_lease_refuse_claim(self):
        self.q.set_phase("paused", "SYNTHETIC human paused")
        self.assert_claim_rejected_without_mutation(self.claim_data())
        self.q.set_phase("active", "SYNTHETIC explicit human recovery", human_confirmed=True)
        self.q.lock_path.write_text("SYNTHETIC stale lease", encoding="utf-8")
        self.assert_claim_rejected_without_mutation(self.claim_data())
        self.assertTrue(self.q.lock_path.exists())

    def test_invalid_share_or_article_is_not_claimed_when_other_work_is_active(self):
        for kind, scope in [("share_expired", "share:" + SHARE_A), ("content_removed", "article:900001")]:
            ref = self.root / ("SYNTHETIC-invalid-" + kind + ".json")
            ref.write_text(json.dumps({"kind": kind, "scope": scope, "confirmed": True, "synthetic": True}), encoding="utf-8")
            self.q.mark_invalid(scope, kind, ref)
            self.assertEqual(self.q.status()["phase"], "active")
            self.assert_claim_rejected_without_mutation(self.claim_data())

    def test_article_outside_current_latest_four_transfer_batch_cannot_jump_queue(self):
        cards = [article(str(910000 + i), SHARE_B + str(i), published_at="2026-11-16") for i in range(4)]
        self.write_catalog(cards + [self.primary])
        self.assertEqual(len(self.q.next_batch(4, kinds=["transfer"])["items"]), 4)
        self.assert_claim_rejected_without_mutation(self.claim_data())

    def test_receipt_requires_real_caller_success_flag_not_truthy_json(self):
        claimed = self.successful("claim", self.claim_data())
        for success in [False, None, 1, "保存成功"]:
            before = self.journal_bytes(); files = self.evidence_files()
            result, _ = self.run_helper("receipt", {"operation_id": claimed["operation_id"], "actual_ui_success": success})
            with self.subTest(success=success):
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.journal_bytes(), before)
                self.assertEqual(self.evidence_files(), files)

    def test_verify_account_mismatch_refuses_upgrade(self):
        claimed = self.submitted()
        before = self.journal_bytes()
        result, _ = self.run_helper("verify", self.readback(claimed, account_matches=False))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, self.journal_bytes())

    def test_verify_wrong_destination_or_missing_rows_cannot_upgrade(self):
        claimed = self.submitted()
        for change in [{"destination": DESTINATION + "-other"}, {"rows": []}]:
            before = self.journal_bytes()
            value = self.successful("verify", self.readback(claimed, **change))
            self.assertEqual(value["verified"], [])
            self.assertEqual(before, self.journal_bytes())

    def test_verify_bad_metadata_or_source_target_id_reuse_is_rejected(self):
        claimed = self.submitted()
        for change in [{"is_dir": False}, {"size": 1}, {"target_id": "SYNTH-SOURCE-900001"}, {"source_id": "SYNTH-WRONG"}]:
            value = self.readback(claimed); value["rows"][0].update(change)
            before = self.journal_bytes()
            result, _ = self.run_helper("verify", value)
            with self.subTest(change=change):
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(before, self.journal_bytes())

    def test_verify_preserves_ascii_space_not_nbsp_visual_equivalent(self):
        claimed = self.submitted("SYNTHETIC raw name")
        before = self.journal_bytes()
        mismatch = self.successful("verify", self.readback(claimed, "SYNTHETIC\u00a0raw name"))
        self.assertEqual(mismatch["verified"], [])
        self.assertEqual(before, self.journal_bytes())
        exact = self.successful("verify", self.readback(claimed, "SYNTHETIC raw name"))
        self.assertEqual(len(exact["verified"]), 1)
        self.assertEqual(self.journal.get(claimed["operation_id"])["verified_rows"][0]["name"], "SYNTHETIC raw name")

    def test_verify_preserves_nbsp_when_nbsp_is_the_actual_raw_name(self):
        raw = "SYNTHETIC\u00a0raw name"
        claimed = self.submitted(raw)
        mismatch = self.successful("verify", self.readback(claimed, "SYNTHETIC raw name"))
        self.assertEqual(mismatch["verified"], [])
        exact = self.successful("verify", self.readback(claimed, raw))
        self.assertEqual(len(exact["verified"]), 1)
        self.assertEqual(self.journal.get(claimed["operation_id"])["verified_rows"][0]["name"], raw)

    def test_three_roots_are_verified_only_as_one_complete_operation(self):
        value = self.claim_data()
        value["source"]["roots"] = [{"source_id": "SYNTH-MULTI-" + str(i), "name": "SYNTH root " + str(i),
            "is_dir": True, "size": 0, "checked": True} for i in range(3)]
        value["declared_count"] = 3
        claimed = self.successful("claim", value)
        self.successful("receipt", {"operation_id": claimed["operation_id"], "actual_ui_success": True})
        rows = [{"target_id": "SYNTH-TARGET-" + str(i), "name": "SYNTH root " + str(i),
            "is_dir": True, "size": 0} for i in range(3)]
        partial = {"destination": DESTINATION, "account_matches": True, "observed_at": STAMP, "rows": rows[:2]}
        self.assertEqual(self.successful("verify", partial)["verified"], [])
        self.assertEqual(self.journal.get(claimed["operation_id"])["state"], "submitted")
        whole = {**partial, "rows": rows}
        verified = self.successful("verify", whole)["verified"]
        self.assertEqual(len(verified), 1)
        self.assertEqual(verified[0]["operation_id"], claimed["operation_id"])
        self.assertEqual(verified[0]["target_ids"], [row["target_id"] for row in rows])
        self.assertEqual(self.journal.get(claimed["operation_id"])["state"], "saved_root_verified")

    def test_repeated_verify_is_read_only_after_saved(self):
        claimed = self.submitted()
        self.successful("verify", self.readback(claimed))
        before = self.journal_bytes(); files = self.evidence_files()
        repeated = self.successful("verify", self.readback(claimed))
        self.assertEqual(repeated["verified"], [])
        self.assertEqual(before, self.journal_bytes())
        self.assertEqual(files, self.evidence_files())


if __name__ == "__main__":
    unittest.main()
