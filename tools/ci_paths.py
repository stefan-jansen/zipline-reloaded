"""Select differential Windows coverage from the event's complete Git diff."""

import json
import os
from pathlib import Path
import re
import subprocess


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def comparisons() -> list[tuple[str, str]] | None:
    """Check contributor and actual checkout diffs; unknown means full CI."""
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        event_name = os.environ["GITHUB_EVENT_NAME"]
        if event_name == "pull_request":
            base = event["pull_request"]["base"]["sha"]
            head = event["pull_request"]["head"]["sha"]
        elif event_name == "push":
            base, head = event["before"], event["after"]
        else:
            return None
        if not all(
            re.fullmatch("[0-9a-f]{40}", sha) and int(sha, 16) for sha in (base, head)
        ):
            return None
        git("rev-parse", "--verify", f"{base}^{{commit}}")
        git("rev-parse", "--verify", f"{head}^{{commit}}")
        checkout = git("rev-parse", "HEAD").decode().strip()
        if checkout != head:
            if event_name != "pull_request":
                return None
            if git("show", "-s", "--format=%P", "HEAD").decode().split() != [
                base,
                head,
            ]:
                return None
        ancestor = (
            git("merge-base", base, head).decode().strip()
            if event_name == "pull_request"
            else base
        )
        result = [(ancestor, head)]
        if checkout != head:
            result.append((base, checkout))
        return result
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        return None


def changed_paths(revisions: list[tuple[str, str]] | None) -> list[str] | None:
    if revisions is None:
        return None
    try:
        # Disabling rename detection includes both the removed and added paths.
        output = b"".join(
            git("diff", "--name-only", "-z", "--no-renames", *compare, "--")
            for compare in revisions
        )
    except subprocess.CalledProcessError:
        return None
    return [os.fsdecode(path) for path in output.split(b"\0") if path]


def windows_required(paths: list[str] | None) -> bool:
    """Run Windows on build, native-extension and filesystem-sensitive changes."""
    if not paths:
        return True
    build_inputs = {"pyproject.toml", "setup.py", "MANIFEST.in", ".gitattributes"}
    platform_prefixes = (
        ".github/",
        "conda/",
        "tools/",
        "src/zipline/utils/paths",
        "src/zipline/utils/cache.py",
        "src/zipline/utils/cli.py",
        "src/zipline/utils/sqlite_utils.py",
        "src/zipline/__main__.py",
        "src/zipline/extensions.py",
        "src/zipline/data/bundles/",
        "src/zipline/data/bcolz",
        "src/zipline/data/hdf5",
        "src/zipline/data/fx/hdf5.py",
        "src/zipline/data/adjustments.py",
        "src/zipline/assets/asset_db_",
        "src/zipline/assets/asset_writer.py",
        "tests/data/bundles/",
        "tests/test_cli.py",
        "tests/test_paths.py",
    )
    return any(
        path in build_inputs
        or path.startswith(platform_prefixes)
        or Path(path).suffix.lower()
        in {".pyx", ".pxd", ".pxi", ".c", ".h", ".bat", ".dll"}
        for path in paths
    )


if __name__ == "__main__":
    docs_only = os.environ["DOCS_ONLY"]
    if docs_only not in {"true", "false"}:
        raise ValueError("Missing or invalid classification")
    needed = docs_only == "false" and windows_required(changed_paths(comparisons()))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"windows_required={str(needed).lower()}", file=output)
