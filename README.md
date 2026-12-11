# subagent-model-gate

A [Claude Code](https://claude.com/claude-code) `PreToolUse` hook that keeps
subagents on **Sonnet at medium effort** unless the main session explains why it
needs more, and then you confirm.

## Why

When Claude Code starts a subagent through the `Agent` tool without setting
`model` or `effort`, the subagent usually **inherits the main session's model and
effort**. If you normally run Opus at `xhigh`, every "quick" research or search
subagent also runs on Opus at `xhigh`. That gets expensive, and most delegated
work doesn't need it.

## What it does

| Subagent would run on…                      | Result                                                                                 |
| ------------------------------------------- | -------------------------------------------------------------------------------------- |
| Haiku or Sonnet, at `low` or `medium`       | Allowed. The hook stays silent and normal permissions apply.                           |
| Anything stronger, no justification         | **Denied.** Claude is told to retry with `model: "sonnet"`, `effort: "medium"`.        |
| Anything stronger, with a justification     | **Ask.** You get a confirmation dialog showing the model, effort and Claude's reason.  |
| Hook error (bad input, unexpected crash)    | **Ask.** It fails toward asking you, never toward silently allowing.                   |

The model and the effort are checked separately. `model: "sonnet"` with no
`effort` still inherits the parent's effort (for example `xhigh`), so it is
gated too.

To justify a stronger subagent, Claude re-issues the call with this as the first
line of the prompt:

```
[needs-powerful-model: <one-sentence reason>]
```

The deny message explains this to Claude, so there's nothing to configure.

## How the effective model and effort are resolved

The hook works out what the subagent will **actually** run on, not just what
the call says:

- **Model:** `model` on the Agent call → the agent definition's frontmatter
  (`.claude/agents/*.md` in the project or `~/.claude/agents/`) → a known
  built-in default → `CLAUDE_CODE_SUBAGENT_MODEL` → the parent session's model.
- **Effort:** `effort` on the Agent call → the agent definition's frontmatter →
  a known built-in default → the parent session's effort.
- **Forks** (`subagent_type: "fork"`) always run on the parent's model and
  effort and ignore overrides. The deny message tells Claude to use a fresh
  subagent with a self-contained brief instead.
- **The parent's model and effort** are read from the most recent assistant
  turn in the session transcript, which records both. If that fails, the hook
  falls back to `CLAUDE_EFFORT`, `ANTHROPIC_MODEL` and `settings.json`
  (`model`, `modelSettings.<model>.effortLevel`, `effortLevel`). If nothing is
  known, it assumes Opus at `xhigh` so the gate errs toward asking.

## Install

Requires `python3` (standard library only).

1. Copy the script:

   ```sh
   mkdir -p ~/.claude/hooks
   cp subagent-model-gate.py ~/.claude/hooks/
   ```

2. Add the hook to `~/.claude/settings.json`, merging it with any `hooks` you
   already have:

   ```json
   {
     "hooks": {
       "PreToolUse": [
         {
           "matcher": "Agent|Task",
           "hooks": [
             {
               "type": "command",
               "command": "python3 \"$HOME/.claude/hooks/subagent-model-gate.py\"",
               "timeout": 10
             }
           ]
         }
       ]
     }
   }
   ```

3. Open `/hooks` in Claude Code once, or restart it, so the hook is picked up.

## Configuration

Edit the constants at the top of the script:

- `CEIL_MODEL` and `CEIL_EFFORT`: the highest model and effort that pass
  without a question (default: Sonnet and `medium`).
- `BUILTIN_DEFAULTS`: built-in agent types whose definitions pin a model and
  effort, so they pass without one being named. It ships with
  `web-fetch → haiku / medium`. Any other built-in type is treated as inheriting
  from the parent.

## Testing it

Feed the hook a fake Agent call on stdin:

```sh
# Allowed: prints nothing, exit code 0
echo '{"tool_name":"Agent","tool_input":{"prompt":"p","model":"sonnet","effort":"medium"}}' \
  | python3 subagent-model-gate.py

# Denied: inherits the parent (assumed Opus at xhigh when there's no transcript)
echo '{"tool_name":"Agent","tool_input":{"prompt":"p"}}' | python3 subagent-model-gate.py

# Ask: stronger model with a justification
jq -nc '{tool_name:"Agent",tool_input:{model:"opus",effort:"high",
  prompt:"[needs-powerful-model: cross-file concurrency proof]\ndo it"}}' \
  | python3 subagent-model-gate.py
```

## Limitations

- Agents started by the **Workflow** tool go through a different path and are
  not gated.
- Built-in agent types other than `web-fetch` (for example `Explore`) are
  assumed to inherit from the parent. If one actually pins a cheaper model, it
  gets one unneeded deny and then passes once the retry names the model.
- Reading the parent's model and effort from the transcript relies on fields
  Claude Code writes today (`message.model` and `effort` on assistant lines).
  These are not a documented interface and may change. If they do, the
  fallbacks above apply.
- In non-interactive runs (`claude -p`) there's nobody to answer the
  confirmation dialog, so justified launches above the ceiling won't go through.

## License

[GNU Affero General Public License v3.0 or later](LICENSE).
