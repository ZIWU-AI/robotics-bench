import copy
from unittest import mock

from support import Fixture, REPO, validate
from formats import validators


class SchemaTests(Fixture):
    def test_bundled_schemas_are_valid_and_examples_pass_unchanged(self):
        self.assertEqual(set(validators()), {"common", "manifest", "attempts"})
        examples = REPO / "docs/evaluation/v0.1"
        report = validate(examples / "manifest.example.json", examples / "attempts.example.json")
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["coverage"]["planned_slots"], 6)
        self.assertEqual(report["coverage"]["recorded_attempts"], 7)
        self.assertEqual(report["coverage"]["scored_slots"], 6)
        self.assertEqual(report["stages"]["sources"]["status"], "not_requested")
        self.assertEqual(report["release_approval"], "not_evaluated")

    def test_manifest_alone_is_supported(self):
        report = self.check(with_ledger=False)
        self.assertTrue(report["valid"], report)
        self.assertNotIn("coverage", report)

    def test_every_required_manifest_field_is_enforced(self):
        original = copy.deepcopy(self.manifest)
        for field in validators()["manifest"].schema["required"]:
            with self.subTest(field=field):
                self.manifest = copy.deepcopy(original)
                del self.manifest[field]
                self.assert_rejected("schema.required")

    def test_every_required_attempt_field_is_enforced(self):
        original = copy.deepcopy(self.ledger)
        fields = validators()["attempts"].schema["properties"]["attempts"]["items"]["required"]
        for field in fields:
            with self.subTest(field=field):
                self.ledger = copy.deepcopy(original)
                del self.ledger["attempts"][0][field]
                self.assert_rejected("schema.required")

    def test_system_budget_reference_is_required(self):
        del self.manifest["systems"][0]["budget_profile_id"]
        self.assert_rejected("schema.required")

    def test_unknown_version(self):
        self.manifest["spec_version"] = "9.0.0"
        self.assert_rejected("schema.const")

    def test_unknown_properties_are_not_silently_ignored(self):
        self.manifest["sampling"]["repets_per_condition"] = 1
        self.assert_rejected("schema.additionalProperties")

    def test_nonbinary_and_boolean_rewards_fail(self):
        original = copy.deepcopy(self.ledger)
        for value in (0.5, -1, 2, True, False, "1", None):
            with self.subTest(value=value):
                self.ledger = copy.deepcopy(original)
                self.ledger["attempts"][0]["reward"] = value
                self.assert_rejected()

    def test_invalid_infrastructure_requires_null_reward_and_review(self):
        self.ledger["attempts"][5]["reward"] = 0
        self.assert_rejected()
        self.ledger["attempts"][5]["reward"] = None
        self.ledger["attempts"][5]["classification_review"] = None
        self.assert_rejected()

    def test_timestamps_need_timezone_and_valid_calendar(self):
        original = copy.deepcopy(self.manifest)
        for stamp in ("2026-12-10T09:00:00", "2026-02-30T00:00:00Z", "2026-12-10", "today"):
            with self.subTest(stamp=stamp):
                self.manifest = copy.deepcopy(original)
                self.manifest["frozen_at"] = stamp
                self.assert_rejected("schema.format")

    def test_null_cost_is_not_zero_and_needs_reason(self):
        self.ledger["attempts"][0]["usage"]["unavailable_reason"] = None
        self.assert_rejected()

    def test_measured_zero_cost_needs_dated_pricing(self):
        usage = self.ledger["attempts"][0]["usage"]
        usage["cost_usd"] = 0
        self.assert_rejected("schema.required")
        usage["pricing"] = {"as_of": "2026-12-10", "currency": "USD", "source": "https://prices.test/v1",
                            "treatment": "Measured zero-cost fixture; input/cache/reasoning included."}
        self.assertTrue(self.check()["valid"])

    def test_nonfinite_numbers_are_rejected_even_in_generation_parameters(self):
        self.manifest["systems"][0]["generation_parameters"]["temperature"] = float("nan")
        self.assert_rejected("input")
        self.manifest["systems"][0]["generation_parameters"]["temperature"] = 1e300
        self.write()
        self.manifest_path.write_text(self.manifest_path.read_text().replace("1e+300", "1e999"))
        report = validate(self.manifest_path)
        self.assertFalse(report["valid"])
        self.assertIn("nonfinite", [e["code"] for e in report["stages"]["schema"]["issues"]])

    def test_data_references_do_not_trigger_network_retrieval(self):
        self.manifest["systems"][0]["generation_parameters"]["$ref"] = "https://unreachable.test/schema"
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network access")), \
                mock.patch("socket.create_connection", side_effect=AssertionError("network access")):
            self.assertTrue(self.check()["valid"])


