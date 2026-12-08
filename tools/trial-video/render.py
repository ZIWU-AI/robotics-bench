#!/usr/bin/env python3
"""Render completed Harbor trials in isolated, credential-free containers.

Only MP4s and a platform-written index leave the renderer. Task hooks never get
the checkout's .git directory, Harbor configs, agent logs or the runner's env.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHA = re.compile(r"[0-9a-f]{40}")
RUNNER_39 = "92b9a2a0099c05331aa0437590f6d3c261b5eda9b3bd7424c543e24767a17098"
VERIFIER_39 = "bef22313f521325727e87f37e0b2ea65b727234abfa5adb40f197ca5cd189663"
REQUIREMENTS_39 = "7d4aa6c6dca6f19f7cb5075070bda5390c6c7567e27a488e32f1a997075b78fc"
MAX_INPUT = 1024 * 1024 * 1024
MAX_VIDEO = 256 * 1024 * 1024


def load(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def inside(path, root):
    path, root = path.resolve(), root.resolve()
    if not path.is_relative_to(root):
        raise ValueError("path leaves its allowed directory")
    return path


def regular_copy(source, dest, budget):
    """Do not follow task-created symlinks, devices or unbounded output trees."""
    if source.is_symlink():
        raise ValueError("render input contains a symbolic link")
    if source.is_dir():
        dest.mkdir(parents=True, exist_ok=True)
        for child in sorted(source.iterdir()):
            regular_copy(child, dest / child.name, budget)
    elif source.is_file():
        budget[0] += source.stat().st_size
        if budget[0] > MAX_INPUT:
            raise ValueError("render input exceeds 1 GiB")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    else:
        raise ValueError("render input is not a regular file or directory")


def sanitize_trial(trial, dest, record):
    dest.mkdir(parents=True)
    budget = [0]
    if (trial / "artifacts").exists():
        regular_copy(trial / "artifacts", dest / "artifacts", budget)
    for dirname in ("verifier", "verifier-0"):
        source = trial / dirname
        if not source.exists():
            continue
        if source.is_symlink():
            raise ValueError("verifier directory is a symbolic link")
        for item in source.iterdir():
            # Render hooks need collected state and verifier outcomes, not agent
            # transcripts or Harbor's serialized API keys. Never copy config.json.
            if item.name in {"details.json", "ctrf.json", "reward.txt", "reward.json",
                             "test-stdout.txt", "replay-video"}:
                regular_copy(item, dest / dirname / item.name, budget)
    (dest / "result.json").write_text(json.dumps({
        "task_name": record["task"], "agent_info": {"name": record["policy"]},
        "verifier_result": {"rewards": {"reward": record["reward"]}},
    }))


def trials(root):
    if not root.is_dir():
        return []
    return sorted({p.parent for p in root.rglob("result.json")
                   if not p.is_symlink() and
                   ((p.parent / "verifier").is_dir() or (p.parent / "agent").is_dir())})


def tasks(root):
    return {str(p.parent.relative_to(root)): p.parent for parent in ("tasks", "lite")
            if (root / parent).is_dir() for p in (root / parent).rglob("task.toml")
            if not p.is_symlink()}


def trial_task(trial, known):
    result, config = load(trial / "result.json"), load(trial / "config.json")
    config = config or result.get("config") or {}
    path = str((config.get("task") or {}).get("path") or "").replace("\\", "/")
    name = str(result.get("task_name") or "").removeprefix("robotics-bench/")
    candidates = [key for key in known if path.endswith("/" + key) or path == key]
    if not candidates:
        candidates = [key for key in known if key == name or Path(key).name == name]
    if len(candidates) != 1:
        raise ValueError("cannot uniquely associate trial with a source task")
    policy = str((config.get("agent") or {}).get("name") or
                 (result.get("agent_info") or {}).get("name") or "unknown")
    reward = ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward")
    if reward is None:
        try:
            reward = float((trial / "verifier/reward.txt").read_text().strip())
        except (ValueError, OSError):
            pass
    return candidates[0], policy, reward


def hook(task):
    """The conventional hook also accepts PR #7's existing renderer unchanged."""
    authoring = task / "authoring"
    if (authoring / "render_trial.py").is_file() and (authoring / "Render.Dockerfile").is_file():
        config = load(authoring / "render.json")
        context = inside(task / config.get("context", "authoring"), task)
        dockerfile = inside(authoring / "Render.Dockerfile", task)
        return context, dockerfile, "/source/authoring/render_trial.py", "task hook"
    runner = task / "tests/runner.py"
    # Compatibility adapter for the unchanged source in Xiao Cui's PR #39.
    # A different runner must supply its own hook rather than silently replay
    # against assumptions from a previous version.
    verifier = task / "tests/verify.py"
    requirements = task / "tests/requirements.txt"
    if (task.name == "safe-point-button" and runner.is_file() and verifier.is_file()
            and requirements.is_file()
            and hashlib.sha256(runner.read_bytes()).hexdigest() == RUNNER_39
            and hashlib.sha256(verifier.read_bytes()).hexdigest() == VERIFIER_39
            and hashlib.sha256(requirements.read_bytes()).hexdigest() == REQUIREMENTS_39):
        context = HERE / "safe-point-button"
        return context, context / "Dockerfile", "/renderer.py", "controller replay"
    return None


