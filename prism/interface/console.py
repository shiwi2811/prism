"""PRism review console (Streamlit, port 8501). It only talks to the FastAPI service.

Run: streamlit run prism/interface/console.py --server.port 8501
"""
from __future__ import annotations

import os
import time

import requests
import streamlit as st

API = os.environ.get("PRISM_API_URL", "http://127.0.0.1:8000")
REPO = f"{os.environ.get('GITHUB_OWNER', 'shiwi2811')}/{os.environ.get('GITHUB_REPO', 'prism-testbed')}"
SEVERITY_ICON = {"high": "🔴", "medium": "🟠", "low": "🟡"}
STATUS_ICON = {"IN_REVIEW": "⏳", "AWAITING_APPROVAL": "📝", "ESCALATED": "⚠️", "POSTED": "✅", "REJECTED": "🚫", "APPROVED": "👍"}

st.set_page_config(page_title="PRism review console", page_icon="🔎", layout="wide")


def api(method: str, path: str, **kwargs):
    try:
        resp = requests.request(method, f"{API}{path}", timeout=60, **kwargs)
    except requests.RequestException as exc:
        st.error(f"Cannot reach the PRism API at {API}: {exc}")
        st.stop()
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    return resp.status_code, body


def show_result(message: str, ok: bool = True) -> None:
    (st.success if ok else st.error)(message)


def open_draft(draft_id: str) -> None:
    """Button callback: runs before the rerun, so it may change the page selector's state."""
    st.session_state["draft_id"] = draft_id
    st.session_state["page"] = "Draft review"


# ------------------------------------------------------------------ pages
def page_start() -> None:
    st.header("Start review")
    with st.form("start"):
        repo = st.text_input("Repository", value=REPO)
        pr_number = st.number_input("PR number", min_value=1, value=1, step=1)
        submitted = st.form_submit_button("Start review", type="primary")
    if submitted:
        code, body = api("POST", "/reviews", json={"repo": repo, "pr_number": int(pr_number)})
        if code == 202:
            st.session_state["run_id"] = body["run_id"]
            show_result(f"Run {body['run_id']} created with status {body['status']}. Open the Runs page to follow it.")
        else:
            show_result(f"Review not started (HTTP {code}): {body.get('detail') if isinstance(body, dict) else body}", ok=False)


def describe(event: dict) -> str:
    d = event.get("data", {})
    t = event["type"]
    if t == "handoff":
        n = len(d.get("findings", [])) if "findings" in d else len(d.get("hunks", []))
        what = "findings" if "findings" in d else "hunks"
        return f"→ {d.get('to')}: {n} {what}"
    if t == "tool_call":
        return f"{d.get('tool')}: {d.get('issues')} issues" + (f" (error: {d.get('error')})" if d.get("error") else "")
    if t == "claude_call":
        return f"{d.get('input_tokens')} in / {d.get('output_tokens')} out tokens" + (f", attempt {d['attempt']}" if d.get("attempt") else "")
    if t == "validation":
        return f"valid, {d.get('findings')} findings" if d.get("valid") else f"INVALID: {d.get('error')}"
    if t == "verifier_rejected":
        f = d.get("finding", {})
        return f"rejected {f.get('file')}:{f.get('line')} ({d.get('reason')})"
    if t == "verifier_result":
        return f"{d.get('outcome')}: {d.get('verified')} verified, {d.get('rejected')} rejected"
    if t in ("escalate", "run_finished", "approval_decision", "review_posted", "publish_failed"):
        return ", ".join(f"{k}={v}" for k, v in d.items() if v not in (None, [], {}))[:200]
    return ", ".join(f"{k}={v}" for k, v in d.items() if isinstance(v, (str, int, float)))[:160]


def page_runs() -> None:
    st.header("Runs")
    code, runs = api("GET", "/runs")
    if code != 200 or not runs:
        st.info("No runs yet. Start a review first.")
        return
    st.dataframe(
        [{"run": r["run_id"], "PR": r["pr_number"], "status": f"{STATUS_ICON.get(r['status'], '')} {r['status']}",
          "created": r["created_at"], "tokens": r["input_tokens"] + r["output_tokens"], "time (s)": r["duration_s"]}
         for r in runs],
        hide_index=True, width="stretch",
    )
    ids = [r["run_id"] for r in runs]
    default = ids.index(st.session_state["run_id"]) if st.session_state.get("run_id") in ids else 0
    run_id = st.selectbox("Select a run", ids, index=default,
                          format_func=lambda i: f"{i} (PR #{next(r['pr_number'] for r in runs if r['run_id'] == i)})")
    st.session_state["run_id"] = run_id
    code, tr = api("GET", f"/runs/{run_id}/trace")
    run = tr["run"]
    cols = st.columns(4)
    cols[0].metric("Status", run["status"])
    cols[1].metric("PR", f"#{run['pr_number']}")
    cols[2].metric("Tokens", f"{run['input_tokens'] + run['output_tokens']:,}")
    cols[3].metric("Review time", f"{run['duration_s'] or 0:.0f}s")
    if run.get("escalation_reason"):
        st.warning(f"Escalated: {run['escalation_reason']}")
    if run["status"] == "IN_REVIEW":
        st.info("Review in progress. This page refreshes every 5 seconds.")
    if run.get("draft_id"):
        st.button("Open draft review", type="primary", on_click=open_draft, args=(run["draft_id"],))

    st.subheader("Trace timeline")
    if tr.get("error"):
        st.error(f"Trace error: {tr['error']}. Showing the run summary from SQLite instead.")
        st.json(run)
    else:
        code, raw = api("GET", f"/runs/{run_id}/trace", params={"format": "jsonl"})
        if code == 200:
            st.download_button("Download trace (JSONL)", data=raw if isinstance(raw, str) else str(raw),
                               file_name=f"{run_id}.jsonl", mime="application/x-ndjson")
        agents = sorted({e["agent"] for e in tr["events"]})
        chosen = st.multiselect("Filter by agent", agents, default=agents)
        for e in tr["events"]:
            if e["agent"] not in chosen:
                continue
            label = f"`{e['ts'][11:19]}` **{e['agent']}** · {e['type']} · {describe(e)}"
            if e["type"] in ("handoff", "tool_call", "claude_call", "verifier_rejected", "approval_decision"):
                with st.expander(label):
                    st.json(e["data"])
            else:
                st.markdown(label)
    if run["status"] == "IN_REVIEW":
        time.sleep(5)
        st.rerun()


