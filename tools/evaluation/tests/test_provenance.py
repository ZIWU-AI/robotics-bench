import hashlib
import json
import os
import subprocess
from unittest import mock

from support import Fixture


class SourceTests(Fixture):
    def test_resolves_commits_and_reads_metadata_without_running_case_code(self):
        repo = self.source_repository()
        report = self.check(source_repo=repo)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["stages"]["sources"]["checked"], 4)
        self.assertIn("case code behavior", report["stages"]["sources"]["not_verified"])
        self.assertEqual(report["stages"]["evidence"]["status"], "not_requested")

    def test_nonexistent_repository_fails_as_a_source_check(self):
        report = self.assert_rejected("source", source_repo=self.root / "missing")
        self.assertEqual(report["stages"]["schema"]["status"], "passed")
        self.assertEqual(report["stages"]["sources"]["status"], "failed")

    def test_syntactically_valid_but_unresolved_commit_fails(self):
        repo = self.source_repository()
        self.manifest["platform_commit"] = "b" * 40
        self.assert_rejected("source", with_ledger=False, source_repo=repo)

    def test_pinned_task_budget_name_network_and_tier_are_verified(self):
        changes = [lambda s: s.replace("timeout_sec = 300", "timeout_sec = 301"),
                   lambda s: s.replace("robotics-bench/", "other-bench/"),
                   lambda s: s.replace('network_mode = "public"', 'network_mode = "no-network"'),
                   lambda s: s.replace("gpus = 0", "gpus = 1")]
        for i, change in enumerate(changes):
            with self.subTest(change=i):
                # Use independent subdirectories because each source is an immutable fixture.
                self.root = self.root / str(i)
                self.root.mkdir()
                repo = self.source_repository(change)
                self.assert_rejected("source", source_repo=repo)

    def test_malformed_pinned_toml_is_an_error_not_a_crash(self):
        repo = self.source_repository(lambda s: s + "\nthis is not TOML\n")
        self.assert_rejected("source", source_repo=repo)

    def test_toml_boolean_cannot_masquerade_as_a_numeric_timeout(self):
        repo = self.source_repository(lambda s: s.replace("timeout_sec = 300", "timeout_sec = true"))
        self.manifest["budget_profile"]["agent_timeout_sec"] = 1
        self.assert_rejected("source", source_repo=repo)

    def test_toml_non_table_section_is_an_error_not_a_crash(self):
        repo = self.source_repository(lambda s: s.replace('[agent]\ntimeout_sec = 300\n', '')
                                      .replace('[task]', 'agent = 7\n[task]'))
        self.assert_rejected("source", source_repo=repo)

    def test_nonfinite_gpu_declaration_is_rejected(self):
        repo = self.source_repository(lambda s: s.replace("gpus = 0", "gpus = nan"))
        self.assert_rejected("source", source_repo=repo)

    def test_fractional_gpu_declaration_is_rejected(self):
        repo = self.source_repository(lambda s: s.replace("gpus = 0", "gpus = 0.5"))
        self.assert_rejected("source", source_repo=repo)

    def test_source_checks_disable_fetch_and_ambient_git_overrides(self):
        repo = self.source_repository()
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.root / "wrong-repository"),
                                         "GIT_NO_LAZY_FETCH": "0", "GIT_ALLOW_PROTOCOL": "https"}), \
                mock.patch("provenance.subprocess.run", wraps=subprocess.run) as calls:
            report = self.check(source_repo=repo)
        self.assertTrue(report["valid"], report)
        for call in calls.call_args_list:
            environment = call.kwargs["env"]
            self.assertEqual(environment["GIT_NO_LAZY_FETCH"], "1")
            self.assertEqual(environment["GIT_ALLOW_PROTOCOL"], "")
            self.assertNotIn("GIT_DIR", environment)


