"""Fake Claude and GitHub clients: recorded responses, no network, no cost."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from prism.domain import ChangedFile, Diff, PullRequest, parse_patch
from prism.integrations.claude_client import ClaudeUnavailable, Completion, UsageMeter
from prism.integrations.github_client import GitHubRefused, GitHubUnavailable, PRNotFound

FIXTURES = Path(__file__).parent / "fixtures"
RESPONSES = json.loads((FIXTURES / "claude_responses.json").read_text())
PR1 = json.loads((FIXTURES / "pr1.json").read_text())

AGENT_MARKERS = {
    "You are the SecurityAgent": "SecurityAgent",
    "You are the MaintainabilityAgent": "MaintainabilityAgent",
    "You are the TestAgent": "TestAgent",
    "You are the PerformanceAgent": "PerformanceAgent",
    "summary paragraph of a pull request review": "Aggregator",
    "Review the whole diff": "BaselineReviewer",
}


class FakeClaude:
    """Returns scripted responses per agent. script[agent] is a list; the last item repeats."""

    def __init__(self, script: dict[str, list] | None = None, tokens: tuple[int, int] = (1000, 200)):
        self.script = {agent: [r["valid"]] for agent, r in RESPONSES.items()}
        for agent, items in (script or {}).items():
            self.script[agent] = [RESPONSES[agent].get(i, i) if isinstance(i, str) else i for i in items]
        self.calls: list[dict] = []
        self.tokens = tokens
        self.meter = UsageMeter()
        self.notes: list[str] = []
        self.send_temperature = False
        self._lock = threading.Lock()
        self.model = "fake-claude"

    def agent_for(self, system: str) -> str:
        return next(name for marker, name in AGENT_MARKERS.items() if marker in system)

    def complete(self, system: str, prompt: str, max_tokens: int = 8000) -> Completion:
        agent = self.agent_for(system)
        with self._lock:
            n = sum(1 for c in self.calls if c["agent"] == agent)
            self.calls.append({"agent": agent, "prompt": prompt, "system": system})
        items = self.script[agent]
        item = items[min(n, len(items) - 1)]
        if isinstance(item, Exception):
            raise item
        c = Completion(text=item, input_tokens=self.tokens[0], output_tokens=self.tokens[1], model=self.model,
                       stop_reason="end_turn")
        self.meter.add(c)
        return c

    def calls_for(self, agent: str) -> list[dict]:
        return [c for c in self.calls if c["agent"] == agent]


def pr_from_fixture(data: dict = PR1, state: str = "open", repo: str = "shiwi2811/prism-testbed") -> PullRequest:
    files = [ChangedFile(**f) for f in data["files"]]
    hunks = [h for f in files for h in parse_patch(f.filename, f.patch)]
    return PullRequest(repo=repo, number=data["number"], title=data["title"], state=state, head_sha=data["head_sha"],
                       head_ref="feature/search-by-tag", files=files, ci_status="none", diff=Diff(hunks=hunks))


class FakeGitHub:
    full_name = "shiwi2811/prism-testbed"

    def __init__(self, prs: dict[int, PullRequest] | None = None, post_error: Exception | None = None,
                 unavailable: bool = False):
        self.prs = prs if prs is not None else {1: pr_from_fixture()}
        self.post_error = post_error
        self.unavailable = unavailable
        self.posted: list = []
        self.calls: list[dict] = []

    def get_pr(self, number: int) -> PullRequest:
        self.calls.append({"method": "GET", "path": f"/pulls/{number}"})
        if self.unavailable:
            raise GitHubUnavailable("GitHub API unavailable after 2 attempts: HTTP 503")
        if number not in self.prs:
            raise PRNotFound(f"PR #{number} not found in {self.full_name}")
        return self.prs[number]

    def download_tree(self, sha: str, dest_root: Path) -> Path:
        dest = Path(dest_root) / f"tree-{sha[:8]}"
        for name, text in PR1["tree"].items():
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return dest

    def post_draft_review(self, review) -> dict:
        if self.post_error is not None:
            raise self.post_error
        self.posted.append(review.model_copy(deep=True))
        return {"id": 1000 + len(self.posted), "state": "PENDING", "url": f"https://github.com/{self.full_name}/pull/{review.pr_number}#pullrequestreview-{1000 + len(self.posted)}"}


def expired_token_error() -> GitHubRefused:
    return GitHubRefused(401, "Bad credentials")


def claude_down() -> ClaudeUnavailable:
    return ClaudeUnavailable("Claude API failed after 3 attempts: RateLimitError")
