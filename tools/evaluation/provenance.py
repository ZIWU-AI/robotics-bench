"""Optional local provenance checks. Never fetch references or execute case code."""
import hashlib
import math
import os
from pathlib import Path, PurePosixPath
import subprocess
from urllib.parse import unquote, urlsplit

try:
    import tomllib
except ImportError:  # Python 3.9/3.10
    import tomli as tomllib


def verify_sources(manifest, repository):
    """Resolve pinned commits and check only the declared task metadata listed below."""
    issues, checked = [], 0
    root = Path(repository).resolve()
    # Honor the explicit repository, not ambient Git overrides, and disable lazy/network fetches.
    git_environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git_environment.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0",
                           GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def problem(path, message):
        issues.append({"code": "source", "path": path, "message": message})

    def git(*args):
        result = subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, env=git_environment)
        if result.returncode:
            raise ValueError("Git object or repository could not be resolved")
        return result.stdout

    try:
        git("cat-file", "-e", manifest["platform_commit"] + "^{commit}")
        checked += 1
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        problem("manifest/platform_commit", str(exc))
    budget = manifest["budget_profile"]
    for i, case in enumerate(manifest["cases"]):
        path = f"manifest/cases/{i}"
        try:
            git("cat-file", "-e", case["source_commit"] + "^{commit}")
            slug = case["case_id"].split("/", 1)[1]
            raw = git("cat-file", "blob", case["source_commit"] + ":tasks/" + slug + "/task.toml")
            task = tomllib.loads(raw.decode("utf-8"))
            if any(not isinstance(task.get(section, {}), dict) for section in ("task", "agent", "environment")):
                raise ValueError("task, agent and environment sections must be TOML tables")
            timeout = task.get("agent", {}).get("timeout_sec")
            if type(timeout) not in (int, float) or timeout <= 0 or (isinstance(timeout, float) and not math.isfinite(timeout)):
                raise ValueError("pinned task has an invalid agent timeout")
            expected = [(task.get("task", {}).get("name"), case["case_id"], "task name"),
                        (timeout, budget["agent_timeout_sec"], "agent timeout"),
                        (task.get("environment", {}).get("network_mode"), budget["network_mode"], "agent network")]
            for actual, declared, field in expected:
                if actual != declared:
                    problem(path, field + " does not match pinned task.toml")
            gpus = task.get("environment", {}).get("gpus", 0)
            if type(gpus) is not int or gpus < 0:
                problem(path, "pinned task has an invalid GPU declaration")
            elif (gpus > 0) != (manifest["comparison_group"]["tier"] == "gpu"):
                problem(path, "tier does not match pinned task.toml")
            checked += 1
        except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired) as exc:
            problem(path, "could not verify pinned task metadata: " + str(exc))
    return {"status": "failed" if issues else "passed", "issues": issues, "checked": checked,
            "scope": ["local commit resolution", "task name", "agent timeout", "agent network", "GPU tier"],
            "not_verified": ["remote model identity", "container availability", "case code behavior",
                             "custom operation/resource enforcement", "calibration results"]}


def artifact_references(manifest, ledger):
    for i, case in enumerate(manifest["cases"]):
        for j, condition in enumerate(case["conditions"]):
            yield condition["snapshot_ref"], condition["snapshot_sha256"], f"manifest/cases/{i}/conditions/{j}"
    if ledger is not None:
        for i, attempt in enumerate(ledger["attempts"]):
            for j, artifact in enumerate(attempt["artifacts"]):
                yield artifact["uri"], artifact["sha256"], f"attempts/attempts/{i}/artifacts/{j}"
            video = attempt["video"]
            if video["status"] == "rendered":
                yield video["uri"], video["sha256"], f"attempts/attempts/{i}/video"


def verify_evidence(manifest, ledger, directory, mapping=None):
    """Hash local files beneath an explicit root; URI mappings support an offline cache."""
    issues, checked = [], 0
    root = Path(directory).resolve()
    mapping = {} if mapping is None else mapping
    declared, digests = {}, {}
    for uri, expected, path in artifact_references(manifest, ledger):
        try:
            if uri in declared and declared[uri] != expected:
                raise ValueError("same evidence URI has conflicting declared digests")
            declared[uri] = expected
            if uri in mapping:
                relative = mapping[uri]
            else:
                parts = urlsplit(uri)
                if parts.scheme != "artifact" or parts.netloc or parts.query or parts.fragment:
                    raise ValueError("URI needs an explicit offline evidence-map entry; no network fetch is performed")
                relative = unquote(parts.path)
            if (not relative or "\\" in relative or "\x00" in relative
                    or PurePosixPath(relative).is_absolute() or ".." in PurePosixPath(relative).parts):
                raise ValueError("evidence paths must be relative and stay below the evidence root")
            file = (root / relative).resolve(strict=True)
            try:
                file.relative_to(root)
            except ValueError as exc:
                raise ValueError("evidence path or symlink escapes the evidence root") from exc
            if not file.is_file():
                raise ValueError("evidence is not a regular file")
            if file not in digests:
                digest = hashlib.sha256()
                with file.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                digests[file] = digest.hexdigest()
                checked += 1
            if digests[file] != expected:
                raise ValueError("artifact SHA-256 does not match the file bytes")
        except (OSError, ValueError, RuntimeError) as exc:
            issues.append({"code": "evidence", "path": path, "message": str(exc)})
    return {"status": "failed" if issues else "passed", "issues": issues, "checked": checked,
            "scope": ["declared condition snapshot and supplied attempt-artifact bytes", "local path containment"],
            "not_verified": ["authenticity of captured runs", "contents of verifier output", "unhashed references",
                             "archive retention/access", "privacy or disclosure approval"]}