class EvidenceTests(Fixture):
    def test_explicit_offline_map_hashes_files_without_network(self):
        directory, mapping = self.evidence()
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network access")), \
                mock.patch("socket.create_connection", side_effect=AssertionError("network access")):
            report = self.check(evidence_root=directory, evidence_map=mapping)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["stages"]["evidence"]["status"], "passed")
        self.assertIn("contents of verifier output", report["stages"]["evidence"]["not_verified"])

    def test_remote_uri_without_map_fails_instead_of_fetching(self):
        directory, _ = self.evidence()
        self.assert_rejected("evidence", evidence_root=directory)

    def test_file_tampering_is_detected(self):
        directory, mapping = self.evidence()
        first = next(iter(json.loads(mapping.read_text()).values()))
        (directory / first).write_bytes(b"modified after capture")
        self.assert_rejected("evidence", evidence_root=directory, evidence_map=mapping)

    def test_missing_file_is_not_counted_as_verified(self):
        directory, mapping = self.evidence()
        first = next(iter(json.loads(mapping.read_text()).values()))
        (directory / first).unlink()
        report = self.assert_rejected("evidence", evidence_root=directory, evidence_map=mapping)
        self.assertEqual(report["stages"]["evidence"]["status"], "failed")

    def test_map_cannot_escape_root_or_use_an_absolute_path(self):
        directory, mapping = self.evidence()
        values = json.loads(mapping.read_text())
        uri = next(iter(values))
        outside = self.root / "outside.bin"
        outside.write_bytes(b"outside")
        for path in ("../outside.bin", str(outside), "..\\outside.bin"):
            with self.subTest(path=path):
                values[uri] = path
                mapping.write_text(json.dumps(values))
                self.assert_rejected("evidence", evidence_root=directory, evidence_map=mapping)

    def test_symlink_escape_fails_even_when_target_hash_matches(self):
        directory, mapping = self.evidence()
        values = json.loads(mapping.read_text())
        condition = self.manifest["cases"][0]["conditions"][0]
        outside = self.root / "outside.bin"
        outside.write_bytes(b"outside")
        condition["snapshot_sha256"] = hashlib.sha256(outside.read_bytes()).hexdigest()
        link = directory / values[condition["snapshot_ref"]]
        link.unlink()
        link.symlink_to(outside)
        self.assert_rejected("evidence", evidence_root=directory, evidence_map=mapping)

    def test_symlink_loop_is_reported_without_traceback(self):
        directory, mapping = self.evidence()
        values = json.loads(mapping.read_text())
        link = directory / next(iter(values.values()))
        link.unlink()
        link.symlink_to(link)
        self.assert_rejected("evidence", evidence_root=directory, evidence_map=mapping)

    def test_direct_artifact_reference_can_use_local_root(self):
        directory, mapping = self.evidence()
        values = json.loads(mapping.read_text())
        for case in self.manifest["cases"]:
            for condition in case["conditions"]:
                condition["snapshot_ref"] = "artifact:" + values[condition["snapshot_ref"]]
        for attempt in self.ledger["attempts"]:
            for artifact in attempt["artifacts"]:
                artifact["uri"] = "artifact:" + values[artifact["uri"]]
        self.assertTrue(self.check(evidence_root=directory)["valid"])

    def test_percent_encoded_traversal_is_rejected(self):
        directory, mapping = self.evidence()
        self.manifest["cases"][0]["conditions"][0]["snapshot_ref"] = "artifact:%2e%2e/outside.bin"
        self.assert_rejected("evidence", evidence_root=directory, evidence_map=mapping)

    def test_bad_evidence_map_is_an_input_error(self):
        directory, mapping = self.evidence()
        mapping.write_text(json.dumps({"https://evidence.test/file": {"path": "objects/0.bin"}}))
        self.assert_rejected("input", evidence_root=directory, evidence_map=mapping)

    def test_evidence_map_requires_an_explicit_root(self):
        _, mapping = self.evidence()
        self.assert_rejected("input", evidence_map=mapping)
