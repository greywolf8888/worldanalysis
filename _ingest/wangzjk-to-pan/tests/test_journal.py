"""SYNTHETIC ONLY: isolated journal tests, no real accounts, network or browser.

All temporary files are created below this branch's tmp/ and cleaned by
TemporaryDirectory. The valid-looking share locators are synthetic fixtures.
Run only this suite with Python -B to avoid bytecode writes outside tmp/.
"""
from __future__ import annotations

from copy import deepcopy
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

BRANCH = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("synthetic_isolated_journal", BRANCH / "lib" / "journal.py")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)
Journal = module.Journal
JournalError = module.JournalError
JournalLocked = module.JournalLocked
IdentityConflict = module.IdentityConflict
canonical_share = module.canonical_share
TARGET = "/SYNTHETIC_ONLY/wangzjk.com"
DESTINATION = TARGET + "/AI视频"
SHARE = "https://pan.baidu.com/s/1SYNTHETIC_SHARE_A"
ACCOUNT = "synthetic-account-A"
ROOTS = [
    {"source_id": "SYNTH-SRC-1", "name": "合成课程", "is_dir": True, "size": 0},
    {"source_id": "SYNTH-SRC-2", "name": "合成说明.txt", "is_dir": False, "size": 123},
]
ROWS = [dict(root, target_id=f"SYNTH-TARGET-{index}") for index, root in enumerate(ROOTS, 1)]


class CanonicalShareTests(unittest.TestCase):
    def test_real_forms_share_one_key_and_strip_access_information(self):
        expected = SHARE
        for url in (SHARE + "?pwd=SYNTHETIC_ONLY#SYNTHETIC_FRAGMENT",
                    "https://pan.baidu.com/share/init?surl=SYNTHETIC_SHARE_A&pwd=SYNTHETIC_ONLY#fragment",
                    "http://PAN.BAIDU.COM/s/1SYNTHETIC_SHARE_A/"):
            with self.subTest(url_kind=url.split("?")[0]):
                self.assertEqual(canonical_share(url), expected)

    def test_rejects_untrusted_or_ambiguous_locators(self):
        for url in ("https://pan.baidu.com.evil.test/s/1abc",
                    "https://synthetic:fixture@pan.baidu.com/s/1abc",
                    "https://pan.baidu.com:443/s/1abc",
                    "https://pan.baidu.com./s/1abc",
                    "file:///s/1abc", "https://pan.baidu.com/s/abc",
                    "https://pan.baidu.com/s/1a%2fb",
                    "https://pan.baidu.com/share/init?surl=a&surl=b",
                    "https://pan.baidu.com/share/init?surl=",
                    "https://pan.baidu.com/share/init?pwd=SYNTHETIC_ONLY",
                    " https://pan.baidu.com/s/1abc", SHARE + "\n", None):
            with self.subTest(case_type=type(url).__name__):
                with self.assertRaises(JournalError):
                    canonical_share(url)


class RootNameCollisionKeyTests(unittest.TestCase):
    def test_nfkc_casefold_is_only_a_collision_projection(self):
        for left, right in (("AI广告挂机", "ai广告挂机"),
                            ("ＡＩ广告挂机", "ai广告挂机"),
                            ("Straße", "STRASSE"),
                            ("Café", "Cafe\u0301"),
                            ("raw\u00a0name", "raw name")):
            with self.subTest(left=left, right=right):
                original = (left, right)
                self.assertEqual(module.root_name_collision_key(left), module.root_name_collision_key(right))
                self.assertEqual((left, right), original)
        self.assertNotEqual(module.root_name_collision_key("ai广告挂机"),
                            module.root_name_collision_key("ai广告挂机(1)"))


class SyntheticJournalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_root = BRANCH / "tmp"
        cls.tmp_root.mkdir(exist_ok=True)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="synthetic-journal-", dir=self.tmp_root)
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.state_dir = self.base / "state"
        self.journal = Journal(self.state_dir)
        self.evidence_counter = 0

    def evidence(self, data, name=None):
        self.evidence_counter += 1
        path = self.base / (name or f"synthetic-evidence-{self.evidence_counter}.json")
        path.write_text(json.dumps(dict(data, synthetic=True), ensure_ascii=False), encoding="utf-8")
        return path

    def target(self):
        reference = self.evidence({"kind": "target_confirmation", "path": TARGET, "confirmed": True})
        self.journal.set_target(TARGET, reference)
        return reference

    def prepare(self, **overrides):
        if self.journal.status()["target"] is None:
            self.target()
        arguments = dict(article_id="900001", share_url=SHARE, destination=DESTINATION,
                         roots=deepcopy(ROOTS), category="AI视频", account_ref=ACCOUNT)
        arguments.update(overrides)
        return self.journal.prepare(**arguments)

    def receipt(self, operation, success=True, **overrides):
        data = dict(kind="transfer_receipt", operation_id=operation["operation_id"],
            destination=operation["destination"], account_ref=operation["account_ref"],
            source_ids=[root["source_id"] for root in operation["roots"]], success=success)
        data.update(overrides)
        reference = self.evidence(data)
        self.journal.receipt(operation["operation_id"], reference)
        return reference

    def submitted(self):
        operation = self.prepare()
        self.journal.claim(operation["operation_id"])
        self.receipt(operation)
        return operation

    def readback(self, operation, rows=None, **overrides):
        data = dict(kind="root_readback", operation_id=operation["operation_id"],
            destination=DESTINATION, account_matches=True, rows=deepcopy(ROWS if rows is None else rows))
        data.update(overrides)
        return self.evidence(data)

    def verify(self, operation, rows=None, **overrides):
        rows = deepcopy(ROWS if rows is None else rows)
        reference = self.readback(operation, rows)
        arguments = dict(op_id=operation["operation_id"], readback_ref=reference, rows=rows,
                         observed_destination=DESTINATION, account_matches=True)
        arguments.update(overrides)
        return self.journal.verify(**arguments)

    def test_constructor_and_empty_readers_do_not_create_state(self):
        self.assertFalse(self.state_dir.exists())
        self.assertEqual(self.journal.operations(), [])
        self.assertEqual(self.journal.status()["operation_count"], 0)
        with self.assertRaises(JournalError):
            self.journal.get("synthetic-missing")
        self.assertFalse(self.state_dir.exists())

    def v4_destination_fixture(self, **changes):
        self.target()
        account = 'pan-current-authorized-account'
        task, request = 'transfer-' + '1' * 40, 'transfer-' + '2' * 40
        ref = lambda p: {'path': p, 'sha256': 'a' * 64}
        roots = deepcopy(ROOTS[:1])
        proof = {'kind': 'v4_operation_destination', 'acquisition_scope': 'project_folder',
                 'operation_id': Journal._key(SHARE, account), 'article_id': '900001',
                 'destination': '/Worldanalysis', 'account_ref': account,
                 'source_sha256': hashlib.sha256(SHARE.encode()).hexdigest(), 'roots': roots,
                 'task_ref': ref(f'_exchange/control/tasks/{task}.json'),
                 'plan_ref': ref(f'_exchange/dsh/plans/{task}.json'),
                 'transfer_request_ref': ref(f'_exchange/control/transfer-requests/{request}.json'),
                 'current_account_ref': ref(f'_exchange/control/decisions/{request}-current-account.json')}
        proof.update(changes)
        name = self.state_dir / 'evidence' / ('quick-v4-operation-destination-' + '0' * 32 + '.json')
        name.parent.mkdir(exist_ok=True)
        name.write_text(json.dumps(proof), encoding='utf8')
        return name, roots, account

    def test_current_v4_destination_is_bound_without_changing_the_legacy_target(self):
        proof, roots, account = self.v4_destination_fixture()
        with self.assertRaises(JournalError):
            self.prepare(destination='/Worldanalysis', roots=roots, account_ref=account)
        operation = self.prepare(destination='/Worldanalysis', roots=roots, account_ref=account,
                                 v4_destination_evidence_ref=proof)
        self.assertEqual(operation['destination'], '/Worldanalysis')
        self.assertEqual(self.journal.status()['target']['path'], TARGET)
        self.assertEqual(self.journal.get(operation['operation_id']), operation)

    def test_current_v4_destination_rejects_other_account_source_or_evidence(self):
        proof, roots, account = self.v4_destination_fixture()
        for change in ({'account_ref': 'another-account'}, {'destination': '/unrelated'},
                       {'roots': [dict(roots[0], source_id='wrong-source')]}):
            options = dict(destination='/Worldanalysis', roots=roots, account_ref=account,
                           v4_destination_evidence_ref=proof)
            options.update(change)
            with self.subTest(change=change), self.assertRaises(JournalError):
                self.prepare(**options)
        operation = self.prepare(destination='/Worldanalysis', roots=roots, account_ref=account,
                                 v4_destination_evidence_ref=proof)
        proof.write_text('{}', encoding='utf8')
        with self.assertRaises(JournalError):
            self.journal.get(operation['operation_id'])

    def test_target_requires_explicit_exact_confirmation_and_is_immutable(self):
        for data in ({"kind": "target_confirmation", "path": TARGET, "confirmed": False},
                     {"kind": "target_confirmation", "path": TARGET + "-other", "confirmed": True}):
            with self.assertRaises(JournalError):
                self.journal.set_target(TARGET, self.evidence(data))
        reference = self.target()
        before = self.journal.path.read_bytes()
        self.journal.set_target(TARGET, reference)
        self.assertEqual(self.journal.path.read_bytes(), before)
        other = self.evidence({"kind": "target_confirmation", "path": TARGET + "-other", "confirmed": True})
        with self.assertRaises(IdentityConflict):
            self.journal.set_target(TARGET + "-other", other)
        with self.assertRaises(JournalError):
            self.journal.set_target("/", reference)

    def test_prepare_needs_confirmed_business_root(self):
        with self.assertRaises(JournalError):
            self.journal.prepare("900001", SHARE, DESTINATION, ROOTS, "AI视频", ACCOUNT)
        self.assertFalse(self.journal.path.exists())

    def test_cloud_destination_has_exact_root_boundary(self):
        self.target()
        for path in (TARGET + "-sibling/AI", "/other", "relative/path", TARGET + "/../other",
                     TARGET + "//AI", TARGET + "/AI/", TARGET + "/a\\b",
                     TARGET + "/%2e%2e", TARGET + "/%2fother"):
            with self.subTest(path=path):
                with self.assertRaises(JournalError):
                    self.prepare(destination=path)
        self.assertEqual(self.journal.operations(), [])

    def test_roots_require_safe_complete_exact_metadata(self):
        self.target()
        invalid = [[], [{}], [dict(ROOTS[0], name="../synthetic")],
            [dict(ROOTS[0], name="a/b")], [dict(ROOTS[0], name="%2e%2e")],
            [dict(ROOTS[0], size=True)], [dict(ROOTS[0], size=-1)],
            [dict(ROOTS[0], size=1.0)], [dict(ROOTS[0], is_dir=1)],
            [dict(ROOTS[0], source_id="")], [ROOTS[0], ROOTS[0]],
            [ROOTS[0], dict(ROOTS[1], source_id=ROOTS[0]["source_id"])],
            [dict(ROOTS[0], name="bad\x00name")]]
        for roots in invalid:
            with self.subTest(roots=roots):
                with self.assertRaises(JournalError):
                    self.prepare(roots=roots)
        self.assertEqual(self.journal.operations(), [])

    def test_same_share_account_is_one_operation_across_articles_categories_and_restart(self):
        first = self.prepare(share_url=SHARE + "?pwd=SYNTHETIC_ONLY#fragment")
        second = self.prepare(article_id="900002", category="待分类",
            share_url="https://pan.baidu.com/share/init?surl=SYNTHETIC_SHARE_A&pwd=SYNTHETIC_ONLY")
        self.assertEqual(first["operation_id"], second["operation_id"])
        self.assertEqual(len(Journal(self.state_dir).operations()), 1)
        self.assertEqual(second["article_ids"], ["900001", "900002"])
        self.assertEqual(second["category_refs"], ["AI视频", "待分类"])
        stored = self.journal.path.read_text(encoding="utf-8")
        self.assertNotIn("pwd", stored)
        self.assertNotIn("SYNTHETIC_ONLY#", stored)
        before = self.journal.path.read_bytes()
        self.prepare(article_id="900002", category="待分类")
        self.assertEqual(self.journal.path.read_bytes(), before)

    def test_destination_or_source_change_cannot_reopen_identity(self):
        operation = self.prepare()
        for state in ("prepared", "submission_unknown"):
            before = self.journal.path.read_bytes()
            for changes in ({"destination": TARGET + "/新分类"},
                            {"roots": [dict(ROOTS[0], name="Renamed root"), ROOTS[1]]},
                            {"roots": [dict(ROOTS[0], size=1), ROOTS[1]]}):
                with self.assertRaises(IdentityConflict):
                    self.prepare(**changes)
            self.assertEqual(self.journal.path.read_bytes(), before)
            self.assertEqual(self.journal.get(operation["operation_id"])["state"], state)
            self.assertEqual(len(self.journal.operations()), 1)
            if state == "prepared":
                self.journal.claim(operation["operation_id"])

    def test_other_share_same_name_is_reserved_in_every_operation_state(self):
        for state in ("prepared", "submission_unknown", "needs_reconcile", "submitted",
                      "saved_root_verified", "blocked"):
            with self.subTest(state=state):
                self.journal = Journal(self.base / ("state-" + state))
                operation = self.prepare()
                op_id = operation["operation_id"]
                if state not in {"prepared", "blocked"}:
                    self.journal.claim(op_id)
                if state == "needs_reconcile":
                    self.journal.ambiguous(op_id, "SYNTHETIC uncertain submission")
                elif state in {"submitted", "saved_root_verified"}:
                    self.receipt(operation)
                    if state == "saved_root_verified":
                        self.verify(operation)
                elif state == "blocked":
                    self.journal.block(op_id, "SYNTHETIC closed operation")
                before = self.journal.path.read_bytes()
                with self.assertRaises(IdentityConflict):
                    self.prepare(article_id="900002", share_url=SHARE + "_OTHER",
                        roots=[dict(ROOTS[0], source_id="SYNTH-OTHER-SOURCE")], category="待分类")
                self.assertEqual(self.journal.path.read_bytes(), before)
                self.assertEqual(self.journal.get(op_id)["state"], state)
                self.assertEqual(len(self.journal.operations()), 1)

    def test_stale_preflights_cannot_claim_two_shares_with_same_target_name(self):
        self.target()
        second = Journal(self.state_dir)
        # Both callers finished their read-only preflight before either mutation.
        self.assertEqual(self.journal.operations(), [])
        self.assertEqual(second.operations(), [])
        first = self.prepare()
        self.journal.claim(first["operation_id"])
        before = self.journal.path.read_bytes()
        with self.assertRaises(IdentityConflict):
            second.prepare("900002", SHARE + "_OTHER", DESTINATION,
                [dict(ROOTS[0], source_id="SYNTH-OTHER-SOURCE")], "AI视频", ACCOUNT)
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertEqual(len(second.operations()), 1)
        self.assertEqual(second.get(first["operation_id"])["state"], "submission_unknown")
        with self.assertRaises(JournalError):
            second.claim(first["operation_id"])

    def test_claim_rechecks_legacy_prepared_same_name_without_reopening_unknown(self):
        first = self.prepare()
        self.journal.claim(first["operation_id"])
        second = self.prepare(article_id="900002", share_url=SHARE + "_OTHER",
            roots=[dict(ROOTS[0], source_id="SYNTH-OTHER-SOURCE", name="Initially distinct")])
        # Synthetic pre-upgrade checkpoint: two operations already reserve one name.
        data = json.loads(self.journal.path.read_text(encoding="utf-8"))
        data["operations"][second["operation_id"]]["roots"][0]["name"] = ROOTS[0]["name"]
        self.journal.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = self.journal.path.read_bytes()
        with self.assertRaises(IdentityConflict):
            Journal(self.state_dir).claim(second["operation_id"])
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertEqual(self.journal.get(second["operation_id"])["state"], "prepared")
        self.assertFalse(self.journal.get(second["operation_id"])["ever_claimed"])
        self.assertEqual(self.journal.get(first["operation_id"])["state"], "submission_unknown")
        with self.assertRaises(JournalError):
            self.journal.claim(first["operation_id"])

    def test_folded_other_share_name_is_reserved_in_every_operation_state(self):
        for state in ("prepared", "submission_unknown", "needs_reconcile", "submitted",
                      "saved_root_verified", "blocked"):
            with self.subTest(state=state):
                self.journal = Journal(self.base / ("folded-state-" + state))
                root = dict(ROOTS[0], name="AI广告挂机")
                operation = self.prepare(roots=[root])
                op_id = operation["operation_id"]
                if state not in {"prepared", "blocked"}:
                    self.journal.claim(op_id)
                if state == "needs_reconcile":
                    self.journal.ambiguous(op_id, "SYNTHETIC uncertain submission")
                elif state in {"submitted", "saved_root_verified"}:
                    self.receipt(operation)
                    if state == "saved_root_verified":
                        self.verify(operation, rows=[dict(root, target_id="SYNTH-TARGET-FOLDED")])
                elif state == "blocked":
                    self.journal.block(op_id, "SYNTHETIC closed operation")
                before = self.journal.path.read_bytes()
                with self.assertRaises(IdentityConflict):
                    self.prepare(article_id="900002", share_url=SHARE + "_OTHER",
                        roots=[dict(root, source_id="SYNTH-OTHER-SOURCE", name="ai广告挂机")])
                self.assertEqual(self.journal.path.read_bytes(), before)
                stored = self.journal.get(op_id)
                self.assertEqual(stored["state"], state)
                self.assertEqual(stored["roots"], [root])
                self.assertEqual(len(self.journal.operations()), 1)

    def test_compatibility_and_canonical_equivalents_reserve_without_renaming(self):
        for index, (left, right) in enumerate((("ＡＩ广告挂机", "ai广告挂机"),
                                               ("Straße", "STRASSE"),
                                               ("Café", "Cafe\u0301"),
                                               ("raw\u00a0name", "raw name"))):
            with self.subTest(left=left, right=right):
                self.journal = Journal(self.base / ("normalized-" + str(index)))
                root = dict(ROOTS[0], name=left)
                operation = self.prepare(roots=[root])
                before = self.journal.path.read_bytes()
                with self.assertRaises(IdentityConflict):
                    self.prepare(article_id="900002", share_url=SHARE + "_OTHER",
                        roots=[dict(root, source_id="SYNTH-OTHER-SOURCE", name=right)])
                self.assertEqual(self.journal.path.read_bytes(), before)
                claimed = self.journal.claim(operation["operation_id"])
                self.assertEqual(claimed["roots"], [root])
                self.assertEqual(claimed["operation_id"], operation["operation_id"])

    def test_new_selection_rejects_folded_multiple_roots_without_mutation(self):
        self.target()
        before = self.journal.path.read_bytes()
        for left, right in (("AI广告挂机", "ai广告挂机"),
                            ("ＡＩ广告挂机", "ai广告挂机"),
                            ("Café", "Cafe\u0301")):
            roots = [dict(ROOTS[0], name=left), dict(ROOTS[1], name=right)]
            original = deepcopy(roots)
            with self.subTest(left=left, right=right):
                with self.assertRaises(IdentityConflict):
                    self.prepare(roots=roots)
                self.assertEqual(self.journal.path.read_bytes(), before)
                self.assertEqual(roots, original)
                self.assertEqual(self.journal.operations(), [])

    def test_collision_keys_are_only_evaluated_under_prepare_and_claim_lock(self):
        key = module.root_name_collision_key
        calls = []
        def guarded_key(name):
            self.assertTrue(self.journal.lock_path.exists())
            calls.append(name)
            return key(name)
        with patch.object(module, "root_name_collision_key", side_effect=guarded_key):
            operation = self.prepare(roots=[dict(ROOTS[0], name="AI广告挂机")])
            prepare_calls = len(calls)
            self.assertGreater(prepare_calls, 0)
            self.journal.claim(operation["operation_id"])
            self.assertGreater(len(calls), prepare_calls)

    def test_stale_preflights_cannot_prepare_two_folded_destination_names(self):
        self.target()
        second = Journal(self.state_dir)
        self.assertEqual(self.journal.operations(), [])
        self.assertEqual(second.operations(), [])
        first = self.prepare(roots=[dict(ROOTS[0], name="AI广告挂机")])
        self.journal.claim(first["operation_id"])
        before = self.journal.path.read_bytes()
        with self.assertRaises(IdentityConflict):
            second.prepare("900002", SHARE + "_OTHER", DESTINATION,
                [dict(ROOTS[0], source_id="SYNTH-OTHER-SOURCE", name="ai广告挂机")], "AI视频", ACCOUNT)
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertEqual(second.get(first["operation_id"])["state"], "submission_unknown")

    def test_claim_rechecks_folded_legacy_prepared_conflict_without_reopening_unknown(self):
        first = self.prepare(roots=[dict(ROOTS[0], name="AI广告挂机")])
        self.journal.claim(first["operation_id"])
        second = self.prepare(article_id="900002", share_url=SHARE + "_OTHER",
            roots=[dict(ROOTS[0], source_id="SYNTH-OTHER-SOURCE", name="Initially distinct")])
        data = json.loads(self.journal.path.read_text(encoding="utf-8"))
        data["operations"][second["operation_id"]]["roots"][0]["name"] = "ai广告挂机"
        self.journal.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = self.journal.path.read_bytes()
        with self.assertRaises(IdentityConflict):
            Journal(self.state_dir).claim(second["operation_id"])
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertFalse(self.journal.get(second["operation_id"])["ever_claimed"])
        self.assertEqual(self.journal.get(first["operation_id"])["state"], "submission_unknown")
        with self.assertRaises(JournalError):
            self.journal.claim(first["operation_id"])

    def test_legacy_folded_multiple_roots_remain_readonly_loadable_but_cannot_claim(self):
        operation = self.prepare(roots=[dict(ROOTS[0], name="AI广告挂机"),
                                        dict(ROOTS[1], name="Initially distinct")])
        data = json.loads(self.journal.path.read_text(encoding="utf-8"))
        data["operations"][operation["operation_id"]]["roots"][1]["name"] = "ai广告挂机"
        self.journal.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = self.journal.path.read_bytes()
        fresh = Journal(self.state_dir)
        with patch.object(module, "root_name_collision_key", side_effect=AssertionError("readers must not fold")):
            self.assertEqual(fresh.status()["states"], {"prepared": 1})
            self.assertEqual(len(fresh.operations()), 1)
            self.assertEqual([x["name"] for x in fresh.get(operation["operation_id"])["roots"]],
                             ["AI广告挂机", "ai广告挂机"])
        with self.assertRaises(IdentityConflict):
            fresh.claim(operation["operation_id"])
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertFalse(fresh.get(operation["operation_id"])["ever_claimed"])
        self.assertFalse(fresh.lock_path.exists())

    def test_legacy_submitted_folded_multiple_roots_can_still_verify_exact_names(self):
        operation = self.prepare(roots=[dict(ROOTS[0], name="AI广告挂机"),
                                        dict(ROOTS[1], name="Initially distinct")])
        self.journal.claim(operation["operation_id"])
        self.receipt(operation)
        data = json.loads(self.journal.path.read_text(encoding="utf-8"))
        stored = data["operations"][operation["operation_id"]]
        stored["roots"][1]["name"] = "ai广告挂机"
        self.journal.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        rows = [dict(root, target_id="SYNTH-LEGACY-TARGET-" + str(i)) for i, root in enumerate(stored["roots"])]
        with patch.object(module, "root_name_collision_key", side_effect=AssertionError("readback must stay exact")):
            verified = self.verify(operation, rows=rows)
        self.assertEqual(verified["state"], "saved_root_verified")
        self.assertEqual([x["name"] for x in verified["verified_rows"]], ["AI广告挂机", "ai广告挂机"])

    def test_folded_names_still_use_exact_account_and_destination_reservation_scope(self):
        first = self.prepare(roots=[dict(ROOTS[0], name="AI广告挂机")])
        second = self.prepare(roots=[dict(ROOTS[0], name="ai广告挂机")], account_ref="synthetic-account-B")
        third = self.prepare(article_id="900002", share_url=SHARE + "_OTHER",
            destination=TARGET + "/ai视频", roots=[dict(ROOTS[0], name="ai广告挂机")])
        self.assertEqual(len({x["operation_id"] for x in (first, second, third)}), 3)
        self.assertEqual(len(self.journal.operations()), 3)

    def test_casefold_does_not_change_operation_identity_or_strict_readback(self):
        root = dict(ROOTS[0], name="ai广告挂机")
        operation = self.prepare(roots=[root])
        self.journal.claim(operation["operation_id"])
        self.receipt(operation)
        before = self.journal.path.read_bytes()
        for name in ("AI广告挂机", "ＡＩ广告挂机", "ai广告挂机(1)"):
            with self.subTest(name=name):
                with self.assertRaises(IdentityConflict):
                    self.prepare(roots=[dict(root, name=name)])
                with self.assertRaises(JournalError):
                    self.verify(operation, rows=[dict(root, name=name, target_id="SYNTH-TARGET-EXACT")])
                self.assertEqual(self.journal.path.read_bytes(), before)
                self.assertEqual(self.journal.get(operation["operation_id"])["state"], "submitted")
        with self.assertRaises(JournalError):
            self.journal.claim(operation["operation_id"])
        verified = self.verify(operation, rows=[dict(root, target_id="SYNTH-TARGET-EXACT")])
        self.assertEqual(verified["verified_rows"][0]["name"], root["name"])
        self.assertEqual(verified["operation_id"], operation["operation_id"])

    def test_distinct_nonsecret_account_refs_do_not_merge(self):
        first = self.prepare()
        second = self.prepare(account_ref="synthetic-account-B")
        self.assertNotEqual(first["operation_id"], second["operation_id"])
        self.assertEqual(len(self.journal.operations()), 2)

    def test_returned_objects_and_input_roots_cannot_change_checkpoints(self):
        roots = deepcopy(ROOTS)
        operation = self.prepare(roots=roots)
        roots[0]["name"] = "changed"
        operation["state"] = "saved_root_verified"
        result = self.journal.operations()
        result[0]["roots"][0]["name"] = "changed"
        actual = self.journal.get(operation["operation_id"])
        self.assertEqual(actual["state"], "prepared")
        self.assertNotIn("changed", [root["name"] for root in actual["roots"]])

    def test_claim_is_durable_before_ui_and_cannot_repeat_after_restart(self):
        operation = self.prepare()
        claimed = self.journal.claim(operation["operation_id"])
        self.assertEqual(claimed["state"], "submission_unknown")
        self.assertTrue(claimed["ever_claimed"])
        with self.assertRaises(JournalError):
            Journal(self.state_dir).claim(operation["operation_id"])
        self.prepare(article_id="900002")
        with self.assertRaises(JournalError):
            self.journal.claim(operation["operation_id"])

    def test_old_mutation_lock_is_never_expired_or_removed(self):
        operation = self.prepare()
        self.journal.lock_path.write_text("SYNTHETIC crash lock", encoding="utf-8")
        os.utime(self.journal.lock_path, (0, 0))
        before = self.journal.path.read_bytes()
        with self.assertRaises(JournalLocked):
            self.journal.claim(operation["operation_id"])
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertEqual(self.journal.lock_path.read_text(encoding="utf-8"), "SYNTHETIC crash lock")
        self.assertEqual(self.journal.status()["states"], {"prepared": 1})

    def test_o_excl_lock_serializes_two_journal_instances(self):
        operation = self.prepare()
        with self.journal._locked():
            self.assertTrue(self.journal.lock_path.exists())
            with self.assertRaises(JournalLocked):
                Journal(self.state_dir).claim(operation["operation_id"])
        self.assertFalse(self.journal.lock_path.exists())

    def test_atomic_replace_failure_keeps_old_checkpoint_and_cleans_temporary(self):
        operation = self.prepare()
        before = self.journal.path.read_bytes()
        with patch.object(module.os, "replace", side_effect=OSError("SYNTHETIC disk fault")):
            with self.assertRaises(OSError):
                self.journal.claim(operation["operation_id"])
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertFalse(self.journal.lock_path.exists())
        self.assertEqual(list(self.state_dir.glob("*.tmp")), [])

    def test_atomic_publication_uses_fully_written_json_with_lock_held(self):
        operation = self.prepare()
        original_replace = module.os.replace
        observed = []
        def inspect_replace(source, destination):
            old = json.loads(Path(destination).read_text(encoding="utf-8"))
            new = json.loads(Path(source).read_text(encoding="utf-8"))
            self.assertEqual(old["operations"][operation["operation_id"]]["state"], "prepared")
            self.assertEqual(new["operations"][operation["operation_id"]]["state"], "submission_unknown")
            self.assertTrue(self.journal.lock_path.exists())
            observed.append(True)
            return original_replace(source, destination)
        with patch.object(module.os, "replace", side_effect=inspect_replace):
            self.journal.claim(operation["operation_id"])
        self.assertEqual(observed, [True])

    def test_successful_flow_is_root_only_and_idempotent_without_resubmission(self):
        operation = self.submitted()
        reference = self.readback(operation)
        result = self.journal.verify(operation["operation_id"], reference, ROWS, DESTINATION, True)
        self.assertEqual(result["state"], "saved_root_verified")
        self.assertEqual(result["verification_scope"], "selected_roots_only")
        self.assertFalse(result["recursive_verified"])
        before = self.journal.path.read_bytes()
        self.journal.verify(operation["operation_id"], reference, list(reversed(ROWS)), DESTINATION, True)
        self.assertEqual(self.journal.path.read_bytes(), before)
        with self.assertRaises(JournalError):
            self.journal.claim(operation["operation_id"])
        with self.assertRaises(JournalError):
            self.journal.block(operation["operation_id"], "SYNTHETIC downgrade")

    def test_receipt_and_verification_require_prior_claim_and_success(self):
        operation = self.prepare()
        with self.assertRaises(JournalError):
            self.receipt(operation)
        with self.assertRaises(JournalError):
            self.verify(operation)
        self.journal.claim(operation["operation_id"])
        with self.assertRaises(JournalError):
            self.verify(operation)
        self.receipt(operation, success=False)
        self.assertEqual(self.journal.get(operation["operation_id"])["state"], "needs_reconcile")
        with self.assertRaises(JournalError):
            self.verify(operation)
        with self.assertRaises(JournalError):
            Journal(self.state_dir).claim(operation["operation_id"])

    def test_ambiguous_allows_late_evidence_but_never_another_claim(self):
        operation = self.prepare()
        self.journal.claim(operation["operation_id"])
        self.journal.ambiguous(operation["operation_id"], "SYNTHETIC UI timeout")
        with self.assertRaises(JournalError):
            self.journal.claim(operation["operation_id"])
        self.receipt(operation)
        self.assertEqual(self.verify(operation)["state"], "saved_root_verified")

    def test_blocked_operation_has_no_reopening_path(self):
        operation = self.prepare()
        self.journal.block(operation["operation_id"], "SYNTHETIC platform refusal")
        for action in (lambda: self.journal.claim(operation["operation_id"]),
                       lambda: self.journal.ambiguous(operation["operation_id"], "SYNTHETIC later"),
                       lambda: self.receipt(operation)):
            with self.assertRaises(JournalError):
                action()
        self.prepare(article_id="900002", category="待分类")
        self.assertEqual(self.journal.operations()[0]["state"], "blocked")

    def test_receipt_binding_is_exact(self):
        operation = self.prepare()
        self.journal.claim(operation["operation_id"])
        for change in ({"operation_id": "synthetic-wrong"}, {"destination": TARGET},
                       {"account_ref": "synthetic-account-B"}, {"source_ids": []},
                       {"success": 1}, {"kind": "not-a-receipt"},
                       {"source_ids": [None, 1]}, {"errno": 113}, {"http_status": 403}):
            with self.assertRaises(JournalError):
                self.receipt(operation, **change)
        self.assertEqual(self.journal.operations()[0]["state"], "submission_unknown")

    def test_verify_requires_true_account_and_exact_destination(self):
        operation = self.submitted()
        for change in ({"account_matches": False}, {"account_matches": 1},
                       {"observed_destination": TARGET}, {"observed_destination": DESTINATION + "/"}):
            with self.assertRaises(JournalError):
                self.verify(operation, **change)
        self.assertEqual(self.journal.operations()[0]["state"], "submitted")

    def test_verify_rejects_missing_extra_wrong_metadata_or_nonindependent_ids(self):
        operation = self.submitted()
        invalid = [ROWS[:-1], ROWS + [ROWS[0]],
            [dict(ROWS[0], name="wrong"), ROWS[1]],
            [dict(ROWS[0], is_dir=False), ROWS[1]],
            [ROWS[0], dict(ROWS[1], size=124)],
            [ROWS[0], dict(ROWS[1], size=True)],
            [dict(ROWS[0], target_id=ROOTS[1]["source_id"]), ROWS[1]],
            [ROWS[0], dict(ROWS[1], target_id=ROWS[0]["target_id"])],
            [dict(ROWS[0], source_id="wrong"), ROWS[1]],
            [dict(ROWS[0], target_id=""), ROWS[1]]]
        for rows in invalid:
            with self.subTest(rows=rows):
                with self.assertRaises(JournalError):
                    self.verify(operation, rows=rows)
        self.assertEqual(self.journal.operations()[0]["state"], "submitted")

    def test_readback_file_must_match_arguments(self):
        operation = self.submitted()
        wrong = self.readback(operation, account_matches=False)
        with self.assertRaises(JournalError):
            self.journal.verify(operation["operation_id"], wrong, ROWS, DESTINATION, True)
        wrong = self.readback(operation, rows=[ROWS[0], dict(ROWS[1], size=124)])
        with self.assertRaises(JournalError):
            self.journal.verify(operation["operation_id"], wrong, ROWS, DESTINATION, True)

    def test_receipt_evidence_tampering_prevents_verification(self):
        operation = self.prepare()
        self.journal.claim(operation["operation_id"])
        receipt = self.receipt(operation)
        receipt.write_text("{}", encoding="utf-8")
        with self.assertRaises(JournalError):
            self.verify(operation)
        self.assertEqual(self.journal.operations()[0]["state"], "submitted")

    def test_target_evidence_tampering_prevents_claim(self):
        reference = self.target()
        operation = self.prepare()
        reference.write_text("{}", encoding="utf-8")
        with self.assertRaises(JournalError):
            self.journal.claim(operation["operation_id"])
        self.assertEqual(self.journal.operations()[0]["state"], "prepared")

    def test_secret_fields_are_not_persisted_as_evidence(self):
        operation = self.prepare()
        self.journal.claim(operation["operation_id"])
        before = self.journal.path.read_bytes()
        for field in ("Cookie", "token", "password", "dlink", "Set-Cookie", "custom_token"):
            with self.assertRaises(JournalError):
                self.receipt(operation, **{field: "SYNTHETIC_NOT_A_SECRET"})
        self.assertEqual(self.journal.path.read_bytes(), before)

    def test_missing_invalid_or_duplicate_json_evidence_is_rejected(self):
        reference = self.base / "synthetic-invalid.json"
        for content in ("not json", "[]", "{\"a\":1,\"a\":2}", "{\"a\":NaN}"):
            reference.write_text(content, encoding="utf-8")
            with self.assertRaises(JournalError):
                self.journal.set_target(TARGET, reference)
        with self.assertRaises(JournalError):
            self.journal.set_target(TARGET, self.base / "synthetic-missing.json")

    def test_outside_branch_and_local_traversal_are_rejected_without_access(self):
        with self.assertRaises(JournalError):
            Journal(BRANCH.parent / "synthetic-outside-state")
        with self.assertRaises(JournalError):
            Journal("../synthetic-outside-state")
        with self.assertRaises(JournalError):
            self.journal.set_target(TARGET, BRANCH.parent / "synthetic-outside-evidence.json")

    def test_credential_named_file_is_rejected_before_reading(self):
        path = self.base / "synthetic-credentials.json"
        # Not a credential: a deliberately invalid synthetic text, never parsed.
        path.write_text("SYNTHETIC_NOT_JSON", encoding="utf-8")
        original_read = Path.read_bytes
        def guarded_read(candidate):
            if candidate == path:
                raise AssertionError("must not read credential-named file")
            return original_read(candidate)
        with patch.object(Path, "read_bytes", guarded_read):
            with self.assertRaises(JournalError):
                self.journal.set_target(TARGET, path)

    def test_symlink_evidence_is_not_followed(self):
        source = self.evidence({"kind": "target_confirmation", "path": TARGET, "confirmed": True})
        link = self.base / "synthetic-link.json"
        try:
            link.symlink_to(source)
        except OSError:
            self.skipTest("OS does not permit synthetic symlink creation")
        with self.assertRaises(JournalError):
            self.journal.set_target(TARGET, link)

    def test_status_operations_and_get_never_write_or_take_mutation_lock(self):
        operation = self.prepare()
        before = self.journal.path.read_bytes()
        before_stat = self.journal.path.stat().st_mtime_ns
        with patch.object(module.os, "open", side_effect=AssertionError("readonly must not acquire lock")):
            self.journal.status()
            self.journal.operations()
            self.journal.get(operation["operation_id"])
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertEqual(self.journal.path.stat().st_mtime_ns, before_stat)
        self.assertFalse(self.journal.lock_path.exists())

    def test_corrupt_checkpoint_is_fail_closed(self):
        self.prepare()
        data = json.loads(self.journal.path.read_text(encoding="utf-8"))
        data["schema"] = "SYNTHETIC-invalid-schema"
        self.journal.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(JournalError):
            self.journal.status()


if __name__ == "__main__":
    unittest.main(verbosity=2)
