#!/usr/bin/env python3
"""Publish verified CI bundles without building or executing repository code."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO_ID = 1392055593
LIMIT = 32 * 1024 * 1024
API = "https://api.github.com"
REPO = "Fantastair/FantasyPerf"
ROOT = Path(os.environ.get("FANTASYPERF_ROOT", "/srv/fantasyperf"))
TOKEN = Path(os.environ.get("FANTASYPERF_TOKEN", "/etc/fantasyperf/github-read.token"))
REQUIRED_JOBS = {"checks", "verify"} | {
    f"browser ({browser}, {shard}/2)"
    for browser in ("chromium", "firefox", "webkit") for shard in (1, 2)
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


HTTP = urllib.request.build_opener(NoRedirect())


def read(request, limit=LIMIT, timeout=60):
    with HTTP.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise ValueError("Unexpected HTTP status")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Response exceeds limit")
    return data


def api(path):
    request = urllib.request.Request(f"{API}/repos/{REPO}/{path}", headers={
        "User-Agent": "FantasyPerf-deploy", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"})
    request.add_unredirected_header("Authorization", "Bearer " + TOKEN.read_text().strip())
    return read(request)


def get(path):
    return json.loads(api(path))


def download(bundle):
    try:
        data = api(f"actions/artifacts/{bundle['artifact']}/zip")
    except urllib.error.HTTPError as error:
        if error.code != 302:
            raise
        location = error.headers.get("Location", "")
        error.close()
        url = urllib.parse.urlsplit(location)
        if (url.scheme != "https" or url.username is not None or url.port not in (None, 443)
                or url.fragment or not url.hostname or not url.hostname.endswith(
                    (".blob.core.windows.net", ".actions.githubusercontent.com", ".objects.githubusercontent.com"))):
            raise ValueError("Unexpected artifact redirect")
        # The signed URL needs neither the API token nor any further redirects.
        try:
            data = read(urllib.request.Request(location, headers={"User-Agent": "FantasyPerf-deploy"}))
        except Exception:
            # Never include the signed query in a traceback or the service log.
            raise ValueError("Signed artifact download failed") from None
    if (len(data) != bundle["size"] or
            "sha256:" + hashlib.sha256(data).hexdigest() != bundle["digest"]):
        raise ValueError("Artifact size or SHA-256 mismatch")
    return data


def head():
    # Git polling does not consume GitHub's anonymous REST API quota.
    result = subprocess.run(
        ["git", "-c", "credential.helper=", "ls-remote",
         f"https://github.com/{REPO}.git", "refs/heads/main"],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": "/dev/null"},
        check=True, capture_output=True, text=True, timeout=30,
    )
    match = re.fullmatch(r"([0-9a-f]{40})\s+refs/heads/main\s*", result.stdout)
    if not match:
        raise ValueError("Invalid main ref")
    return match.group(1)


def positive(number):
    return type(number) is int and number > 0


def eligible(sha):
    """Resolve a specific bundle from the newest successful main push run."""
    page = get(f"actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={sha}&per_page=100")
    if page["total_count"] != len(page["workflow_runs"]):
        return None
    runs = [r for r in page["workflow_runs"] if
            r["head_sha"] == sha and r["event"] == "push" and
            r["head_branch"] == "main" and
            r["path"].split("@", 1)[0] == ".github/workflows/ci.yml" and
            r.get("repository", {}).get("id") == REPO_ID and
            r.get("head_repository", {}).get("id") == REPO_ID and
            r["head_repository"]["full_name"].lower() == REPO.lower()]
    if not runs:
        return None
    run = max(runs, key=lambda r: r["id"])
    run_id, attempt = run["id"], run["run_attempt"]
    if (not positive(run_id) or not positive(attempt) or
            run.get("status") != "completed" or run.get("conclusion") != "success"):
        return None
    # A retry of failed shards can retain checks from an earlier attempt.
    page = get(f"actions/runs/{run_id}/jobs?filter=latest&per_page=100")
    jobs = page["jobs"]
    if (page["total_count"] != len(jobs) or len(jobs) != len(REQUIRED_JOBS)
            or {j["name"] for j in jobs} != REQUIRED_JOBS or not all(
                j.get("status") == "completed" and j.get("conclusion") == "success"
                and j.get("head_sha") == sha and j.get("run_id") == run_id
                and positive(j.get("run_attempt")) and j["run_attempt"] <= attempt for j in jobs)):
        return None
    build = next(j["run_attempt"] for j in jobs if j["name"] == "checks")
    name = f"fantasyperf-dist-{sha}-{run_id}-{build}"
    page = get(f"actions/runs/{run_id}/artifacts?name={name}&per_page=100")
    if page["total_count"] != 1 or len(page["artifacts"]) != 1:
        return None
    artifact = page["artifacts"][0]
    origin = artifact.get("workflow_run") or {}
    if (artifact.get("name") != name or artifact.get("expired") is not False
            or not positive(artifact.get("id")) or not positive(artifact.get("size_in_bytes"))
            or artifact["size_in_bytes"] > LIMIT
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact.get("digest") or "")
            or origin.get("id") != run_id or origin.get("head_sha") != sha
            or origin.get("head_branch") != "main" or origin.get("repository_id") != REPO_ID
            or origin.get("head_repository_id") != REPO_ID):
        return None
    return dict(commit=sha, run=run_id, attempt=attempt, build_attempt=build,
                artifact=artifact["id"], size=artifact["size_in_bytes"], digest=artifact["digest"])


def extract_static(data, destination):
    required = {"index.html", "LICENSE", "src/app.js", "src/theme.js", "src/style.css"}
    parts = {"chunk", "demo-project"}
    files = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        seen = set()
        for item in archive.infolist():
            name = item.filename
            mode = stat.S_IFMT(item.external_attr >> 16)
            if item.orig_filename != name or name in seen:
                raise ValueError("Invalid or duplicate entry")
            seen.add(name)
            if name == "src/" and not item.file_size and mode in (0, stat.S_IFDIR):
                continue
            if mode not in (0, stat.S_IFREG) or item.file_size <= 0:
                raise ValueError("Expected a nonempty regular file")
            if name in required:
                required.remove(name)
            else:
                match = re.fullmatch(r"src/(chunk|demo-project)-[A-Z0-9]{8}\.js", name)
                if not match or match[1] not in parts:
                    raise ValueError("Unexpected bundle entry")
                parts.remove(match[1])
            total += item.file_size
            if total > LIMIT:
                raise ValueError("Static site exceeds limit")
            content = archive.read(item)
            if len(content) != item.file_size:
                raise ValueError("Truncated file")
            files[name] = content
    if required or parts:
        raise ValueError("Incomplete bundle")
    for name in files:
        if name.startswith("src/"):
            entry = "src/app.js" if name.startswith(("src/chunk-", "src/demo-project-")) else "index.html"
            path = name if entry == "index.html" else name[4:]
            if ("./" + path).encode() not in files[entry]:
                raise ValueError("Missing asset reference")
    (destination / "src").mkdir(mode=0o755)
    for name, content in files.items():
        with (destination / name).open("xb") as output:
            output.write(content)
    return files


def check_http(files):
    for name, content in files.items():
        path = "" if name == "index.html" else name
        if read(f"http://127.0.0.1:4096/{path}", len(content), 10) != content:
            raise ValueError(f"HTTP deployment check failed for {name}")


def publish():
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / ".deploy.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sha = head()
        releases = ROOT / "releases"
        releases.mkdir(exist_ok=True)
        current = ROOT / "current"
        previous = current.resolve() if current.is_symlink() else None
        if previous and previous.parent == releases.resolve() and previous.name.split("-", 1)[0] == sha:
            return
        retry = ROOT / ".ci-retry.json"
        if retry.exists():
            state = json.loads(retry.read_text())
            if state.get("sha") == sha and time.time() < state.get("after", 0):
                return
        retry.write_text(json.dumps({"sha": sha, "after": time.time() + 120}))
        bundle = eligible(sha)
        if not bundle:
            print(f"Waiting for verified main CI artifact: {sha}")
            return
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=releases) as temp:
            staging = Path(temp)
            files = extract_static(download(bundle), staging)
            files["version.json"] = (json.dumps(bundle) + "\n").encode()
            (staging / "version.json").write_bytes(files["version.json"])
            if eligible(sha) != bundle or head() != sha:
                print("main, CI or artifact changed; keeping current release")
                return
            target = releases / f"{sha}-{bundle['artifact']}-{staging.name.removeprefix('.staging-')}"
            staging.chmod(0o755)
            staging.rename(target)
        pending = ROOT / ".current-next"
        pending.unlink(missing_ok=True)
        pending.symlink_to(target)
        pending.replace(current)
        try:
            check_http(files)
        except Exception:
            if previous is not None:
                pending.symlink_to(previous)
                pending.replace(current)
            else:
                current.unlink(missing_ok=True)
            raise
        print(f"Published {sha}; previous={previous}")
        retry.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        publish()
    except urllib.error.HTTPError as error:
        if error.code not in (403, 429):
            raise
        # Retain the current release and respect GitHub's rate-limit cooldown.
        retry = ROOT / ".ci-retry.json"
        if retry.exists():
            state = json.loads(retry.read_text())
            state["after"] = max(time.time() + int(error.headers.get("Retry-After", "120")),
                                 float(error.headers.get("X-RateLimit-Reset", "0")))
            retry.write_text(json.dumps(state))
        print(f"GitHub HTTP {error.code}; keeping current release and retrying later")
