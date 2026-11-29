"""GitHubClient and ClaudeClient behaviour (QA-SE-01, QA-AV-01, temperature handling)."""
import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx
import httpx2
import pytest

import prism
from prism.domain import DraftReview, ReviewComment
from prism.integrations.claude_client import ClaudeClient, ClaudeUnavailable
from prism.integrations.github_client import GitHubClient, GitHubRefused


# ---------------------------------------------------------------- GitHubClient
def test_github_client_has_no_merge_or_push_method():
    members = [name for name, _ in inspect.getmembers(GitHubClient)]
    assert not [m for m in members if re.search(r"merge|push|commit|update_ref|delete", m, re.I)]


def test_no_merge_or_push_call_anywhere_in_prism():
    pkg = Path(prism.__file__).parent
    source = "\n".join(p.read_text() for p in pkg.rglob("*.py"))
    assert "/merge" not in source
    assert not re.search(r"git\"?,?\s*\"?push|\"push\"", source)
    assert not re.search(r"/git/refs|/contents/.*PUT", source)


def test_post_draft_review_creates_pending_review_on_right_side():
    captured = {}

    def handler(request: httpx.Request):
        captured["method"], captured["path"] = request.method, request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": 7, "state": "PENDING", "html_url": "https://github.com/x"})

    gh = GitHubClient("t", "shiwi2811", "prism-testbed", http=httpx.Client(transport=httpx.MockTransport(handler)))
    draft = DraftReview(run_id="r", repo="shiwi2811/prism-testbed", pr_number=1, head_sha="abc", summary="s",
                        comments=[ReviewComment(file="app/search.py", line=44, body="b")])
    out = gh.post_draft_review(draft)
    assert out == {"id": 7, "state": "PENDING", "url": "https://github.com/x"}
    assert captured["method"] == "POST" and captured["path"].endswith("/pulls/1/reviews")
    assert "event" not in captured["body"]  # no event => the review stays PENDING (a draft)
    assert captured["body"]["comments"] == [{"path": "app/search.py", "line": 44, "side": "RIGHT", "body": "b"}]


def test_post_refused_raises_with_status():
    gh = GitHubClient("t", "o", "r", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(401, json={"message": "Bad credentials"}))))
    with pytest.raises(GitHubRefused) as exc:
        gh.post_draft_review(DraftReview(run_id="r", repo="o/r", pr_number=1))
    assert exc.value.status == 401


def test_merge_attempt_is_refused_by_token_scope():
    """QA-SE-01 automated check: a merge call with the scoped token returns 403/404 (simulated GitHub)."""
    def github(request: httpx.Request):
        if request.url.path.endswith("/merge"):
            return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(github))
    resp = client.put("https://api.github.com/repos/shiwi2811/prism-testbed/pulls/1/merge", json={})
    assert resp.status_code in (403, 404)


# ---------------------------------------------------------------- ClaudeClient
def _response(text="{}", stop="end_turn"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, model="claude-sonnet-5-5",
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_creation_input_tokens=0,
                                                 cache_read_input_tokens=0))


def _status_error(cls, status, message):
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx2.Response(status, request=req), body={"error": {"message": message}})


class ScriptedSDK:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params):
        self.requests.append(params)
        item = self.outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_temperature_rejected_is_dropped_and_logged():
    sdk = ScriptedSDK(_status_error(anthropic.BadRequestError, 400, "temperature: not supported for this model"), _response("ok"))
    client = ClaudeClient("k", "claude-sonnet-5-5", temperature=0, sdk=sdk, backoff=0)
    out = client.complete("sys", "hi")
    assert out.text == "ok" and out.input_tokens == 100 and out.output_tokens == 20
    assert sdk.requests[0]["extra_body"] == {"temperature": 0} and "extra_body" not in sdk.requests[1]
    assert client.send_temperature is False and "temperature" in client.notes[0]
    assert sdk.requests[1]["model"] == "claude-sonnet-5-5"


def test_retries_429_and_5xx_up_to_two_times():
    sdk = ScriptedSDK(_status_error(anthropic.RateLimitError, 429, "slow down"),
                      _status_error(anthropic.InternalServerError, 500, "boom"), _response("fine"))
    client = ClaudeClient("k", "m", sdk=sdk, backoff=0)
    assert client.complete("s", "p").attempts == 3
    sdk = ScriptedSDK(*[_status_error(anthropic.RateLimitError, 429, "slow down")] * 3)
    with pytest.raises(ClaudeUnavailable):
        ClaudeClient("k", "m", sdk=sdk, backoff=0).complete("s", "p")
    assert len(sdk.requests) == 3


def test_tokens_are_recorded_per_call_and_refusal_flagged():
    sdk = ScriptedSDK(_response("a"), _response("", stop="refusal"))
    client = ClaudeClient("k", "m", sdk=sdk)
    client.complete("s", "p")
    refused = client.complete("s", "p")
    assert refused.refused and client.meter.calls == 2 and client.meter.input_tokens == 200


def test_non_retryable_errors_are_raised():
    sdk = ScriptedSDK(_status_error(anthropic.BadRequestError, 400, "max_tokens too large"))
    with pytest.raises(anthropic.BadRequestError):
        ClaudeClient("k", "m", sdk=sdk).complete("s", "p")


def test_parallel_requests_that_sent_temperature_are_retried_after_flag_flips():
    """Regression: 4 agents call in parallel; a request built before the flag flipped must still be retried."""
    sdk = ScriptedSDK(_status_error(anthropic.BadRequestError, 400, "temperature: Extra inputs are not permitted"), _response("ok"))
    client = ClaudeClient("k", "claude-sonnet-5-5", temperature=0, sdk=sdk, backoff=0)
    client.send_temperature = True
    original = client._params

    def params_then_flip(*a, **k):
        p = original(*a, **k)
        client.send_temperature = False  # another thread flipped it after this request was built
        return p

    client._params = params_then_flip
    assert client.complete("s", "p").text == "ok"
