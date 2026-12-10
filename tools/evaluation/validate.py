#!/usr/bin/env python3
"""Validate evaluation v0.1 manifests and attempt ledgers without running tasks."""
from collections import Counter, defaultdict
from datetime import datetime
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from formats import FORMATS, InputError, VERSION, read_json, schema_issues
from provenance import artifact_references, verify_evidence, verify_sources


STAGES = ("inputs", "schema", "consistency", "sources", "evidence", "publication_prerequisites")
SCORED_REASONS = {"success", "task_failure", "agent_timeout", "agent_error", "policy_abort", "integrity_failure"}
UNRESOLVED = {"unknown", "unresolved", "unassigned", "tbd", "todo", "pending", "main", "master", "head",
              "latest", "rolling", "not-implemented"}


def issue(issues, code, path, message):
    issues.append({"code": code, "path": path, "message": message})


def moment(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def indexed(items, key, path, issues):
    result = {}
    for i, item in enumerate(items):
        value = item[key]
        if value in result:
            issue(issues, "duplicate_id", f"{path}/{i}/{key}", "ID must be unique in this scope")
        result[value] = item
    return result


def walk(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from walk(item, path + "/" + key)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from walk(item, path + "/" + str(i))
    else:
        yield path, value


def placeholder(value):
    if not isinstance(value, str):
        return False
    lower = value.lower()
    return (lower in UNRESOLVED or bool(re.fullmatch(r"0{40}|0{64}", value))
            or "@sha256:" + "0" * 64 in value or lower.startswith(("example:", "example-", "synthetic-"))
            or "example.invalid" in lower or "/not-implemented" in lower
            or "/not-performed" in lower or "/not-provisioned" in lower)


def manifest_consistency(manifest, issues):
    group, budget = manifest["comparison_group"], manifest["budget_profile"]
    systems = indexed(manifest["systems"], "system_id", "manifest/systems", issues)
    cases = indexed(manifest["cases"], "case_id", "manifest/cases", issues)
    slots = indexed(manifest["sampling"]["planned_slots"], "slot_id", "manifest/sampling/planned_slots", issues)
    repeats = int(manifest["sampling"]["repeats_per_condition"])
    conditions = {}
    if manifest["author"] == manifest["reviewer"]:
        issue(issues, "reviewer", "manifest/reviewer", "release reviewer must differ from its author")
    if group["budget_profile_id"] != budget["id"]:
        issue(issues, "budget", "manifest/comparison_group/budget_profile_id", "unknown budget profile")
    if (budget["agent_resources"]["gpus"] > 0) != (group["tier"] == "gpu"):
        issue(issues, "tier", "manifest/budget_profile/agent_resources/gpus", "GPU resources conflict with the comparison tier")
    if moment(manifest["infrastructure_policy"]["window_end"]) < moment(manifest["frozen_at"]):
        issue(issues, "time", "manifest/infrastructure_policy/window_end", "replacement window ends before the manifest freezes")

    adaptation = budget["adaptation"]
    if group["adaptation_mode"] == "zero-shot":
        for key in ("target_task_demonstrations", "target_training_steps", "target_data_bytes", "training_compute_sec"):
            if adaptation.get(key, 0) != 0:
                issue(issues, "adaptation", "manifest/budget_profile/adaptation/" + key, "zero-shot cannot include target-task training data or updates")
    else:
        for key in ("target_data_bytes", "training_compute_sec", "adaptation_wall_time_sec", "engineering_time_sec"):
            if key not in adaptation:
                issue(issues, "adaptation", "manifest/budget_profile/adaptation/" + key, "budgeted adaptation must quantify this allowance")

    for i, system in enumerate(manifest["systems"]):
        path = f"manifest/systems/{i}"
        if system["budget_profile_id"] != budget["id"]:
            issue(issues, "budget", path + "/budget_profile_id", "system budget differs from its comparison group")
        for field in ("track", "tier", "observation_interface", "adaptation_mode"):
            if field in system and system[field] != group[field]:
                issue(issues, "comparison_group", path + "/" + field, "system configuration conflicts with its comparison group")
        if "network_mode" in system and system["network_mode"] != budget["network_mode"]:
            issue(issues, "budget", path + "/network_mode", "system network differs from its budget profile")
        if system["rolling_alias"]:
            window = system["execution_window"]
            if moment(window["start"]) > moment(window["end"]) or moment(window["start"]) < moment(manifest["frozen_at"]):
                issue(issues, "time", path + "/execution_window", "rolling-alias window must be ordered and follow the manifest freeze")
            if not group.get("provisional", False):
                issue(issues, "rolling_alias", "manifest/comparison_group/provisional", "rolling-alias comparisons must be labelled provisional")

    used_families = set()
    for i, case in enumerate(manifest["cases"]):
        path = f"manifest/cases/{i}"
        used_families.add(case["family_id"])
        conditions[case["case_id"]] = indexed(case["conditions"], "condition_id", path + "/conditions", issues)
        expected_type = "offline-submission" if group["track"] == "agent-offline-submission" else "online-control"
        if case["task_type"] != expected_type:
            issue(issues, "track", path + "/task_type", "case type conflicts with its comparison track")
        for field in ("tier", "observation_interface", "budget_profile_id"):
            if field in case and case[field] != group[field]:
                issue(issues, "comparison_group", path + "/" + field, "case configuration conflicts with its comparison group")
        for j, condition in enumerate(case["conditions"]):
            cpath = path + f"/conditions/{j}"
            if condition.get("split", group["split"]) != group["split"]:
                issue(issues, "split", cpath + "/split", "conditions from different splits cannot share this group")
            if condition["exposure"] == "held-out" and (condition["visibility"] != "restricted" or not condition["held_out_unit"]):
                issue(issues, "split", cpath, "held-out exposure requires a restricted condition and declared held-out unit")
    if used_families != set(manifest["families"]):
        issue(issues, "families", "manifest/families", "declared families must exactly match those used by cases")

    expected_count = len(systems) * sum(len(cs) for cs in conditions.values()) * repeats
    sampling = manifest["sampling"]
    if len(sampling["planned_slots"]) != expected_count or sampling.get("slot_count", expected_count) != expected_count:
        issue(issues, "slot_count", "manifest/sampling", "schedule must contain the full systems/cases/conditions/repeats product")
    cells = set()
    for i, slot in enumerate(sampling["planned_slots"]):
        path = f"manifest/sampling/planned_slots/{i}"
        if slot["system_id"] not in systems or slot["case_id"] not in cases:
            issue(issues, "reference", path, "slot references an unknown system or case")
            continue
        if slot["condition_id"] not in conditions[slot["case_id"]] or not 1 <= slot["repeat"] <= repeats:
            issue(issues, "reference", path, "slot references an unknown condition or repeat")
        cell = (slot["system_id"], slot["case_id"], slot["condition_id"], slot["repeat"])
        if cell in cells:
            issue(issues, "duplicate_cell", path, "scheduled cell occurs more than once")
        cells.add(cell)

    if manifest["kind"] != "synthetic-example":
        for path, value in walk(manifest, "manifest"):
            key = path.rsplit("/", 1)[-1]
            if (key.endswith(("_commit", "_sha256")) or key in ("revision", "model_revision", "version", "container", "runtime_container")) and placeholder(value):
                issue(issues, "unresolved_revision", path, "non-example identities must be pinned, not placeholders or rolling labels")
    return systems, cases, slots


def ledger_consistency(manifest, raw_manifest, ledger, systems, cases, slots, issues):
    for field in ("release_id", "spec_version", "kind"):
        if ledger[field] != manifest[field]:
            issue(issues, "identity", "attempts/" + field, "ledger identity differs from its manifest")
    if ledger["manifest_sha256"] != hashlib.sha256(raw_manifest).hexdigest():
        issue(issues, "manifest_digest", "attempts/manifest_sha256", "digest does not match the exact manifest bytes")
    if ledger["kind"] != "synthetic-example" and "expected_accounting" in ledger:
        issue(issues, "fixture_annotation", "attempts/expected_accounting", "fixture expectations cannot serve as release results")
    records = indexed(ledger["attempts"], "attempt_id", "attempts/attempts", issues)
    by_slot, children = defaultdict(list), defaultdict(list)
    for i, attempt in enumerate(ledger["attempts"]):
        path = f"attempts/attempts/{i}"
        slot = slots.get(attempt["slot_id"])
        if slot is None:
            issue(issues, "reference", path + "/slot_id", "attempt references an unknown slot")
            continue
        by_slot[attempt["slot_id"]].append(attempt)
        for field in ("system_id", "case_id", "condition_id", "repeat"):
            if attempt[field] != slot[field]:
                issue(issues, "identity", path + "/" + field, "attempt identity differs from its scheduled slot")
        # Refer to the scheduled cell, never trust an unrecognized attempt identity.
        case, system = cases.get(slot["case_id"]), systems.get(slot["system_id"])
        if case is None or system is None:
            continue
        if attempt["task_commit"] != case["source_commit"] or attempt["platform_commit"] != manifest["platform_commit"]:
            issue(issues, "source_identity", path, "attempt source revisions differ from the frozen manifest")
        if attempt.get("budget_profile_id", manifest["budget_profile"]["id"]) != manifest["budget_profile"]["id"]:
            issue(issues, "budget", path + "/budget_profile_id", "attempt uses a different budget")
        if attempt.get("runtime_container", case["runtime_container"]) != case["runtime_container"]:
            issue(issues, "runtime_identity", path + "/runtime_container", "attempt runtime differs from its case")
        if attempt["started_at"] is not None:
            start, end = moment(attempt["started_at"]), moment(attempt["finished_at"])
            if start < moment(manifest["frozen_at"]) or end < start:
                issue(issues, "time", path, "attempt timestamps must follow the freeze and be ordered")
            if system["rolling_alias"]:
                window = system["execution_window"]
                if start < moment(window["start"]) or end > moment(window["end"]):
                    issue(issues, "rolling_alias", path, "attempt is outside its declared rolling-alias window")
        if attempt["status"] == "scored":
            if (attempt["reason"] == "success") != (attempt["reward"] == 1):
                issue(issues, "reward", path, "success requires reward 1; other scored reasons require reward 0")
            if not any(a["role"] == "verifier-output" for a in attempt["artifacts"]):
                issue(issues, "scoring_evidence", path + "/artifacts", "scored attempts need a verifier-output reference")
        elif attempt["status"] == "invalid_infrastructure":
            review = attempt["classification_review"]
            if attempt["reason"] in SCORED_REASONS:
                issue(issues, "infrastructure", path + "/reason", "policy outcomes cannot be excluded as infrastructure")
            if review["reviewer"] in [manifest["author"], *system.get("participants", [])]:
                issue(issues, "reviewer", path + "/classification_review/reviewer", "infrastructure reviewer must be independent of author and declared participants")
        video = attempt["video"]
        if video["status"] == "rendered" and not any(a["uri"] == video["uri"] and a["sha256"] == video["sha256"]
                                                    and a["role"] == "video" for a in attempt["artifacts"]):
            issue(issues, "video", path + "/video", "rendered video must match a declared video artifact")
        parent_id = attempt["replaces_attempt_id"]
        if parent_id is not None:
            children[parent_id].append(attempt["attempt_id"])
            parent = records.get(parent_id)
            if parent is None:
                issue(issues, "replacement", path, "replacement references an unknown attempt")
            elif parent["status"] != "invalid_infrastructure" or parent["slot_id"] != attempt["slot_id"]:
                issue(issues, "replacement", path, "only an infrastructure-invalid attempt in the same slot may be replaced")
            elif (attempt["started_at"] is None or moment(attempt["started_at"]) < moment(parent["finished_at"])
                  or moment(attempt["finished_at"]) > moment(manifest["infrastructure_policy"]["window_end"])):
                issue(issues, "replacement_time", path, "replacement must follow its parent and finish inside the allowed window")
    for parent_id, successors in children.items():
        if len(successors) > 1:
            issue(issues, "replacement_branch", "attempts", "replacement chains cannot fork")
    for slot_id, slot_records in by_slot.items():
        roots = [a for a in slot_records if a["replaces_attempt_id"] is None]
        if len(roots) != 1:
            issue(issues, "attempt_root", "attempts", "each slot must have one original attempt, including a not-run record")
        if len(slot_records) > 1 + manifest["infrastructure_policy"]["max_replacements_per_slot"]:
            issue(issues, "retry_limit", "attempts", "slot exceeds its frozen infrastructure replacement allowance")
        if sum(a["status"] == "scored" for a in slot_records) > 1:
            issue(issues, "multiple_scores", "attempts", "a slot cannot have multiple scored results")
    # Follow every parent link: detect cycles even if the file order changes.
    completed = set()
    for record_id in records:
        seen, cursor = set(), record_id
        while cursor in records and cursor not in completed:
            if cursor in seen:
                issue(issues, "replacement_cycle", "attempts", "replacement links contain a cycle")
                break
            seen.add(cursor)
            cursor = records[cursor]["replaces_attempt_id"]
        completed.update(seen)
    missing = len(set(slots) - set(by_slot))
    if missing:
        issue(issues, "missing_slots", "attempts", f"{missing} scheduled slots have no ledger record; use explicit not_run records")
    counts = Counter(a["status"] for a in ledger["attempts"])
    scored_slots = sum(any(a["status"] == "scored" for a in rs) for rs in by_slot.values())
    return {"planned_slots": len(slots), "recorded_attempts": len(ledger["attempts"]), "scored_slots": scored_slots,
            "infrastructure_invalid_attempts": counts["invalid_infrastructure"],
            "replacement_attempts": sum(a["replaces_attempt_id"] is not None for a in ledger["attempts"]),
            "not_run_slots": sum(any(a["status"] == "not_run" for a in rs) for rs in by_slot.values()),
            "unresolved_slots": len(slots) - scored_slots}


def publication_checks(manifest, ledger, result, issues):
    """Machine-checkable EVAL-02 prerequisites, never a release-approval decision."""
    if manifest["kind"] != "benchmark-release":
        issue(issues, "publication.example", "manifest/kind", "synthetic examples cannot pass publication prerequisites")
    for name, document in (("manifest", manifest), ("attempts", ledger)):
        if document is not None:
            for path, value in walk(document, name):
                if placeholder(value):
                    issue(issues, "publication.placeholder", path, "unresolved or example identity/reference must be replaced")
    if ledger is None or result.get("coverage", {}).get("unresolved_slots", 1):
        issue(issues, "publication.coverage", "attempts", "publication prerequisites require a complete scored ledger")
    if manifest["evidence_policy"]["status"] != "active":
        issue(issues, "publication.archive", "manifest/evidence_policy/status", "archive policy must be active")
    for stage in ("sources", "evidence"):
        if result["stages"][stage]["status"] != "passed":
            issue(issues, "publication.verification", stage, "explicit local source and evidence checks must pass")


def validate(manifest_path, attempts_path=None, source_repo=None, evidence_root=None, evidence_map=None, publication=False):
    requested = {"inputs", "schema", "consistency"}
    requested.update(name for name, value in (("sources", source_repo), ("evidence", evidence_root),
                                              ("publication_prerequisites", publication)) if value)
    result = {"spec_version": VERSION, "valid": False, "release_approval": "not_evaluated",
              "stages": {name: {"status": "not_checked" if name in requested else "not_requested", "issues": []}
                         for name in STAGES}}
    stages = result["stages"]

    def finish(name, problems, **extra):
        stages[name] = {"status": "failed" if problems else "passed", "issues": problems, **extra}

    try:
        manifest, raw_manifest = read_json(manifest_path)
        ledger = read_json(attempts_path)[0] if attempts_path is not None else None
        mapping = read_json(evidence_map)[0] if evidence_map is not None else None
        if evidence_map is not None and evidence_root is None:
            raise InputError("--evidence-map requires --evidence-root")
        if mapping is not None and (not isinstance(mapping, dict) or any(
                not isinstance(k, str) or not FORMATS.conforms(k, "uri") or not isinstance(v, str) or not v.strip()
                for k, v in mapping.items())):
            raise InputError("evidence map must be an object mapping absolute URI strings to relative local paths")
    except InputError as exc:
        finish("inputs", [{"code": "input", "path": "inputs", "message": str(exc)}])
        return result
    finish("inputs", [])
    errors = schema_issues("manifest", manifest, "manifest")
    if ledger is not None:
        errors += schema_issues("attempts", ledger, "attempts")
    finish("schema", errors)
    if errors:
        return result
    errors = []
    systems, cases, slots = manifest_consistency(manifest, errors)
    if ledger is not None:
        result["coverage"] = ledger_consistency(manifest, raw_manifest, ledger, systems, cases, slots, errors)
    references = {}
    for uri, digest, path in artifact_references(manifest, ledger):
        if uri in references and references[uri] != digest:
            issue(errors, "evidence_identity", path, "one evidence URI cannot declare conflicting digests")
        references[uri] = digest
    finish("consistency", errors)
    if errors:
        return result
    if source_repo is not None:
        stages["sources"] = verify_sources(manifest, source_repo)
    if evidence_root is not None:
        stages["evidence"] = verify_evidence(manifest, ledger, evidence_root, mapping)
    if publication:
        errors = []
        publication_checks(manifest, ledger, result, errors)
        finish("publication_prerequisites", errors,
               scope=["EVAL-02 data, accounting and local-verification prerequisites only"],
               not_evaluated=["statistical results", "split/claim validity", "calibration authenticity",
                              "independent reproduction", "retention/disclosure review", "release approval"])
    result["valid"] = all(s["status"] != "failed" for s in stages.values())
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--attempts", type=Path, help="Optional attempt ledger bound to the exact manifest bytes")
    parser.add_argument("--source-repo", type=Path, help="Resolve local Git pins and inspect task.toml; never fetch or execute code")
    parser.add_argument("--evidence-root", type=Path, help="Hash declared files beneath this local root")
    parser.add_argument("--evidence-map", type=Path, help="Offline URI-to-relative-path JSON map for staged evidence")
    parser.add_argument("--publication", action="store_true", help="Check EVAL-02 publication prerequisites, not release approval")
    parser.add_argument("--json", action="store_true", help="Emit one structured report on stdout")
    args = parser.parse_args(argv)
    report = validate(args.manifest, args.attempts, args.source_repo, args.evidence_root, args.evidence_map, args.publication)
    if args.json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        for name, stage in report["stages"].items():
            print(name + ": " + stage["status"])
            for error in stage["issues"][:100]:
                print("  " + error["path"] + " [" + error["code"] + "]: " + error["message"])
            if len(stage["issues"]) > 100:
                print("  further issues omitted; use --json for the full report")
        print("release_approval: not_evaluated")
    return 2 if report["stages"]["inputs"]["status"] == "failed" else (0 if report["valid"] else 1)


if __name__ == "__main__":
    sys.exit(main())