def run_command(command, logfile, timeout):
    with logfile.open("wb") as log:
        subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log,
                       stderr=subprocess.STDOUT, timeout=timeout, check=True)


def docker_command(image, source, trial, output, entry, record, name):
    return ["docker", "run", "--rm", "--name", name, "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "256", "--cpus", "2", "--memory", "4g",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g", "--env", "HOME=/tmp",
            "--env", "OMP_NUM_THREADS=1", "--env", "LP_NUM_THREADS=1",
            "--mount", f"type=bind,src={source},dst=/source,readonly",
            "--mount", f"type=bind,src={trial},dst=/trial,readonly",
            "--mount", f"type=bind,src={output},dst=/output",
            "--entrypoint", "python", image, entry,
            "--source-task", "/source", "--trial", "/trial",
            "--output", "/output/video.mp4", "--commit", record["source_sha"],
            "--policy", record["policy"], "--run", record["trial"]]


def render(args):
    if not SHA.fullmatch(args.source_sha):
        raise ValueError("source-sha must be the pinned 40-character task commit")
    root, jobs, output = args.repo_root.resolve(), args.jobs_dir.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    known, images, records = tasks(root), {}, []
    for trial in trials(jobs):
        record = {"trial": str(trial.relative_to(jobs)), "source_sha": args.source_sha,
                  "run_url": args.run_url, "status": "failed"}
        try:
            task_path, policy, reward = trial_task(trial, known)
            record.update(task=task_path, policy=policy, reward=reward)
            source = inside(known[task_path], root)
            selected = hook(source)
            if selected is None:
                record.update(status="skipped", reason="No task render hook is available.")
                continue
            context, dockerfile, entry, mode = selected
            record["mode"] = mode
            image = "bench-video-" + hashlib.sha256((args.source_sha + task_path).encode()).hexdigest()[:20]
            with tempfile.TemporaryDirectory(prefix="bench-video-") as tmp:
                tmp = Path(tmp)
                if task_path not in images:
                    try:
                        run_command(["docker", "build", "--tag", image, "--file", str(dockerfile), str(context)],
                                    tmp / "build.log", args.timeout)
                    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                        if args.debug:
                            print((tmp / "build.log").read_text(errors="replace")[-12000:])
                        raise
                    images[task_path] = image
                clean, rendered = tmp / "trial", tmp / "rendered"
                sanitize_trial(trial, clean, record)
                rendered.mkdir()
                container = "bench-render-" + hashlib.sha256(str(tmp).encode()).hexdigest()[:16]
                try:
                    command = docker_command(image, source, clean, rendered, entry, record, container)
                    run_command(command, tmp / "render.log", args.timeout)
                    probe = command[:command.index("--entrypoint")]
                    probe[probe.index("--name") + 1] = container + "-probe"
                    probe += ["--entrypoint", "ffprobe", image, "-v", "error", "-show_streams",
                              "-show_format", "-of", "json", "/output/video.mp4"]
                    run_command(probe, tmp / "probe.json", 60)
                    info = load(tmp / "probe.json")
                    streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
                    if (len(streams) != 1 or streams[0].get("codec_name") != "h264"
                            or streams[0].get("pix_fmt") != "yuv420p"
                            or float(info.get("format", {}).get("duration", 0)) <= 0):
                        raise ValueError("Output must be a playable H.264/yuv420p video.")
                    record["video_info"] = {key: streams[0].get(key) for key in
                                             ("codec_name", "pix_fmt", "width", "height")}
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    if args.debug:
                        print((tmp / "render.log").read_text(errors="replace")[-12000:])
                        if (tmp / "probe.json").exists():
                            print((tmp / "probe.json").read_text(errors="replace")[-2000:])
                    raise
                finally:
                    subprocess.run(["docker", "rm", "--force", container],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
                    subprocess.run(["docker", "rm", "--force", container + "-probe"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
                video = rendered / "video.mp4"
                if video.is_symlink() or not video.is_file() or not 16 <= video.stat().st_size <= MAX_VIDEO:
                    raise ValueError("renderer did not produce a regular MP4 below 256 MiB")
                with video.open("rb") as f:
                    if f.read(12)[4:8] != b"ftyp":
                        raise ValueError("renderer output is not an MP4")
                name = hashlib.sha256(record["trial"].encode()).hexdigest()[:12] + ".mp4"
                dest = output / name
                shutil.copyfile(video, dest)
                if mode == "controller replay":
                    meta = load(rendered / "video.json")
                    if meta.get("episode_outcomes_match") is not True:
                        dest.unlink()
                        raise ValueError("Controller replay did not confirm the original outcomes.")
                    record.update(episode_outcomes_match=True, episodes=meta.get("episodes"))
                record.update(status="rendered", video=name, bytes=dest.stat().st_size,
                              sha256=hashlib.sha256(dest.read_bytes()).hexdigest())
        except subprocess.TimeoutExpired:
            record["reason"] = "Rendering exceeded its independent time limit."
        except subprocess.CalledProcessError:
            record["reason"] = "Renderer build or replay failed; the simulation score is unchanged."
        except (ValueError, OSError, TypeError, AttributeError) as error:
            record["reason"] = str(error) if isinstance(error, ValueError) else "Render input or Docker is unavailable."
        finally:
            records.append(record)
    index = {"schema_version": 1, "source_sha": args.source_sha, "run_url": args.run_url,
             "trials": records}
    (output / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    lines = ["# Simulation videos", "", f"Source: `{args.source_sha}`", "",
             "Video rendering is independent of the simulation score. A failed or skipped render is not a pass.", "",
             "| Trial | Policy | Reward | Rendering | Video |", "| --- | --- | --- | --- | --- |"]
    for r in records:
        safe = lambda s: str(s).replace("|", " ").replace("\n", " ").replace("`", "")
        link = f"[MP4]({r['video']})" if r.get("video") else safe(r.get("reason", ""))
        lines.append(f"| `{safe(r['trial'])}` | {safe(r.get('policy', ''))} | {safe(r.get('reward'))} | {r['status']} | {link} |")
    if not records:
        lines += ["", "No completed Harbor trial was available to render."]
    (output / "README.md").write_text("\n".join(lines) + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("\n".join(lines) + "\n")
    print(json.dumps({state: sum(r["status"] == state for r in records)
                      for state in ("rendered", "skipped", "failed")}))
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo-root", type=Path, default=Path("."))
    p.add_argument("--jobs-dir", type=Path, default=Path("harbor-output"))
    p.add_argument("--output", type=Path, default=Path("trial-videos"))
    p.add_argument("--source-sha", required=True)
    p.add_argument("--run-url", default="")
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--debug", action="store_true")
    return render(p.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
