"""ReviewWorkflow: the review pipeline as a LangGraph StateGraph.

fetch -> split -> chunk -> (SecurityAgent | MaintainabilityAgent | TestAgent | PerformanceAgent in parallel)
      -> verify -> [revise -> verify] -> aggregate -> END

Schema failures get one REVISE; a second failure ESCALATEs. The verifier's >50%-rejected
rule gets one agent retry; a second failure ESCALATEs. An escalated run still saves a
draft of whatever was verified, so nothing is lost (QA-AV-01).
"""
from __future__ import annotations

import operator
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, TypedDict

import anthropic
from langgraph.graph import END, START, StateGraph

from prism.agents.aggregator import Aggregator
from prism.agents.reviewers import ReviewerAgent, default_team
from prism.domain import (
    DraftReview,
    Finding,
    Outcome,
    PullRequest,
    ReviewRun,
    RunStatus,
    ToolResult,
    VerificationResult,
)
from prism.integrations.claude_client import ClaudeClient, ClaudeUnavailable, Completion
from prism.orchestration.orchestrator import Orchestrator, OutputInvalid, estimate_tokens
from prism.persistence.redact import redact_text
from prism.persistence.trace_logger import TraceLogger
from prism.verification.evidence_verifier import EvidenceVerifier

OUTPUT_ALLOWANCE = 4000  # tokens reserved for the answer when checking the run budget


