# Copyright 2026 Alibaba Group Holding Ltd.
# SPDX-License-Identifier: Apache-2.0
"""0.1.2: version rewriting, read-only recovery and optional pipeline behavior."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml
from nacos_registry import package
from nacos_registry.errors import PluginError
from nacos_registry.store import Store
from nacos_registry.verification import compare_upload
from nacos_qoder.service import Service
from test_upload_conflicts import ReadingRegistry


def content(version="1.0.0", nested=True):
    field = f'metadata:\n  version: "{version}"\n  owner: team' if nested else f'version: "{version}"'
    return {"SKILL.md": f"---\nname: sample-skill\ndescription: Synthetic sample.\n{field}\n---\n\nOriginal body.\n".encode(),
            "guide.txt": b"Original attachment"}


def change_metadata(files, change):
    meta = package.metadata(files["SKILL.md"])
    change(meta)
    body = files["SKILL.md"].decode().split("---", 2)[2]
    files["SKILL.md"] = ("---\n" + yaml.safe_dump(meta, sort_keys=False) + "---" + body).encode()


class VersioningRegistry(ReadingRegistry):
    def __init__(self):
        super().__init__()
        self.content = content()
        self.meta.update(editingVersion=None, labels={"latest": "1.0.0"})
        self.meta["versions"][0]["status"] = "online"
        self.contents = {"1.0.0": copy.deepcopy(self.content)}
        self.lose_response = False
        self.change = lambda files: None
        self.review = None
        self.lifecycle_status = "online"

    def draft_zip(self, name, version):
        self.reads += 1
        return package.pack(self.contents[version])

    def upload(self, data, action, version, message):
        self.writes.append(("upload", action, version))
        files = package.unpack(data)
        def rewrite(meta):
            if isinstance(meta.get("metadata"), dict) and "version" in meta["metadata"]:
                meta["metadata"]["version"] = version
            else:
                meta["version"] = version
        change_metadata(files, rewrite)
        self.change(files)
        self.content = files
        self.contents[version] = files
        self.meta["editingVersion"] = version
        self.meta["versions"].append({"version": version, "status": "draft"})
        if self.lose_response:
            raise PluginError("result_unknown", "Synthetic lost response")
        return name_from(files)

    def lifecycle(self, name, version, action):
        self.writes.append((action, version))
        selected = next(x for x in self.meta["versions"] if x["version"] == version)
        selected.update(status=self.lifecycle_status, publishPipelineInfo=self.review)
        self.meta["editingVersion"] = None

    def download(self, name, version=None, label=None):
        return version, "synthetic", self.draft_zip(name, version)


def name_from(files):
    return package.metadata(files["SKILL.md"])["name"]


class UploadVerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "skills/sample-skill"
        self.source.mkdir(parents=True)
        self.remote = VersioningRegistry()
        self.write_content(self.remote.content)
        self.service = Service(Store(self.root / "state"), lambda *_: self.remote)
        profile = {"id": "test", "identityId": "test-user", "namespaceId": "test",
                   "clientUrl": "https://registry.example.org/nacos", "adminUrl": "https://registry.example.org/nacos",
                   "allowedOperations": ["read", "develop", "publish"],
                   "scanRoots": [str(self.source.parent)], "installRoots": []}
        self.call("configure", profile=profile, expectedRevision=self.call("status")["configurationRevision"])

    def call(self, method, **arguments):
        return self.service.invoke(method, arguments)

    def write_content(self, files):
        for name, data in files.items():
            (self.source / name).write_bytes(data)

    def plan(self):
        scan = self.call("scan")
        return self.call("upload_plan", scanId=scan["id"], candidateId=scan["items"][0]["id"], bindExisting=True)

    def test_nested_version_rewrite_completes_upload_and_exact_binding(self):
        result = self.call("apply", planId=self.plan()["id"])
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["result"]["version"], "1.0.1")
        self.assertEqual(result["verification"]["normalizedVersionFields"], ["metadata.version"])
        self.assertEqual(len(self.remote.writes), 1)
        self.assertEqual(self.call("status")["bindings"][0]["remoteVersion"], "1.0.1")

    def test_top_level_and_added_versions_are_expected_rewrites(self):
        for files in (content(nested=False), {"SKILL.md": b"---\nname: sample-skill\ndescription: Synthetic sample.\n---\nBody"}):
            with self.subTest(files=list(files)):
                remote = copy.deepcopy(files)
                change_metadata(remote, lambda meta: meta.update(version="1.0.1"))
                self.assertTrue(compare_upload(files, remote, "1.0.1")["matches"])
                self.assertFalse(compare_upload(files, remote, "2.0.0")["matches"])

    def test_real_changes_remain_unknown_with_readable_content_free_differences(self):
        changes = {
            "body": lambda f: f.update({"SKILL.md": f["SKILL.md"] + b"PRIVATE_SENTINEL"}),
            "indent": lambda f: f.update({"SKILL.md": f["SKILL.md"].replace(b"Original body", b"    Original body")}),
            "metadata": lambda f: change_metadata(f, lambda m: m["metadata"].update(owner="PRIVATE_SENTINEL")),
            "attachment": lambda f: f.update({"guide.txt": b"PRIVATE_SENTINEL"}),
            "added": lambda f: f.update({"extra.txt": b"PRIVATE_SENTINEL"}),
            "removed": lambda f: f.pop("guide.txt"),
            "wrong_version": lambda f: change_metadata(f, lambda m: m["metadata"].update(version="8.0.0")),
            "removed_version": lambda f: change_metadata(f, lambda m: m["metadata"].pop("version")),
        }
        initial = copy.deepcopy(self.remote.meta)
        for reason, change in changes.items():
            with self.subTest(reason=reason):
                self.remote.meta = copy.deepcopy(initial)
                self.remote.change = change
                plan = self.plan()
                result = self.call("apply", planId=plan["id"])
                self.assertEqual(result["status"], "result_unknown", result)
                self.assertFalse(result["verification"]["matches"])
                self.assertNotIn("PRIVATE_SENTINEL", json.dumps(result))
                writes = len(self.remote.writes)
                with self.assertRaises(PluginError): self.call("apply", planId=plan["id"])
                with self.assertRaises(PluginError): self.call("reconcile", operationId=result["id"])
                saved = self.call("inspect_operation", operationId=result["id"])
                self.assertEqual(saved["verification"]["version"], "1.0.1")
                self.assertEqual(saved["status"], "result_unknown")
                self.assertEqual(len(self.remote.writes), writes)

    def test_recovery_uses_original_version_after_restart_even_with_a_new_draft(self):
        self.remote.lose_response = True
        plan = self.plan()
        unknown = self.call("apply", planId=plan["id"])
        self.assertEqual(unknown["status"], "result_unknown")
        self.remote.meta["versions"][-1]["status"] = "online"
        self.remote.meta["editingVersion"] = "2.0.0"
        self.remote.meta["versions"].append({"version": "2.0.0", "status": "draft"})
        self.remote.contents["2.0.0"] = content("2.0.0")
        self.service = Service(Store(self.root / "state"), lambda *_: self.remote)
        recovered = self.call("reconcile", operationId=unknown["id"])
        self.assertEqual(recovered["status"], "completed", recovered)
        self.assertEqual(recovered["result"]["version"], "1.0.1")
        self.assertEqual(recovered["result"]["status"], "online")
        self.assertNotIn("error", recovered)
        self.assertEqual(len(self.remote.writes), 1)
        self.assertEqual(self.call("status")["unfinishedOperations"], [])

    def test_legacy_unknown_operation_recovers_without_expected_version_field(self):
        self.remote.lose_response = True
        unknown = self.call("apply", planId=self.plan()["id"])
        with self.service.store.locked():
            self.service.data["operations"][unknown["id"]].pop("expectedVersion")
            self.service.data["plans"][unknown["planId"]].pop("bindingBaseline")
            self.service.store.save()
        self.remote.meta["editingVersion"] = None
        recovered = self.call("reconcile", operationId=unknown["id"])
        self.assertEqual(recovered["result"]["version"], "1.0.1")

    def test_missing_original_version_does_not_fall_back_to_current_draft(self):
        self.remote.lose_response = True
        unknown = self.call("apply", planId=self.plan()["id"])
        self.remote.meta["versions"] = [{"version": "2.0.0", "status": "draft"}]
        self.remote.meta["editingVersion"] = "2.0.0"
        self.remote.contents["2.0.0"] = content("2.0.0")
        with self.assertRaises(PluginError): self.call("reconcile", operationId=unknown["id"])
        self.assertEqual(len(self.remote.writes), 1)

    def test_difference_summary_is_bounded_and_preserves_counts(self):
        local = content(); remote = copy.deepcopy(local)
        for n in range(35): remote[f"extra-{n}.txt"] = b"PRIVATE_SENTINEL"
        change_metadata(remote, lambda m: m.update({f"field{n}": "PRIVATE_SENTINEL" for n in range(25)}))
        result = compare_upload(local, remote, "1.0.0")
        self.assertEqual(result["fileCounts"]["added"], 35)
        self.assertEqual(len(result["files"]["added"]), 20)
        self.assertEqual(result["metadataFieldCount"], 25)
        self.assertTrue(result["truncated"])
        self.assertNotIn("PRIVATE_SENTINEL", json.dumps(result))

    def test_optional_pipeline_reports_actual_review_evidence(self):
        uploaded = self.call("apply", planId=self.plan()["id"])
        initial = copy.deepcopy(self.remote.meta)
        for status, review, expected in [
            ("online", None, "online_without_review_record"),
            ("reviewing", {"status": "IN_PROGRESS"}, "review_pending"),
            ("reviewed", {"status": "APPROVED"}, "review_approved"),
            ("reviewed", {"status": "REJECTED"}, "review_rejected"),
            ("online", {"status": "FAILED"}, "review_failed"),
        ]:
            with self.subTest(expected=expected):
                self.remote.meta = copy.deepcopy(initial)
                self.remote.lifecycle_status = status
                self.remote.review = review
                plan = self.call("publish_plan", name="sample-skill", version="1.0.1", action="submit")
                self.assertEqual(plan["publicationFlow"]["withoutPipeline"], "direct_publish")
                result = self.call("apply", planId=plan["id"])
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(result["result"]["publicationPath"], expected)
                self.assertEqual(result["result"]["needsAttention"], expected in ("review_rejected", "review_failed"))
                inspected = self.call("skill_status", name="sample-skill", version="1.0.1")
                self.assertEqual(inspected["publicationPath"], expected)
                if review and review["status"] in ("FAILED", "REJECTED"):
                    with self.assertRaises(PluginError):
                        self.call("publish_plan", name="sample-skill", version="1.0.1", action="publish")

    def test_old_recovery_preserves_a_newer_binding(self):
        self.remote.lose_response = True
        plan = self.plan()
        unknown = self.call("apply", planId=plan["id"])
        newer = {"remoteVersion": "2.0.0", "localHashes": {"SKILL.md": "newer"}}
        with self.service.store.locked():
            self.service.data["bindings"][plan["bindingId"]] = copy.deepcopy(newer)
            self.service.store.save()
        recovered = self.call("reconcile", operationId=unknown["id"])
        self.assertEqual(recovered["status"], "completed")
        self.assertFalse(recovered["bindingUpdated"])
        self.assertEqual(self.service.data["bindings"][plan["bindingId"]], newer)

    def test_connection_diagnostics_preserve_categories_and_do_not_retry_or_change_url(self):
        original = copy.deepcopy(self.call("status")["profile"])
        for kind, message in [("not_found", "Context Path"), ("connection", "network"),
                              ("authentication", "credentials"), ("permission", "permissions")]:
            with self.subTest(kind=kind), patch.object(self.remote, "search", create=True, side_effect=PluginError(kind, "generic", httpStatus=404 if kind == "not_found" else 403)) as search:
                with self.assertRaises(PluginError) as caught:
                    self.call("diagnose")
                self.assertEqual(caught.exception.kind, kind)
                self.assertIn(message, caught.exception.message)
                search.assert_called_once()
                self.assertEqual(self.call("status")["profile"], original)