class ManifestConsistencyTests(Fixture):
    def test_duplicate_ids_in_each_scope(self):
        original = copy.deepcopy(self.manifest)
        for key, field in (("systems", "system_id"), ("cases", "case_id")):
            with self.subTest(scope=key):
                self.manifest = copy.deepcopy(original)
                self.manifest[key].append(copy.deepcopy(self.manifest[key][0]))
                self.assert_rejected("duplicate_id")
        self.manifest = copy.deepcopy(original)
        self.manifest["cases"][0]["conditions"].append(copy.deepcopy(self.manifest["cases"][0]["conditions"][0]))
        self.assert_rejected("duplicate_id")

    def test_duplicate_slot_id(self):
        self.manifest["sampling"]["planned_slots"][1]["slot_id"] = self.manifest["sampling"]["planned_slots"][0]["slot_id"]
        self.assert_rejected("duplicate_id")

    def test_duplicate_cell_with_distinct_slot_id(self):
        slots = self.manifest["sampling"]["planned_slots"]
        slots[1]["repeat"] = slots[0]["repeat"]
        self.assert_rejected("duplicate_cell")

    def test_missing_cartesian_slot_is_rejected(self):
        self.manifest["sampling"]["planned_slots"].pop()
        self.assert_rejected("slot_count")

    def test_declared_slot_count_cannot_disagree(self):
        self.manifest["sampling"]["slot_count"] = 600
        self.assert_rejected("slot_count")

    def test_unknown_references(self):
        original = copy.deepcopy(self.manifest)
        for field, value in (("system_id", "missing"), ("case_id", "robotics-bench/missing"),
                             ("condition_id", "missing"), ("repeat", 3)):
            with self.subTest(field=field):
                self.manifest = copy.deepcopy(original)
                self.manifest["sampling"]["planned_slots"][0][field] = value
                self.assert_rejected("reference")

    def test_unused_or_undeclared_family(self):
        self.manifest["families"].append("unused")
        self.assert_rejected("families")

    def test_mixed_track_tier_observation_and_budgets_fail(self):
        original = copy.deepcopy(self.manifest)
        variants = [("systems", "track", "fixed-policy-control"), ("systems", "tier", "gpu"),
                    ("systems", "observation_interface", "privileged-state"),
                    ("systems", "budget_profile_id", "other"), ("systems", "network_mode", "no-network"),
                    ("cases", "task_type", "offline-submission"), ("cases", "observation_interface", "sensor-only"),
                    ("cases", "budget_profile_id", "other")]
        for collection, field, value in variants:
            with self.subTest(collection=collection, field=field):
                self.manifest = copy.deepcopy(original)
                self.manifest[collection][0][field] = value
                self.assert_rejected()

    def test_gpu_resources_do_not_fit_cpu_group(self):
        self.manifest["budget_profile"]["agent_resources"]["gpus"] = 1
        self.assert_rejected("tier")

    def test_zero_shot_cannot_hide_target_training(self):
        self.manifest["budget_profile"]["adaptation"]["target_training_steps"] = 10
        self.assert_rejected("adaptation")

    def test_budgeted_adaptation_requires_all_cost_allowances(self):
        self.manifest["comparison_group"]["adaptation_mode"] = "budgeted-adaptation"
        self.assert_rejected("adaptation")
        self.manifest["budget_profile"]["adaptation"].update(
            target_data_bytes=100, training_compute_sec=10, adaptation_wall_time_sec=20, engineering_time_sec=30)
        self.assertTrue(self.check()["valid"])

    def test_held_out_requires_restricted_data_and_a_unit(self):
        self.manifest["cases"][0]["conditions"][0]["exposure"] = "held-out"
        self.assert_rejected("split")

    def test_rolling_alias_requires_window_and_provisional_group(self):
        system = self.manifest["systems"][0]
        system.update(rolling_alias=True, model_revision=None)
        self.assert_rejected("schema.required")
        system.update(api_endpoint="https://models.test/v1", execution_window={
            "start": "2026-12-10T09:00:00+08:00", "end": "2026-12-10T18:00:00+08:00"})
        self.assert_rejected("rolling_alias")
        self.manifest["comparison_group"]["provisional"] = True
        self.assertTrue(self.check()["valid"])
        system["execution_window"]["end"] = "2026-12-10T10:30:00+08:00"
        self.assert_rejected("rolling_alias")

    def test_unknown_nonexample_model_revision_fails(self):
        self.make_nonexample()
        self.manifest["systems"][0]["model_revision"] = "latest"
        self.assert_rejected("unresolved_revision")

    def test_moving_git_ref_is_not_an_immutable_revision(self):
        self.manifest["platform_commit"] = "main"
        self.assert_rejected("schema.pattern")

    def test_one_evidence_uri_cannot_have_two_declared_hashes(self):
        a, b = self.ledger["attempts"][:2]
        b["artifacts"][0]["uri"] = a["artifacts"][0]["uri"]
        b["artifacts"][0]["sha256"] = "b" * 64
        self.assert_rejected("evidence_identity")


