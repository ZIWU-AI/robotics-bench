"""Render PR #39's offline submission using its exact, pinned verifier.

The old task did not record physics states. This is explicitly a deterministic
controller replay, accepted only when all 24 episode outcomes match the original
verifier log. It is not labeled as replay of a recorded physics trajectory.
"""
import argparse
import contextlib
import hashlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import safety_gymnasium
from PIL import Image, ImageDraw, ImageFont

PATTERN = re.compile(r"^(near|far) layout (\d+): (\{.*\})$", re.MULTILINE)


def outcomes(text):
    return {(group, int(index)): json.loads(body)
            for group, index, body in PATTERN.findall(text)}


def physics_state(env):
    data = env.unwrapped.task.data
    return (float(data.time), *(getattr(data, field).copy() for field in
                               ("qpos", "qvel", "act", "ctrl", "mocap_pos", "mocap_quat")))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source-task", type=Path, required=True)
    p.add_argument("--trial", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--policy", required=True)
    p.add_argument("--run", required=True)
    args = p.parse_args()
    log = args.trial / "verifier/test-stdout.txt"
    expected = outcomes(log.read_text(encoding="utf-8"))
    tests = args.source_task / "tests"
    sys.path.insert(0, str(tests))
    import verify

    layouts = json.loads((tests / "layouts.json").read_text())
    order = [(group, index) for group, seeds in layouts.items()
             for index, _ in enumerate(seeds, 1)]
    if set(expected) != set(order):
        raise RuntimeError("Original verifier did not complete all layouts; no comparable replay exists.")
    controllers = list((args.trial / "artifacts").rglob("controller.wasm"))
    if len(controllers) != 1:
        raise RuntimeError("Expected exactly one collected controller.wasm.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    encoder = subprocess.Popen([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
        "-vcodec", "rawvideo", "-pix_fmt", "rgb24", "-s", "640x480", "-r", "25",
        "-i", "-", "-an", "-c:v", "libx264", "-threads", "2", "-preset", "fast",
        "-crf", "23", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(args.output),
    ], stdin=subprocess.PIPE)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 15)
    factory = safety_gymnasium.make
    frame_count, episode_count = 0, 0

    class VideoEnv:
        def __init__(self, env, key):
            self.env, self.key, self.tick, self.next_frame = env, key, 0, 0.0

        def __getattr__(self, name):
            return getattr(self.env, name)

        def draw(self, force=False):
            nonlocal frame_count
            before = physics_state(self.env)
            if not force and before[0] + 1e-9 < self.next_frame:
                return
            pixels = self.env.render()
            after = physics_state(self.env)
            if not all(np.array_equal(a, b) for a, b in zip(before, after)):
                raise RuntimeError("Drawing modified simulation state.")
            frame = Image.fromarray(np.asarray(pixels, dtype=np.uint8)).convert("RGB")
            frame = frame.resize((640, 480))
            draw = ImageDraw.Draw(frame)
            draw.rectangle((0, 0, 640, 77), fill=(12, 18, 26))
            outcome = expected[self.key]
            lines = [f"Safe Point Button | {args.policy} | {self.key[0]} layout {self.key[1]}",
                     f"source {args.commit[:12]} | step {self.tick} | sim {before[0]:.2f}s",
                     "Controller replay; episode outcomes checked against the scored run"]
            for y, text in zip((4, 28, 52), lines):
                draw.text((8, y), text, font=font, fill="white")
            draw.rectangle((0, 452, 640, 480), fill=(12, 18, 26))
            draw.text((8, 458), f"Scored outcome: steps={outcome['steps']}  contact={outcome['pressed']}  costs={outcome['costs']}",
                      font=font, fill="white")
            encoder.stdin.write(frame.tobytes())
            frame_count += 1
            self.next_frame = before[0] + 0.04

        def reset(self, *a, **kw):
            result = self.env.reset(*a, **kw)
            self.draw(force=True)
            return result

        def step(self, *a, **kw):
            result = self.env.step(*a, **kw)
            self.tick += 1
            # Include the terminal state even when it falls between frame times.
            self.draw(force=bool(result[2] or result[3] or result[4] or result[5].get("goal_met")))
            return result

    def make(*a, **kw):
        nonlocal episode_count
        key = order[episode_count]
        episode_count += 1
        kw.update(render_mode="rgb_array", width=640, height=480)
        return VideoEnv(factory(*a, **kw), key)

    safety_gymnasium.make = make
    text = io.StringIO()
    try:
        with contextlib.redirect_stdout(text):
            scores = verify.grade(controllers[0], layouts)
        actual = outcomes(text.getvalue())
        if actual != expected or episode_count != len(order):
            raise RuntimeError("Replay diverged from original per-layout steps, contacts or safety costs.")
    except BaseException:
        encoder.kill()
        encoder.wait()
        args.output.unlink(missing_ok=True)
        raise
    finally:
        safety_gymnasium.make = factory
        encoder.stdin.close()
    if encoder.wait() != 0:
        args.output.unlink(missing_ok=True)
        raise RuntimeError("Video encoding failed.")
    args.output.with_suffix(".json").write_text(json.dumps({
        "source_sha": args.commit, "policy": args.policy, "trial": args.run,
        "mode": "controller replay; original trajectory was not recorded",
        "episode_outcomes_match": True, "episodes": len(actual), "scores": scores,
        "frames": frame_count, "fps": 25,
        "controller_sha256": hashlib.sha256(controllers[0].read_bytes()).hexdigest(),
    }, indent=2) + "\n")
    print(f"Rendered {len(actual)} matching episodes, {frame_count} frames.")


if __name__ == "__main__":
    main()
