#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""PreToolUse gate for the Agent tool: keep subagents at Sonnet / medium effort.

Resolves the subagent's *effective* model and effort, including inheritance:
  model : Agent call `model` > agent definition frontmatter > built-in default
          > CLAUDE_CODE_SUBAGENT_MODEL > parent session's model
  effort: Agent call `effort` > agent definition frontmatter > built-in default
          > parent session's effort
  fork  : always the parent's model and effort (overrides are ignored)
The parent's model/effort come from the session transcript (each assistant line
records both), falling back to env/settings, and finally to Opus @ xhigh.

Allowed silently : model <= sonnet AND effort <= medium.
Otherwise, 1st try: deny, telling Claude to retry with sonnet/medium, or to
                    re-issue with "[needs-powerful-model: <reason>]" in the prompt.
With justification: "ask" -> the user confirms or declines.
"""
import json
import os
import re
import sys
from pathlib import Path

MODEL_RANK = {"haiku": 1, "sonnet": 2, "opus": 3, "fable": 4}
EFFORT_RANK = {"low": 1, "medium": 2, "high": 3, "xhigh": 4, "max": 5}
CEIL_MODEL = MODEL_RANK["sonnet"]
CEIL_EFFORT = EFFORT_RANK["medium"]
UNKNOWN_RANK = 99  # anything unrecognised counts as "powerful"

# Built-in agent types whose definitions pin a model/effort (observed in transcripts).
# Types not listed here are treated as inheriting from the parent session.
BUILTIN_DEFAULTS = {"web-fetch": ("haiku", "medium")}

MARKER = re.compile(r"\[needs-powerful-model:\s*(.+?)\]", re.IGNORECASE | re.DOTALL)
HOME_CLAUDE = Path.home() / ".claude"


def model_rank(model):
    m = (model or "").lower()
    for fam, rank in MODEL_RANK.items():
        if fam in m:
            return rank
    return UNKNOWN_RANK


def effort_rank(effort):
    return EFFORT_RANK.get((effort or "").lower(), UNKNOWN_RANK)


def read_frontmatter(path):
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return {}
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    fm = {}
    for line in text[3:end].splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            fm[k.strip().lower()] = v.strip().strip("'\"")
    return fm


def agent_definition(agent_type, cwd):
    dirs = []
    for base in (os.environ.get("CLAUDE_PROJECT_DIR"), cwd):
        if base:
            dirs.append(Path(base) / ".claude" / "agents")
    dirs.append(HOME_CLAUDE / "agents")
    for d in dirs:
        if not d.is_dir():
            continue
        for md in sorted(d.glob("**/*.md")):
            fm = read_frontmatter(md)
            if fm.get("name", md.stem) == agent_type:
                return fm
    return {}


def parent_from_transcript(transcript_path):
    """Return (model, effort) of the most recent assistant turn, or (None, None)."""
    if not transcript_path:
        return None, None
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 8 * 1024 * 1024))
            lines = f.read().splitlines()
    except OSError:
        return None, None
    for raw in reversed(lines):
        if b'"assistant"' not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if rec.get("type") != "assistant" or rec.get("isSidechain"):
            continue
        model = (rec.get("message") or {}).get("model")
        if model and model != "<synthetic>":
            return model, rec.get("effort")
    return None, None


def load_settings():
    try:
        return json.loads((HOME_CLAUDE / "settings.json").read_text())
    except (OSError, ValueError):
        return {}


def resolve_parent(data):
    model, effort = parent_from_transcript(data.get("transcript_path"))
    settings = load_settings()
    if not model:
        model = data.get("model") or os.environ.get("ANTHROPIC_MODEL") or settings.get("model")
    if not effort:
        effort = (
            os.environ.get("CLAUDE_EFFORT")
            or ((settings.get("modelSettings") or {}).get(model or "") or {}).get("effortLevel")
            or settings.get("effortLevel")
        )
    # Nothing known: assume an expensive setup (Opus @ xhigh) so the gate errs toward asking.
    return model or "opus (assumed)", effort or "xhigh (assumed)"


def resolve(data):
    ti = data.get("tool_input") or {}
    agent_type = ti.get("subagent_type") or "general-purpose"
    p_model, p_effort = resolve_parent(data)

    if agent_type == "fork":
        return agent_type, p_model, "inherited (fork)", p_effort, "inherited (fork)"

    fm = agent_definition(agent_type, data.get("cwd"))
    b_model, b_effort = BUILTIN_DEFAULTS.get(agent_type, (None, None))

    if ti.get("model"):
        model, m_src = ti["model"], "set in call"
    elif fm.get("model") and fm["model"].lower() != "inherit":
        model, m_src = fm["model"], "agent definition"
    elif b_model:
        model, m_src = b_model, "built-in default"
    elif os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL"):
        model, m_src = os.environ["CLAUDE_CODE_SUBAGENT_MODEL"], "CLAUDE_CODE_SUBAGENT_MODEL"
    else:
        model, m_src = p_model, "inherited from this session"

    if ti.get("effort"):
        effort, e_src = ti["effort"], "set in call"
    elif fm.get("effort"):
        effort, e_src = fm["effort"], "agent definition"
    elif b_effort:
        effort, e_src = b_effort, "built-in default"
    else:
        effort, e_src = p_effort, "inherited from this session"

    return agent_type, model, m_src, effort, e_src


def emit(decision, reason):
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }))


def main():
    data = json.load(sys.stdin)
    if data.get("tool_name") not in ("Agent", "Task"):
        return
    ti = data.get("tool_input") or {}

    agent_type, model, m_src, effort, e_src = resolve(data)
    if model_rank(model) <= CEIL_MODEL and effort_rank(effort) <= CEIL_EFFORT:
        return  # Sonnet/medium or lower: no opinion, normal permission flow applies.

    summary = "'%s' subagent on %s (%s) at %s effort (%s)" % (agent_type, model, m_src, effort, e_src)
    m = MARKER.search(ti.get("prompt") or "") or MARKER.search(ti.get("description") or "")

    if m:
        emit("ask", "Above Sonnet/medium: %s.\nClaude's justification: %s"
             % (summary, " ".join(m.group(1).split())))
        return

    fork_note = ""
    if agent_type == "fork":
        fork_note = (" A fork always runs on your own model and effort and ignores overrides,"
                     " so it cannot be downgraded: use a fresh subagent (e.g. general-purpose)"
                     " with a self-contained brief instead.")
    emit("deny", (
        "Subagent gate (the user's hook): this call would run a %s. The user wants subagents"
        " to run on Sonnet at medium effort unless the task really needs more. This is the"
        " user's explicit instruction to set `model` and `effort` on Agent calls.%s"
        " Retry with model: \"sonnet\" and effort: \"medium\" (or lower: haiku and/or low)."
        " Only if Sonnet at medium can't do this task, re-issue the call with the stronger"
        " settings and a first line in the prompt like"
        " `[needs-powerful-model: <one-sentence reason>]`. The user will then be asked to"
        " confirm." % (summary, fork_note)
    ))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # fail toward asking the user, never silently allow
        emit("ask", "Subagent model gate hit an error (%s: %s); confirm this subagent launch manually."
             % (type(exc).__name__, exc))