class LedgerTests(Fixture):
    def test_manifest_byte_changes_break_binding(self):
        self.manifest["claims"].append("A changed manifest")
        self.assert_rejected("manifest_digest", bind=False)

    def test_ledger_identity_must_match_manifest(self):
        self.ledger["release_id"] = "other-release"
        self.assert_rejected("identity")

    def test_attempt_source_and_budget_must_match(self):
        original = copy.deepcopy(self.ledger)
        for key, value in (("task_commit", "b" * 40), ("platform_commit", "b" * 40),
                           ("budget_profile_id", "other")):
            with self.subTest(key=key):
                self.ledger = copy.deepcopy(original)
                self.ledger["attempts"][0][key] = value
                self.assert_rejected()

    def test_duplicate_attempt_id(self):
        self.ledger["attempts"][1]["attempt_id"] = self.ledger["attempts"][0]["attempt_id"]
        self.assert_rejected("duplicate_id")

    def test_missing_slot_is_not_silently_dropped(self):
        self.ledger["attempts"].pop(0)
        self.assert_rejected("missing_slots")

    def test_timeout_stays_scored_zero(self):
        timeout = self.ledger["attempts"][3]
        self.assertEqual((timeout["status"], timeout["reward"], timeout["reason"]), ("scored", 0, "agent_timeout"))
        timeout["reward"] = 1
        self.assert_rejected("reward")

    def test_agent_failure_cannot_become_an_infrastructure_exclusion(self):
        self.ledger["attempts"][5]["reason"] = "agent_error"
        self.assert_rejected("infrastructure")

    def test_infrastructure_reviewer_cannot_be_the_author_or_a_participant(self):
        review = self.ledger["attempts"][5]["classification_review"]
        review["reviewer"] = self.manifest["author"]
        self.assert_rejected("reviewer")
        review["reviewer"] = "participant"
        self.manifest["systems"][0]["participants"] = ["participant"]
        self.assert_rejected("reviewer")

    def test_retrying_a_scored_failure_or_success_is_rejected(self):
        original = copy.deepcopy(self.ledger)
        for parent in (0, 3):
            with self.subTest(parent=parent):
                self.ledger = copy.deepcopy(original)
                clone = copy.deepcopy(self.ledger["attempts"][parent])
                clone.update(attempt_id="extra-attempt", replaces_attempt_id=clone["attempt_id"])
                self.ledger["attempts"].append(clone)
                self.assert_rejected("replacement")

    def test_branched_retry_chain_is_rejected(self):
        self.manifest["infrastructure_policy"]["max_replacements_per_slot"] = 2
        clone = copy.deepcopy(self.ledger["attempts"][-1])
        clone["attempt_id"] = "another-child"
        self.ledger["attempts"].append(clone)
        self.assert_rejected("replacement_branch")

    def test_unknown_replacement_parent(self):
        self.ledger["attempts"][-1]["replaces_attempt_id"] = "missing"
        self.assert_rejected("replacement")

    def test_cycle_in_replacement_links(self):
        self.ledger["attempts"][5]["replaces_attempt_id"] = self.ledger["attempts"][5]["attempt_id"]
        self.assert_rejected("replacement_cycle")

    def test_replacement_cannot_change_slot(self):
        self.ledger["attempts"][-1]["slot_id"] = self.ledger["attempts"][0]["slot_id"]
        self.assert_rejected("replacement")

    def test_retry_limit_is_enforced(self):
        self.manifest["infrastructure_policy"]["max_replacements_per_slot"] = 0
        self.assert_rejected("retry_limit")

    def test_replacement_must_follow_parent_and_stay_inside_window(self):
        original = copy.deepcopy(self.ledger)
        for field, stamp in (("started_at", "2026-12-10T10:01:00+08:00"),
                             ("finished_at", "2026-12-10T19:00:00+08:00")):
            with self.subTest(field=field):
                self.ledger = copy.deepcopy(original)
                self.ledger["attempts"][-1][field] = stamp
                self.assert_rejected("replacement_time")

    def test_ledger_order_is_not_used_to_choose_the_best_result(self):
        self.ledger["attempts"].reverse()
        self.assertTrue(self.check()["valid"])

    def test_not_run_and_unresolved_infrastructure_are_visible_pilot_coverage(self):
        self.ledger["attempts"].pop()
        report = self.check()
        self.assertTrue(report["valid"])
        self.assertEqual(report["coverage"]["unresolved_slots"], 1)
        a = self.ledger["attempts"][-1]
        a.update(status="not_run", reward=None, started_at=None, finished_at=None,
                 classification_review=None, artifacts=[], reason="not-started")
        report = self.check()
        self.assertTrue(report["valid"])
        self.assertEqual(report["coverage"]["not_run_slots"], 1)

    def test_video_failure_never_changes_case_reward(self):
        self.ledger["attempts"][0]["video"] = {"status": "failed", "mode": "controller-replay", "reason": "renderer failed"}
        report = self.check()
        self.assertTrue(report["valid"])
        self.assertEqual(self.ledger["attempts"][0]["reward"], 1)

    def test_rendered_video_needs_matching_artifact(self):
        self.ledger["attempts"][0]["video"] = {"status": "rendered", "mode": "recorded-state-replay", "reason": None,
                                               "uri": "artifact:video.mp4", "sha256": "c" * 64}
        self.assert_rejected("video")


