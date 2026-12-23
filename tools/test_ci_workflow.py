"""Exercise the repository's change paths, decision gate and rendered links."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from check_docs_links import check_external_links, check_local_links, introduced_urls
from ci_paths import changed_paths, comparisons, windows_required


ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / ".ecosystem/scripts/ci_policy.py"
JOBS = (
    "classify",
    "docs",
    "linux-oldest",
    "linux-newest",
    "linux-coverage",
    "mac-native",
    "windows-native",
)


class GitHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name)
        self.git("init", "-q")
        self.git("config", "user.name", "CI test")
        self.git("config", "user.email", "ci@example.invalid")
        (self.repo / "README.md").write_text("# Zipline\n")
        (self.repo / "setup.py").write_text("# native build\n")
        self.base = self.commit("base")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo).decode().strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def event_env(self, head, base=None, event_name="pull_request"):
        base = self.base if base is None else base
        event = (
            {"pull_request": {"base": {"sha": base}, "head": {"sha": head}}}
            if event_name == "pull_request"
            else {"before": base, "after": head}
        )
        event_path = self.repo / ".git/ci-event.json"
        event_path.write_text(json.dumps(event))
        return {
            "GITHUB_EVENT_NAME": event_name,
            "GITHUB_EVENT_PATH": str(event_path),
            "GITHUB_SHA": head,
            "GITHUB_OUTPUT": str(self.repo / ".git/ci-output"),
        }

    def native(self, env):
        previous = Path.cwd()
        try:
            os.chdir(self.repo)
            with patch.dict(os.environ, env):
                compare = comparisons()
                return compare, windows_required(changed_paths(compare))
        finally:
            os.chdir(previous)

    def shared_docs_only(self, env):
        output = Path(env["GITHUB_OUTPUT"])
        if output.exists():
            output.unlink()
        subprocess.run(
            ["python3", str(POLICY), "classify"],
            cwd=self.repo,
            env={**os.environ, **env},
            check=True,
        )
        return "docs_only=true" in output.read_text().splitlines()

    def test_prose_and_code_paths(self):
        (self.repo / "README.md").write_text("# Updated docs\n")
        head = self.commit("docs")
        env = self.event_env(head)
        self.assertFalse(self.native(env)[1])
        self.assertTrue(self.shared_docs_only(env))
        (self.repo / "algorithm.py").write_text("x = 1\n")
        head = self.commit("code")
        env = self.event_env(head)
        self.assertFalse(self.native(env)[1])
        self.assertFalse(self.shared_docs_only(env))

    def test_rename_from_build_to_prose_remains_code_and_platform_risk(self):
        self.git("mv", "setup.py", "build-notes.md")
        env = self.event_env(self.commit("rename"))
        self.assertTrue(self.native(env)[1])
        self.assertFalse(self.shared_docs_only(env))

    def test_rename_from_prose_to_platform_script_runs_native_tests(self):
        self.git("mv", "README.md", "install.bat")
        env = self.event_env(self.commit("rename"))
        self.assertTrue(self.native(env)[1])
        self.assertFalse(self.shared_docs_only(env))

    def test_push_checks_the_actual_previous_revision(self):
        (self.repo / "setup.py").write_text("# changed build\n")
        build = self.commit("build")
        (self.repo / "README.md").write_text("# Updated docs\n")
        head = self.commit("docs")
        docs = self.event_env(head, build, "push")
        self.assertFalse(self.native(docs)[1])
        self.assertTrue(self.shared_docs_only(docs))
        mixed = self.event_env(head, self.base, "push")
        self.assertTrue(self.native(mixed)[1])
        self.assertFalse(self.shared_docs_only(mixed))

    def test_synthetic_merge_includes_platform_changes_in_the_actual_checkout(self):
        self.git("branch", "base", self.base)
        (self.repo / "README.md").write_text("# Contributor docs\n")
        head = self.commit("docs")
        self.git("switch", "base")
        (self.repo / "base.txt").write_text("base change\n")
        base = self.commit("base advances")
        self.git("merge", "--no-ff", "--no-commit", head)
        (self.repo / "setup.py").write_text("# merge changes build\n")
        self.commit("merge checkout")
        env = self.event_env(head, base)
        self.assertTrue(self.native(env)[1])
        self.assertFalse(self.shared_docs_only(env))

    def test_unexpected_checkout_is_conservative(self):
        (self.repo / "README.md").write_text("# Updated docs\n")
        head = self.commit("docs")
        (self.repo / "other.md").write_text("unexpected checkout\n")
        self.commit("unrelated commit")
        env = self.event_env(head)
        self.assertEqual(self.native(env), (None, True))
        self.assertFalse(self.shared_docs_only(env))

    def test_missing_push_baseline_is_code_and_platform_risk(self):
        env = self.event_env(self.base, "0" * 40, "push")
        self.assertEqual(self.native(env), (None, True))
        self.assertFalse(self.shared_docs_only(env))

    def test_added_external_link_is_selected(self):
        url = "https://example.invalid/new"
        existing = "https://example.invalid/old"
        (self.repo / "README.md").write_text(f"# Zipline\n[{existing}]({existing})\n")
        base = self.commit("old link")
        (self.repo / "README.md").write_text(
            f"# Zipline\n[{existing}]({existing})\n[{url}]({url})\n"
        )
        head = self.commit("new link")
        previous = Path.cwd()
        try:
            os.chdir(self.repo)
            self.assertEqual(introduced_urls({existing, url}, [(base, head)]), {url})
        finally:
            os.chdir(previous)


class GateTests(unittest.TestCase):
    def decision(self, docs_only, windows, outcomes):
        needs = {
            job: {"result": outcome, "outputs": {}} for job, outcome in outcomes.items()
        }
        return subprocess.run(
            ["bash", "tools/ci_gate.sh"],
            cwd=ROOT,
            env={
                **os.environ,
                "DOCS_ONLY": docs_only,
                "WINDOWS_REQUIRED": windows,
                "NEEDS_JSON": json.dumps(needs),
            },
            capture_output=True,
            text=True,
        ).returncode

    def test_all_expected_partitions_pass(self):
        prose = {
            job: "success" if job in ("classify", "docs") else "skipped" for job in JOBS
        }
        runtime = {
            job: "success" if job != "windows-native" else "skipped" for job in JOBS
        }
        platform = dict.fromkeys(JOBS, "success")
        for docs, windows, outcomes in (
            ("true", "false", prose),
            ("false", "false", runtime),
            ("false", "true", platform),
        ):
            with self.subTest(docs=docs, windows=windows):
                self.assertEqual(self.decision(docs, windows, outcomes), 0)

    def test_required_failure_cancellation_skip_missing_and_extra_are_rejected(self):
        passing = dict.fromkeys(JOBS, "success")
        passing["windows-native"] = "skipped"
        for result in ("failure", "cancelled", "skipped"):
            with self.subTest(result=result):
                bad = {**passing, "mac-native": result}
                self.assertNotEqual(self.decision("false", "false", bad), 0)
        absent = {job: result for job, result in passing.items() if job != "mac-native"}
        self.assertNotEqual(self.decision("false", "false", absent), 0)
        self.assertNotEqual(
            self.decision("false", "false", {**passing, "extra": "success"}), 0
        )
        self.assertNotEqual(
            self.decision("false", "false", {**passing, "windows-native": "success"}), 0
        )
        self.assertNotEqual(self.decision("", "", passing), 0)


class RenderedLinkTests(unittest.TestCase):
    def test_real_local_links_and_anchors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text('<a href="guide.html#section">Guide</a>')
            (root / "guide.html").write_text('<h2 id="section">Heading</h2>')
            self.assertEqual(check_local_links(root)[0], [])
            (root / "guide.html").write_text('<h2 id="renamed">Heading</h2>')
            self.assertIn("missing anchor", check_local_links(root)[0][0])
            (root / "guide.html").unlink()
            self.assertIn("missing target", check_local_links(root)[0][0])

    def test_external_validation_rejects_actual_http_error(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/ok" else 404)
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                self.assertEqual(check_external_links({f"{base}/ok"}), [])
                self.assertIn("404", check_external_links({f"{base}/missing"})[0])
            finally:
                server.shutdown()
                worker.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
