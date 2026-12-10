"""Isolated fixtures; all identities and evidence here are test data, not a release."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[1]
sys.path.insert(0, str(TOOLS))
from validate import validate  # noqa: E402


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        examples = REPO / "docs/evaluation/v0.1"
        self.manifest = json.loads((examples / "manifest.example.json").read_text())
        self.ledger = json.loads((examples / "attempts.example.json").read_text())
        self.manifest_path = self.root / "manifest.json"
        self.ledger_path = self.root / "attempts.json"

    def write(self, bind=True):
        self.manifest_path.write_text(json.dumps(self.manifest, indent=2) + "\n")
        if bind:
            self.ledger["manifest_sha256"] = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        self.ledger_path.write_text(json.dumps(self.ledger, indent=2) + "\n")

    def check(self, with_ledger=True, bind=True, **kwargs):
        self.write(bind)
        return validate(self.manifest_path, self.ledger_path if with_ledger else None, **kwargs)

    def assert_rejected(self, code=None, **kwargs):
        report = self.check(**kwargs)
        self.assertFalse(report["valid"], report)
        if code:
            self.assertIn(code, [e["code"] for s in report["stages"].values() for e in s["issues"]], report)
        return report

    def make_nonexample(self):
        # Distinct names plus non-placeholder pins: this is still only a unit-test fixture.
        def replace(data):
            text = json.dumps(data).replace("synthetic-", "fixture-").replace("example-", "fixture-")
            text = text.replace("example://", "https://artifacts.test/")
            text = text.replace("example.invalid", "registry.test")
            text = text.replace("not-implemented", "implementation-v1").replace("not-performed", "reviewed")
            text = text.replace("not-provisioned", "provisioned")
            text = text.replace("0" * 64, hashlib.sha256(b"fixture bytes").hexdigest()).replace("0" * 40, "a" * 40)
            return json.loads(text)
        self.manifest, self.ledger = replace(self.manifest), replace(self.ledger)
        self.manifest["kind"] = self.ledger["kind"] = "benchmark-release"
        self.manifest["evidence_policy"].update(status="active", custodian="fixture-custodian")
        self.ledger.pop("expected_accounting", None)

    def source_repository(self, overrides=None):
        repository = self.root / "source"
        repository.mkdir()
        subprocess.run(["git", "init", "--quiet", "--template=", str(repository)], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for case in self.manifest["cases"]:
            slug = case["case_id"].split("/", 1)[1]
            folder = repository / "tasks" / slug
            folder.mkdir(parents=True)
            content = ('[task]\nname = "' + case["case_id"] + '"\n'
                       '[agent]\ntimeout_sec = 300\n'
                       '[environment]\nnetwork_mode = "public"\ngpus = 0\n')
            if overrides:
                content = overrides(content)
            (folder / "task.toml").write_text(content)
            # A source check must not run this file.
            (folder / "do-not-run.py").write_text("raise RuntimeError('case code was executed')\n")
        def git(*args):
            return subprocess.run(["git", "-C", str(repository), "-c", "user.name=Evaluation Fixture",
                                   "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                                   "-c", "core.hooksPath=/dev/null", *args], check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()
        git("add", "tasks")
        git("commit", "-qm", "Fixture source")
        commit = git("rev-parse", "HEAD")
        self.manifest["platform_commit"] = commit
        for system in self.manifest["systems"]:
            system["agent"]["revision"] = commit
        for case in self.manifest["cases"]:
            case["source_commit"] = commit
        for attempt in self.ledger["attempts"]:
            attempt["platform_commit"] = attempt["task_commit"] = commit
        return repository

    def evidence(self):
        directory = self.root / "evidence"
        directory.mkdir()
        mapping, hashes = {}, {}
        def artifact(uri):
            if uri not in mapping:
                path = "objects/" + str(len(mapping)) + ".bin"
                file = directory / path
                file.parent.mkdir(exist_ok=True)
                file.write_bytes(("unit-test evidence: " + uri).encode())
                mapping[uri] = path
                hashes[uri] = hashlib.sha256(file.read_bytes()).hexdigest()
            return hashes[uri]
        for case in self.manifest["cases"]:
            for condition in case["conditions"]:
                condition["snapshot_sha256"] = artifact(condition["snapshot_ref"])
        for attempt in self.ledger["attempts"]:
            for item in attempt["artifacts"]:
                item["sha256"] = artifact(item["uri"])
        map_path = self.root / "evidence-map.json"
        map_path.write_text(json.dumps(mapping))
        return directory, map_path
