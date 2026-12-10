import json
import subprocess
import sys

from support import Fixture, TOOLS


class CliTests(Fixture):
    def cli(self, *args):
        return subprocess.run([sys.executable, str(TOOLS / "validate.py"), str(self.manifest_path), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)

    def test_json_success_and_exit_status(self):
        self.write()
        result = self.cli("--attempts", self.ledger_path, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["valid"])
        self.assertEqual(report["release_approval"], "not_evaluated")

    def test_publication_guard_has_failure_exit_code(self):
        self.write()
        result = self.cli("--attempts", self.ledger_path, "--publication", "--json")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["valid"])
        self.assertNotIn("Traceback", result.stderr)

    def test_schema_failure_is_exit_one(self):
        self.manifest["spec_version"] = "unsupported"
        self.write()
        result = self.cli("--json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["stages"]["schema"]["status"], "failed")

    def test_malformed_and_duplicate_key_json_are_exit_two(self):
        for text in ('{"unterminated":', '{"kind":"synthetic-example","kind":"benchmark-release"}'):
            with self.subTest(text=text):
                self.manifest_path.write_text(text)
                result = self.cli("--json")
                self.assertEqual(result.returncode, 2)
                self.assertEqual(json.loads(result.stdout)["stages"]["inputs"]["status"], "failed")
                self.assertNotIn("Traceback", result.stderr)

    def test_missing_file_and_non_utf8_are_exit_two(self):
        result = self.cli("--json")
        self.assertEqual(result.returncode, 2)
        self.manifest_path.write_bytes(b"\xff\xfe\x00")
        result = self.cli("--json")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(json.loads(result.stdout)["valid"])

    def test_human_report_distinguishes_unrequested_checks(self):
        self.write()
        result = self.cli("--attempts", self.ledger_path)
        self.assertEqual(result.returncode, 0)
        self.assertIn("consistency: passed", result.stdout)
        self.assertIn("sources: not_requested", result.stdout)
        self.assertIn("evidence: not_requested", result.stdout)
        self.assertIn("release_approval: not_evaluated", result.stdout)

    def test_json_schema_errors_do_not_echo_input_values(self):
        self.manifest["platform_commit"] = "sensitive-example-value"
        self.write()
        result = self.cli("--json")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("sensitive-example-value", result.stdout)
