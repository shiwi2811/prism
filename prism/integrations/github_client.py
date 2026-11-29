"""GitHub REST client: read pull requests and post pending (draft) reviews.

By design this class has no method that merges, pushes, edits files or changes
branches. The token it uses is also scoped so GitHub refuses such calls (QA-SE-01).
"""
from __future__ import annotations

import io
import logging
import tarfile
import time
from pathlib import Path

import httpx

from prism.domain import ChangedFile, Diff, DraftReview, PullRequest, parse_patch
from prism.persistence.redact import redact_text

log = logging.getLogger(__name__)

API = "https://api.github.com"


class GitHubError(Exception):
    """Base class for GitHub failures shown to the developer."""


class GitHubUnavailable(GitHubError):
    """GitHub could not be reached (network error or 5xx) even after a retry."""


class PRNotFound(GitHubError):
    pass


class GitHubRefused(GitHubError):
    """GitHub answered but refused the request (e.g. 401/403/422)."""

    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub refused the request (HTTP {status}): {message}")
        self.status = status


class GitHubClient:
    token_scope = "pull_requests:write, contents:read, statuses:read (no merge, no push)"

    def __init__(self, token: str, owner: str, repo: str, http: httpx.Client | None = None,
                 retries: int = 1, backoff: float = 1.0):
        self._token = token
        self.owner = owner
        self.repo = repo
        self.retries = retries
        self.backoff = backoff
        self._http = http or httpx.Client(timeout=30, follow_redirects=True)
        self.calls: list[dict] = []  # (method, path, status) for tracing

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    def _headers(self, accept: str = "application/vnd.github+json") -> dict:
        return {"Authorization": f"Bearer {self._token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        """Send a request; retry once on network errors and 5xx (FR-03)."""
        url = path if path.startswith("http") else f"{API}{path}"
        attempts = self.retries + 1
        last_error = ""
        for attempt in range(1, attempts + 1):
            try:
                resp = self._http.request(method, url, headers=self._headers(kwargs.pop("accept", "application/vnd.github+json")), **kwargs)
            except httpx.TransportError as exc:
                last_error = f"{exc.__class__.__name__}: {exc}"
                self.calls.append({"method": method, "path": path, "status": None, "attempt": attempt, "error": last_error})
            else:
                self.calls.append({"method": method, "path": path, "status": resp.status_code, "attempt": attempt})
                if resp.status_code < 500:
                    return resp
                last_error = f"HTTP {resp.status_code}"
            if attempt < attempts:
                log.warning("GitHub %s %s failed (%s); retrying once", method, path, last_error)
                time.sleep(self.backoff * attempt)
        raise GitHubUnavailable(redact_text(f"GitHub API unavailable after {attempts} attempts: {last_error}"))

    @staticmethod
    def _message(resp: httpx.Response) -> str:
        try:
            return redact_text(str(resp.json().get("message", resp.text[:200])))
        except ValueError:
            return redact_text(resp.text[:200])

    # ------------------------------------------------------------------ read
    def get_pr(self, number: int) -> PullRequest:
        """Fetch the PR, its changed files (diff) and CI status (FR-02)."""
        base = f"/repos/{self.owner}/{self.repo}/pulls/{number}"
        resp = self._request("GET", base)
        if resp.status_code == 404:
            raise PRNotFound(f"PR #{number} not found in {self.full_name}")
        if resp.status_code >= 400:
            raise GitHubRefused(resp.status_code, self._message(resp))
        data = resp.json()
        files: list[ChangedFile] = []
        page = 1
        while True:
            fr = self._request("GET", f"{base}/files", params={"per_page": 100, "page": page})
            if fr.status_code >= 400:
                raise GitHubRefused(fr.status_code, self._message(fr))
            batch = fr.json()
            files += [ChangedFile(filename=f["filename"], status=f["status"], additions=f.get("additions", 0),
                                  deletions=f.get("deletions", 0), patch=f.get("patch", "")) for f in batch]
            if len(batch) < 100:
                break
            page += 1
        hunks = [h for f in files for h in parse_patch(f.filename, f.patch)]
        return PullRequest(
            repo=self.full_name, number=number, title=data.get("title", ""), body=data.get("body") or "",
            state=data.get("state", "open"), merged=bool(data.get("merged")),
            head_sha=data["head"]["sha"], head_ref=data["head"]["ref"], base_ref=data["base"]["ref"],
            files=files, ci_status=self.get_ci_status(data["head"]["sha"]), diff=Diff(hunks=hunks),
        )

    def get_ci_status(self, sha: str) -> str:
        """Combined commit status for the head commit ("none" when no CI reports exist)."""
        resp = self._request("GET", f"/repos/{self.owner}/{self.repo}/commits/{sha}/status")
        if resp.status_code >= 400:
            return f"unavailable (HTTP {resp.status_code})"
        data = resp.json()
        if not data.get("total_count"):
            return "none"
        return data.get("state", "unknown")

    def download_tree(self, sha: str, dest_root: Path) -> Path:
        """Download the repository at `sha` (tarball, Contents: read) so tools can run on it."""
        dest = Path(dest_root) / f"{self.repo}-{sha[:12]}"
        if (dest / ".complete").exists():
            return dest
        resp = self._request("GET", f"/repos/{self.owner}/{self.repo}/tarball/{sha}")
        if resp.status_code >= 400:
            raise GitHubRefused(resp.status_code, self._message(resp))
        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(resp.content), mode="r:gz") as tar:
            for member in tar.getmembers():
                parts = Path(member.name).parts[1:]  # drop the "<owner>-<repo>-<sha>/" prefix
                if not parts or member.issym() or member.islnk() or ".." in parts:
                    continue
                member.name = str(Path(*parts))
                tar.extract(member, dest, filter="data")
        (dest / ".complete").write_text(sha)
        return dest

    # ------------------------------------------------------------------ write (review only)
    def post_draft_review(self, review: DraftReview) -> dict:
        """Create a PENDING review (no `event`) with one RIGHT-side line comment per finding."""
        payload = {
            "commit_id": review.head_sha or None,
            "body": review.summary,
            "comments": [{"path": c.file, "line": c.line, "side": "RIGHT", "body": c.body} for c in review.comments],
        }
        if not payload["commit_id"]:
            payload.pop("commit_id")
        resp = self._request("POST", f"/repos/{self.owner}/{self.repo}/pulls/{review.pr_number}/reviews", json=payload)
        if resp.status_code >= 400:
            raise GitHubRefused(resp.status_code, self._message(resp))
        data = resp.json()
        return {"id": data.get("id"), "state": data.get("state"), "url": data.get("html_url")}
