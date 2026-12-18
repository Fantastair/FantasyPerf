"""Regression checks for the privileged boundary between CI and static serving."""
import importlib.util
import io
from pathlib import Path
import hashlib
import stat
import zipfile
import urllib.error
import tempfile
import unittest
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location("publish", Path(__file__).parents[1] / "deploy/publish.py")
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)
SHA = "a" * 40


class DeploymentTests(unittest.TestCase):
    def ci_run(self, **overrides):
        return dict(dict(id=1, head_sha=SHA, event="push", head_branch="main",
                         path=".github/workflows/ci.yml", status="completed", conclusion="success",
                         repository={"id": publish.REPO_ID},
                         head_repository={"id": publish.REPO_ID, "full_name": publish.REPO}, run_attempt=1), **overrides)

    def jobs(self):
        return [dict(name=name, head_sha=SHA, run_id=1, run_attempt=1, status="completed", conclusion="success")
                for name in publish.REQUIRED_JOBS]

    def artifact(self, **changes):
        return dict(dict(id=4, name=f"fantasyperf-dist-{SHA}-1-1", expired=False, size_in_bytes=7,
                         digest="sha256:" + hashlib.sha256(b"archive").hexdigest(),
                         workflow_run=dict(id=1, head_branch="main", head_sha=SHA,
                                           repository_id=publish.REPO_ID,
                                           head_repository_id=publish.REPO_ID)), **changes)

    def eligible(self, runs=None, jobs=None, artifacts=None):
        def get(url):
            if "/jobs?" in url:
                key, data = "jobs", self.jobs() if jobs is None else jobs
            elif "/artifacts?" in url:
                key, data = "artifacts", [self.artifact()] if artifacts is None else artifacts
            else:
                key, data = "workflow_runs", [self.ci_run()] if runs is None else runs
            return {key: data, "total_count": len(data)}
        with patch.object(publish, "get", side_effect=get):
            return publish.eligible(SHA)

    def test_only_completed_main_push_from_this_repository_can_publish(self):
        self.assertTrue(self.eligible())
        for changed in [dict(event="pull_request"), dict(head_branch="dev"),
                        dict(head_sha="b" * 40), dict(path="other.yml"),
                        dict(head_repository={"full_name": "someone/FantasyPerf"}),
                        dict(status="in_progress", conclusion=None),
                        dict(conclusion="failure"), dict(conclusion="cancelled")]:
            with self.subTest(changed=changed):
                self.assertFalse(self.eligible(runs=[self.ci_run(**changed)]))

    def test_every_matrix_job_must_be_present_and_successful(self):
        self.assertFalse(self.eligible(jobs=[]))
        self.assertFalse(self.eligible(jobs=self.jobs() * 2))
        for name in publish.REQUIRED_JOBS:
            jobs = self.jobs()
            self.assertFalse(self.eligible(jobs=[j for j in jobs if j["name"] != name]))
            for changed in [dict(run_id=2), dict(run_attempt=2), dict(conclusion="skipped"), dict(conclusion="failure"),
                            dict(status="in_progress"), dict(head_sha="b" * 40)]:
                with self.subTest(name=name, changed=changed):
                    altered = [dict(j, **changed) if j["name"] == name else j for j in jobs]
                    self.assertFalse(self.eligible(jobs=altered))

    def test_new_failed_run_overrides_old_success(self):
        self.assertFalse(self.eligible(runs=[self.ci_run(), self.ci_run(id=2, conclusion="failure")]))

    def test_git_head_is_validated_without_using_the_api(self):
        import subprocess
        response = subprocess.CompletedProcess([], 0, SHA + "\trefs/heads/main\n")
        with patch.object(publish.subprocess, "run", return_value=response), \
             patch.object(publish, "get", side_effect=AssertionError("REST not needed")):
            self.assertEqual(publish.head(), SHA)
            response.stdout = SHA + "\trefs/heads/dev\n"
            with self.assertRaises(ValueError):
                publish.head()

    def test_artifact_identity_and_retained_build_on_partial_retry(self):
        jobs = self.jobs()
        for job in jobs:
            if job["name"] != "checks":
                job["run_attempt"] = 2
        bundle = self.eligible(runs=[self.ci_run(run_attempt=2)], jobs=jobs)
        self.assertEqual((bundle["attempt"], bundle["build_attempt"]), (2, 1))
        self.assertFalse(self.eligible(artifacts=[]))
        self.assertFalse(self.eligible(artifacts=[self.artifact()] * 2))
        for changes in [dict(expired=True), dict(size_in_bytes=publish.LIMIT + 1), dict(id=-1),
                        dict(digest=None), dict(digest="sha256:garbage"), dict(name="stale"),
                        dict(workflow_run=None)]:
            self.assertFalse(self.eligible(artifacts=[self.artifact(**changes)]))
        for field in ["id", "head_sha", "head_branch", "repository_id", "head_repository_id"]:
            origin = self.artifact()["workflow_run"]
            origin[field] = None
            self.assertFalse(self.eligible(artifacts=[self.artifact(workflow_run=origin)]))

    def test_signed_download_never_receives_credentials(self):
        bundle = self.eligible()
        with tempfile.TemporaryDirectory() as temp:
            token = Path(temp) / "read.token"
            token.write_text("test-only-secret")
            url = "https://storage.blob.core.windows.net/a?sig=test"
            redirect = urllib.error.HTTPError("", 302, "", {"Location": url}, None)
            response = MagicMock()
            response.__enter__.return_value.read.return_value = b"archive"
            response.__enter__.return_value.status = 200
            with patch.object(publish, "TOKEN", token), \
                 patch.object(publish.HTTP, "open", side_effect=[redirect, response]) as fetch:
                self.assertEqual(publish.download(bundle), b"archive")
                first, second = (call.args[0] for call in fetch.call_args_list)
                self.assertEqual(first.get_header("Authorization"), "Bearer test-only-secret")
                self.assertEqual(first.full_url, f"{publish.API}/repos/{publish.REPO}/actions/artifacts/4/zip")
                self.assertIsNone(second.get_header("Authorization"))
                self.assertEqual(second.full_url, url)

    def test_bad_download_is_rejected(self):
        bundle = self.eligible()
        for url in ["http://x.blob.core.windows.net", "https://evil.test/", "file:///etc/passwd",
                    "https://x.blob.core.windows.net.evil.test/", "https://name@x.blob.core.windows.net/"]:
            redirect = urllib.error.HTTPError("", 302, "", {"Location": url}, None)
            with patch.object(publish, "api", side_effect=redirect), \
                 patch.object(publish, "read", side_effect=AssertionError("untrusted redirect")):
                with self.assertRaises(ValueError):
                    publish.download(bundle)
        with patch.object(publish, "api", return_value=b"changed"):
            with self.assertRaises(ValueError):
                publish.download(bundle)
        with patch.object(publish, "api", return_value=b"archive"):
            with self.assertRaises(ValueError):
                publish.download(dict(bundle, size=6))

    def archive(self, extra=None, omit=None, mode=stat.S_IFREG):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            files = {"index.html": "./src/app.js ./src/style.css ./src/theme.js",
                     "LICENSE": "MIT", "src/theme.js": "ok", "src/style.css": "ok",
                     "src/app.js": "./chunk-TEST0001.js ./demo-project-TEST0002.js",
                     "src/chunk-TEST0001.js": "ok", "src/demo-project-TEST0002.js": "ok"}
            for name, body in files.items():
                if name != omit:
                    archive.writestr(name, body)
            if extra:
                entry = zipfile.ZipInfo(extra)
                entry.external_attr = mode << 16
                archive.writestr(entry, "/etc/passwd")
        return stream.getvalue()

    def test_reject_links_extra_files_wrong_chunks_and_path_traversal(self):
        for data in [self.archive("../escape"), self.archive("src/../../escape"),
                     self.archive(".git/config"), self.archive("/index.html"),
                     self.archive("version.json"), self.archive("src/core.js"),
                     self.archive(omit="src/theme.js"),
                     self.archive("src/app.js", "src/app.js", stat.S_IFLNK),
                     self.archive("src/chunk-TEST9999.js", "src/chunk-TEST0001.js")]:
            with tempfile.TemporaryDirectory() as temp, self.assertRaises(ValueError):
                publish.extract_static(data, Path(temp))
        with patch.object(publish, "LIMIT", 16), tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                publish.extract_static(self.archive(), Path(temp))

    def test_changed_artifact_identity_prevents_switch(self):
        bundle = self.eligible()
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(publish, "ROOT", Path(temp)), \
             patch.object(publish, "head", return_value=SHA), \
             patch.object(publish, "eligible", side_effect=[bundle, dict(bundle, artifact=6)]), \
             patch.object(publish, "download", return_value=self.archive()):
            publish.publish()
            self.assertFalse((Path(temp) / "current").is_symlink())
            self.assertEqual(list((Path(temp) / "releases").iterdir()), [])

    def test_success_checks_all_files_and_short_circuits_same_commit(self):
        bundle = self.eligible()
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(publish, "ROOT", Path(temp)), \
             patch.object(publish, "head", return_value=SHA), \
             patch.object(publish, "eligible", return_value=bundle) as gate, \
             patch.object(publish, "download", return_value=self.archive()):
            current = Path(temp) / "current"

            def read(url, *args):
                name = url.removeprefix("http://127.0.0.1:4096/") or "index.html"
                return (current / name).read_bytes()

            with patch.object(publish, "read", side_effect=read) as check:
                publish.publish()
                publish.publish()
                self.assertEqual(check.call_count, 8)
                self.assertEqual(gate.call_count, 2)

    def test_failed_http_check_restores_previous_release(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old = root / "releases" / ("b" * 40)
            old.mkdir(parents=True)
            (root / "current").symlink_to(old)
            with patch.object(publish, "ROOT", root), \
                 patch.object(publish, "head", return_value=SHA), \
                 patch.object(publish, "eligible", return_value=dict(artifact=4, commit=SHA)), \
                 patch.object(publish, "download", return_value=self.archive()), \
                 patch.object(publish, "read", return_value=b"wrong version"):
                with self.assertRaises(ValueError):
                    publish.publish()
            self.assertEqual((root / "current").resolve(), old.resolve())

    def test_changed_main_during_download_keeps_current_release(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old = root / "releases" / ("b" * 40)
            old.mkdir(parents=True)
            (root / "current").symlink_to(old)
            with patch.object(publish, "ROOT", root), \
                 patch.object(publish, "head", side_effect=[SHA, "c" * 40]), \
                 patch.object(publish, "eligible", return_value=dict(artifact=4, commit=SHA)), \
                 patch.object(publish, "download", return_value=self.archive()):
                publish.publish()
            self.assertEqual((root / "current").resolve(), old.resolve())

    def test_pending_ci_is_throttled_but_new_main_is_checked_immediately(self):
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(publish, "ROOT", Path(temp)), \
             patch.object(publish, "head", side_effect=[SHA, SHA, "b" * 40]), \
             patch.object(publish, "eligible", return_value=False) as check:
            publish.publish()
            publish.publish()
            self.assertEqual(check.call_count, 1)
            publish.publish()
            self.assertEqual(check.call_count, 2)


if __name__ == "__main__":
    unittest.main()
