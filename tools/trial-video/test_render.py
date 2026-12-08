import argparse
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("video", Path(__file__).with_name("render.py"))
video = importlib.util.module_from_spec(spec)
spec.loader.exec_module(video)


class RenderingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_sanitized_inputs_exclude_credentials_and_agent_logs(self):
        trial = self.root / "raw"
        (trial / "artifacts/app/output").mkdir(parents=True)
        (trial / "artifacts/app/output/controller.wasm").write_bytes(b"wasm")
        (trial / "verifier").mkdir()
        (trial / "verifier/details.json").write_text('{"reward":0}')
        (trial / "config.json").write_text('{"api_key":"secret"}')
        (trial / "agent").mkdir()
        (trial / "agent/log.txt").write_text("secret")
        dest = self.root / "clean"
        video.sanitize_trial(trial, dest, {"task": "tasks/test", "policy": "oracle", "reward": 0})
        self.assertFalse((dest / "config.json").exists())
        self.assertFalse((dest / "agent").exists())
        self.assertTrue((dest / "artifacts/app/output/controller.wasm").is_file())
        self.assertNotIn("secret", (dest / "result.json").read_text())

    def test_output_symlink_cannot_read_host_file(self):
        trial = self.root / "raw"
        (trial / "artifacts").mkdir(parents=True)
        secret = self.root / "secret"
        secret.write_text("credential")
        (trial / "artifacts/steal").symlink_to(secret)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            video.sanitize_trial(trial, self.root / "clean", {"task": "x", "policy": "x", "reward": 0})

    def test_hook_build_context_cannot_escape_task(self):
        task = self.root / "tasks/test"
        (task / "authoring").mkdir(parents=True)
        for name in ("render_trial.py", "Render.Dockerfile"):
            (task / "authoring" / name).write_text("")
        (task / "authoring/render.json").write_text('{"context":"../../.."}')
        with self.assertRaisesRegex(ValueError, "allowed directory"):
            video.hook(task)

    def test_container_gets_only_three_mounts_and_no_runner_environment(self):
        command = video.docker_command("image", "/task", "/trial", "/out", "/hook.py",
            {"source_sha": "a"*40, "policy": "oracle", "trial": "job/trial"}, "container")
        self.assertIn("none", command)
        self.assertIn("--read-only", command)
        self.assertEqual(command.count("--mount"), 3)
        self.assertNotIn("GITHUB_TOKEN", " ".join(command))
        self.assertNotIn("/var/run/docker.sock", " ".join(command))

    def test_missing_renderer_is_reported_as_skipped_for_failed_trial(self):
        (self.root / "tasks/demo").mkdir(parents=True)
        (self.root / "tasks/demo/task.toml").write_text("")
        trial = self.root / "jobs/job/demo__trial"
        (trial / "verifier").mkdir(parents=True)
        (trial / "result.json").write_text(json.dumps({"task_name":"demo", "agent_info":{"name":"oracle"}}))
        (trial / "verifier/reward.txt").write_text("0")
        output = self.root / "videos"
        args = argparse.Namespace(repo_root=self.root, jobs_dir=self.root/"jobs", output=output,
                                  source_sha="a"*40, run_url="https://example.test/run", timeout=1, debug=False)
        video.render(args)
        record = json.loads((output / "index.json").read_text())["trials"][0]
        self.assertEqual(record["status"], "skipped")
        self.assertEqual(record["reward"], 0)
        self.assertEqual((trial / "verifier/reward.txt").read_text(), "0")

    def test_ambiguous_task_names_are_not_mislabelled(self):
        trial = self.root / "trial"
        trial.mkdir()
        (trial / "result.json").write_text('{"task_name":"same"}')
        with self.assertRaisesRegex(ValueError, "uniquely"):
            video.trial_task(trial, {"tasks/a/same":None, "tasks/b/same":None})

    def test_only_trial_results_not_job_summaries_are_discovered(self):
        (self.root / "job/trial/verifier").mkdir(parents=True)
        for name in ("job/result.json", "job/trial/result.json"):
            (self.root / name).write_text("{}")
        self.assertEqual(video.trials(self.root), [self.root / "job/trial"])


if __name__ == "__main__":
    unittest.main()