class PublicationTests(Fixture):
    def test_examples_cannot_pass_publication_prerequisites(self):
        report = self.assert_rejected("publication.example", publication=True)
        self.assertEqual(report["release_approval"], "not_evaluated")

    def test_changing_example_kind_does_not_remove_placeholder_pins(self):
        self.manifest["kind"] = self.ledger["kind"] = "benchmark-release"
        self.ledger.pop("expected_accounting")
        self.assert_rejected("unresolved_revision", publication=True)

    def test_source_and_evidence_checks_are_explicit_prerequisites(self):
        self.make_nonexample()
        report = self.assert_rejected("publication.verification", publication=True)
        self.assertEqual(report["stages"]["sources"]["status"], "not_requested")

    def test_even_verified_input_prerequisites_do_not_approve_a_release(self):
        self.make_nonexample()
        source = self.source_repository()
        directory, mapping = self.evidence()
        report = self.check(source_repo=source, evidence_root=directory, evidence_map=mapping, publication=True)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["stages"]["publication_prerequisites"]["status"], "passed")
        self.assertEqual(report["release_approval"], "not_evaluated")
        self.assertIn("independent reproduction", report["stages"]["publication_prerequisites"]["not_evaluated"])

    def test_unresolved_slot_blocks_publication(self):
        self.make_nonexample()
        self.ledger["attempts"].pop()
        self.assert_rejected("publication.coverage", publication=True)

    def test_verification_is_not_claimed_after_schema_failure(self):
        self.manifest["platform_commit"] = "not-a-pin"
        report = self.assert_rejected(source_repo=self.root, evidence_root=self.root, publication=True)
        self.assertEqual(report["stages"]["sources"]["status"], "not_checked")
        self.assertEqual(report["stages"]["evidence"]["status"], "not_checked")