def _merge(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


class ReviewState(TypedDict, total=False):
    pr: PullRequest
    workdir: str | None
    routes: dict  # agent name -> list of chunks (list[list[Hunk]])
    findings: Annotated[dict, _merge]  # agent name -> list[Finding] (schema-valid, not yet verified)
    tool_results: Annotated[dict, _merge]  # agent name -> list[ToolResult]
    escalations: Annotated[list, operator.add]
    not_reviewed: Annotated[list, operator.add]
    round: int
    verification: VerificationResult
    draft: DraftReview


@dataclass
class RunContext:
    run_id: str
    budget: int
    input_tokens: int = 0
    output_tokens: int = 0
    prompts: list[str] = field(default_factory=list)  # kept for the privacy test (QA-PR-01)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, c: Completion) -> None:
        with self.lock:
            self.input_tokens += c.input_tokens
            self.output_tokens += c.output_tokens

    @property
    def spent(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class WorkflowResult:
    draft: DraftReview
    verified: list[Finding]
    verification: VerificationResult | None
    escalations: list[str]
    input_tokens: int
    output_tokens: int
    duration_s: float
    prompts: list[str]


class ReviewWorkflow:
    def __init__(self, claude: ClaudeClient, trace: TraceLogger, github=None, agents: list[ReviewerAgent] | None = None,
                 run_token_budget: int = 200_000, chunk_token_limit: int = 12_000,
                 workspace_root: Path | None = None, aggregator: Aggregator | None = None):
        self.claude = claude
        self.trace = trace
        self.github = github
        self.agents = agents or default_team(claude)
        self.orchestrator = Orchestrator(self.agents, chunk_token_limit)
        self.run_token_budget = run_token_budget
        self.workspace_root = workspace_root
        self.aggregator = aggregator or Aggregator(claude)

    # ================================================================== public
    def run(self, pr: PullRequest, run: ReviewRun, workdir: Path | None = None) -> WorkflowResult:
        ctx = RunContext(run_id=run.run_id, budget=self.run_token_budget)
        started = time.monotonic()
        graph = self._build_graph(ctx, run)
        final = graph.invoke({"pr": pr, "workdir": str(workdir) if workdir else None, "round": 0,
                              "findings": {}, "tool_results": {}, "escalations": [], "not_reviewed": []})
        v = final.get("verification")
        return WorkflowResult(draft=final["draft"], verified=v.verified if v else [], verification=v,
                              escalations=final.get("escalations", []), input_tokens=ctx.input_tokens,
                              output_tokens=ctx.output_tokens, duration_s=round(time.monotonic() - started, 2),
                              prompts=ctx.prompts)

    # ================================================================== graph
    def _build_graph(self, ctx: RunContext, run: ReviewRun):
        emit = lambda type_, agent="orchestrator", **data: self.trace.emit(ctx.run_id, type_, agent, **data)  # noqa: E731
        verifier = EvidenceVerifier(log=lambda t, d: emit(t, agent="EvidenceVerifier", **d))
        agents = {a.name: a for a in self.agents}

        def fetch(state: ReviewState):
            pr = state["pr"]
            workdir = state.get("workdir")
            if workdir is None and self.github is not None and self.workspace_root is not None and pr.head_sha:
                try:
                    workdir = str(self.github.download_tree(pr.head_sha, self.workspace_root))
                except Exception as exc:  # noqa: BLE001 - tools then run without a workspace
                    emit("workspace_error", error=str(exc))
            if workdir:
                contents = {}
                for f in pr.diff.files():
                    path = Path(workdir) / f
                    if path.is_file():
                        contents[f] = path.read_text(encoding="utf-8", errors="replace")
                pr = pr.model_copy(update={"diff": pr.diff.model_copy(update={"file_contents": contents})})
            emit("pr_fetched", repo=pr.repo, pr_number=pr.number, head_sha=pr.head_sha, ci_status=pr.ci_status,
                 files=[f.filename for f in pr.files], changed_lines=pr.changed_lines, workspace=bool(workdir))
            return {"pr": pr, "workdir": workdir}

        def split(state: ReviewState):
            hunks = state["pr"].diff.hunks
            routes = self.orchestrator.route(hunks)
            emit("split", hunks=len(hunks), routed={k: len(v) for k, v in routes.items()},
                 skipped_non_python=sorted({h.file for h in hunks if not h.file.endswith(".py")}))
            return {"routes": routes}

        def chunk(state: ReviewState):
            chunked = {name: self.orchestrator.chunk(hunks) for name, hunks in state["routes"].items()}
            emit("chunked", chunks={k: len(v) for k, v in chunked.items()}, chunk_token_limit=self.orchestrator.chunk_token_limit)
            return {"routes": chunked}

        def make_agent_node(agent: ReviewerAgent):
            def node(state: ReviewState):
                return self._run_agent(agent, state, ctx, emit)
            return node

        def verify(state: ReviewState):
            all_findings = [f for name in agents for f in state["findings"].get(name, [])]
            tools = [r for name in agents for r in state["tool_results"].get(name, [])]
            final_round = state.get("round", 0) >= 1
            result = verifier.verify_all(all_findings, state["pr"].diff, tools, final_round=final_round)
            out: dict = {"verification": result}
            if result.outcome == Outcome.ESCALATE:
                reason = f"Evidence Verifier: {', '.join(result.agents_to_revise)} still had >50% of findings rejected after one retry"
                emit("escalate", reason=reason)
                out["escalations"] = [reason]
            return out

        def after_verify(state: ReviewState) -> str:
            v = state["verification"]
            return "revise" if v.outcome == Outcome.REVISE and state.get("round", 0) == 0 else "aggregate"

        def revise(state: ReviewState):
            v = state["verification"]
            updates: dict = {"round": 1, "findings": {}}
            for name in v.agents_to_revise:
                rejected = [r for r in v.rejected if r.finding.agent == name]
                feedback = "The Evidence Verifier rejected more than half of your findings:\n" + "\n".join(
                    f"- {r.finding.file}:{r.finding.line} ({r.reason.value}): evidence {r.finding.evidence!r}" for r in rejected
                ) + "\nOnly report lines that appear in the hunks, with evidence copied exactly from that line."
                emit("revise_request", agent=name, rejected=len(rejected))
                result = self._run_agent(agents[name], state, ctx, emit, feedback=feedback, reuse_tools=True)
                updates["findings"].update(result.get("findings", {}))
                updates.setdefault("escalations", []).extend(result.get("escalations", []))
                updates.setdefault("not_reviewed", []).extend(result.get("not_reviewed", []))
            return updates

        def aggregate(state: ReviewState):
            v = state["verification"]
            pr = state["pr"]
            checks = []
            for name in agents:
                for r in state["tool_results"].get(name, []):
                    checks.append(f"{name}: {r.tool_name}" + (f" (unavailable: {r.error})" if r.error else ""))
                if not state["tool_results"].get(name):
                    checks.append(f"{name}: no hunks routed")
            draft = DraftReview(run_id=ctx.run_id, repo=pr.repo, pr_number=pr.number, head_sha=pr.head_sha,
                                checks_run=checks, not_reviewed=list(dict.fromkeys(state.get("not_reviewed", []))),
                                escalation_reason="; ".join(state.get("escalations", [])) or None)
            draft = self.aggregator.merge(v.verified, draft)
            if self.aggregator.last_completion is not None:
                ctx.add(self.aggregator.last_completion)
                emit("claude_call", agent="Aggregator", purpose="summary",
                     input_tokens=self.aggregator.last_completion.input_tokens,
                     output_tokens=self.aggregator.last_completion.output_tokens)
                self.aggregator.last_completion = None
            emit("handoff", agent="Aggregator", to="RunRepository", draft_id=draft.draft_id,
                 findings=[m.model_dump(mode="json") for m in draft.findings],
                 conflicts=[c.model_dump(mode="json") for c in draft.conflicts])
            return {"draft": draft}

        g = StateGraph(ReviewState)
        g.add_node("fetch", fetch)
        g.add_node("split", split)
        g.add_node("chunk", chunk)
        for a in self.agents:
            g.add_node(a.name, make_agent_node(a))
        g.add_node("verify", verify)
        g.add_node("revise", revise)
        g.add_node("aggregate", aggregate)
        g.add_edge(START, "fetch")
        g.add_edge("fetch", "split")
        g.add_edge("split", "chunk")
        for a in self.agents:
            g.add_edge("chunk", a.name)  # fan out: the four agents run in parallel
        g.add_edge([a.name for a in self.agents], "verify")  # fan in
        g.add_conditional_edges("verify", after_verify, {"revise": "revise", "aggregate": "aggregate"})
        g.add_edge("revise", "verify")
        g.add_edge("aggregate", END)
        return g.compile()

    # ================================================================== one agent
    def _run_agent(self, agent: ReviewerAgent, state: ReviewState, ctx: RunContext, emit,
                   feedback: str | None = None, reuse_tools: bool = False) -> dict:
        pr: PullRequest = state["pr"]
        chunks = state["routes"].get(agent.name, [])
        if not chunks:
            emit("agent_skipped", agent=agent.name, reason="no hunks routed")
            return {"findings": {agent.name: []}, "tool_results": {agent.name: []}}
        files = sorted({h.file for c in chunks for h in c})
        changed = {f: set().union(*(h.changed_lines() for h in pr.diff.hunks_for(f))) for f in files}
        emit("handoff", agent="Orchestrator", to=agent.name, files=files, chunks=len(chunks),
             hunks=[{"file": h.file, "start_line": h.start_line, "end_line": h.end_line} for c in chunks for h in c],
             revision=bool(feedback))

        if reuse_tools and state["tool_results"].get(agent.name) is not None:
            tool_results: list[ToolResult] = state["tool_results"][agent.name]
        else:
            workdir = Path(state["workdir"]) if state.get("workdir") else None
            tool_results = agent.run_tools(files, workdir, changed)
            for r in tool_results:
                emit("tool_call", agent=agent.name, tool=r.tool_name, files=files, issues=len(r.issues),
                     error=r.error, output=r.issues[:50])

        findings: list[Finding] = []
        escalations: list[str] = []
        not_reviewed: list[str] = []
        for index, chunk in enumerate(chunks):
            label = ", ".join(sorted({f"{h.file}:{h.start_line}-{h.end_line}" for h in chunk}))
            prompt_estimate = estimate_tokens(agent.system_prompt() + agent.build_prompt(chunk, tool_results, pr.title, feedback))
            if ctx.spent + prompt_estimate + OUTPUT_ALLOWANCE > ctx.budget:
                not_reviewed.append(f"{agent.name}: {label}")
                emit("chunk_skipped", agent=agent.name, chunk=index, reason="run token budget reached",
                     spent=ctx.spent, budget=ctx.budget)
                continue
            attempt_feedback = feedback
            for attempt in (1, 2):
                try:
                    completion, prompt = agent.review(chunk, tool_results, pr.title, attempt_feedback)
                except (ClaudeUnavailable, anthropic.APIError) as exc:
                    # One agent's API failure escalates the run but must not stop the other agents.
                    kind = "unavailable" if isinstance(exc, ClaudeUnavailable) else f"error {exc.__class__.__name__}"
                    reason = f"{agent.name}: Claude API {kind} ({redact_text(str(exc))[:300]})"
                    emit("escalate", agent=agent.name, reason=reason)
                    escalations.append(reason)
                    break
                ctx.add(completion)
                ctx.prompts.append(prompt)
                emit("claude_call", agent=agent.name, chunk=index, attempt=attempt, input_tokens=completion.input_tokens,
                     output_tokens=completion.output_tokens, model=completion.model, stop_reason=completion.stop_reason,
                     output=completion.text[:4000])
                try:
                    if completion.refused:
                        raise OutputInvalid("the model declined to answer (refusal)")
                    parsed = self.orchestrator.validate(completion.text, agent)
                except OutputInvalid as exc:
                    emit("validation", agent=agent.name, chunk=index, attempt=attempt, valid=False, error=str(exc))
                    if attempt == 1:
                        emit("revise_request", agent=agent.name, chunk=index, reason="schema")
                        attempt_feedback = (feedback + "\n" if feedback else "") + f"Schema error: {exc}"
                        continue
                    reason = f"{agent.name}: output failed the Finding schema twice ({exc})"
                    emit("escalate", agent=agent.name, reason=reason)
                    escalations.append(reason)
                    break
                emit("validation", agent=agent.name, chunk=index, attempt=attempt, valid=True, findings=len(parsed))
                findings += parsed
                break
        emit("handoff", agent=agent.name, to="EvidenceVerifier", findings=[f.model_dump(mode="json") for f in findings])
        return {"findings": {agent.name: findings}, "tool_results": {agent.name: tool_results},
                "escalations": escalations, "not_reviewed": not_reviewed}


def finalize_run(run: ReviewRun, result: WorkflowResult) -> ReviewRun:
    """Copy workflow results onto the run record."""
    run.input_tokens = result.input_tokens
    run.output_tokens = result.output_tokens
    run.duration_s = result.duration_s
    run.draft_id = result.draft.draft_id
    if result.escalations:
        run.escalate("; ".join(result.escalations))
    else:
        run.status = RunStatus.AWAITING_APPROVAL
    return run
