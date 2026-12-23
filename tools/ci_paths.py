"""Select differential Windows coverage from the event's complete Git diff."""

import json
import os
from pathlib import Path
import subprocess


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def comparison() -> tuple[str, str] | None:
    """Resolve the comparison used for a PR or push; unknown means full CI."""
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        if os.environ["GITHUB_EVENT_NAME"] == "pull_request":
            base = event["pull_request"]["base"]["sha"]
            head = event["pull_request"]["head"]["sha"]
            base = git("merge-base", base, head).decode().strip()
        elif os.environ["GITHUB_EVENT_NAME"] == "push":
            base, head = event["before"], event["after"]
        else:
            return None
        git("rev-parse", "--verify", f"{base}^{{commit}}")
        git("rev-parse", "--verify", f"{head}^{{commit}}")
        return base, head
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
        return None


def changed_paths(compare: tuple[str, str] | None) -> list[str] | None:
    if compare is None:
        return None
    try:
        # Disabling rename detection includes both the removed and added paths.
        output = git("diff", "--name-only", "-z", "--no-renames", *compare, "--")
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
    needed = docs_only == "false" and windows_required(changed_paths(comparison()))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"windows_required={str(needed).lower()}", file=output)