def page_draft() -> None:
    st.header("Draft review")
    draft_id = st.text_input("Draft ID", value=st.session_state.get("draft_id", ""))
    if not draft_id:
        st.info("Open a draft from the Runs page.")
        return
    code, draft = api("GET", f"/drafts/{draft_id}")
    if code != 200:
        show_result(f"Draft not found: {draft}", ok=False)
        return
    st.caption(f"{draft['repo']} PR #{draft['pr_number']} · run {draft['run_id']} · status **{draft['status']}**")
    if draft.get("github_review_url"):
        st.success(f"Posted to GitHub as a pending review: {draft['github_review_url']}")
    if draft.get("last_error"):
        st.error(f"Last publish attempt failed: {draft['last_error']} (the draft is still saved)")
    if draft.get("escalation_reason"):
        st.warning(f"This run was escalated: {draft['escalation_reason']}")
    st.markdown(draft["summary"])
    with st.expander("Checks run"):
        st.write(draft["checks_run"])
    editable = draft["status"] == "AWAITING_APPROVAL"

    settle = []
    if draft["conflicts"]:
        st.subheader("Conflicts (needs human decision)")
        for i, c in enumerate(draft["conflicts"]):
            positions = "; ".join(f"{a}: {p}" for a, p in c["positions"].items())
            if c["settled"]:
                st.markdown(f"✅ {c['file']}:{c['line']}: {positions}")
            elif st.checkbox(f"Settle conflict at {c['file']}:{c['line']}: {positions}", key=f"settle-{draft_id}-{i}", disabled=not editable):
                settle.append(i)

    st.subheader(f"Findings ({len(draft['findings'])})")
    edits = []
    for i, (f, comment) in enumerate(zip(draft["findings"], draft["comments"], strict=False)):
        with st.container(border=True):
            st.markdown(f"{SEVERITY_ICON.get(f['severity'], '')} **{f['severity'].upper()}** · {f['category']} · "
                        f"`{f['file']}:{f['line']}` · reported by {', '.join(f['agents'])}")
            st.code(f["evidence"], language="python")
            body = st.text_area("Comment", value=comment["body"], key=f"body-{draft_id}-{i}", disabled=not editable, height=140)
            delete = st.checkbox("Delete this finding", key=f"del-{draft_id}-{i}", disabled=not editable)
            if delete:
                edits.append({"comment_index": i, "action": "delete"})
            elif body != comment["body"]:
                edits.append({"comment_index": i, "action": "reword", "new_body": body})

    if not editable:
        return
    unsettled = [i for i, c in enumerate(draft["conflicts"]) if not c["settled"] and i not in settle]
    left, right = st.columns(2)
    with left:
        if unsettled:
            st.caption("Approve is disabled until every conflict is settled.")
        if st.button(f"Approve{' with ' + str(len(edits)) + ' edit(s)' if edits else ''} and post to GitHub",
                     type="primary", disabled=bool(unsettled)):
            code, body = api("POST", f"/drafts/{draft_id}/approve", json={"edits": edits, "settle_conflicts": settle})
            if code == 200:
                show_result(f"Posted as a pending review on PR #{body['pr_number']}: {body.get('github_review_url')}")
            else:
                show_result(f"Approve failed (HTTP {code}): {body.get('detail') if isinstance(body, dict) else body}", ok=False)
    with right:
        reason = st.text_input("Reason for rejecting (optional)")
        if st.button("Reject"):
            code, body = api("POST", f"/drafts/{draft_id}/reject", json={"reason": reason or None})
            show_result("Draft rejected. Nothing was posted to GitHub." if code == 200 else f"Reject failed: {body}", ok=code == 200)


PAGES = {"Start review": page_start, "Runs": page_runs, "Draft review": page_draft}
st.sidebar.title("🔎 PRism")
st.sidebar.caption(f"API: {API}")
st.session_state.setdefault("page", "Start review")
page = st.sidebar.radio("Page", list(PAGES), key="page")
PAGES[page]()
