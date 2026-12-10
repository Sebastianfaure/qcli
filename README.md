<p align="center"><img src="assets/logo.svg" width="160" alt="q"></p>

<h1 align="center">q</h1>
<p align="center">A private command line for uncensored Qwen models, running entirely on your own machine.</p>

`q` runs open-weight Qwen models with [llama.cpp](https://github.com/ggml-org/llama.cpp). After setup it makes no network connections. The model server listens on a private UNIX socket (no TCP port, not even on localhost) and nothing you type is written to disk unless you `/save` it.

## Install on a new device

Linux (x64/arm64) or macOS, with Python 3.9+:

```sh
git clone https://github.com/Sebastianfaure/qcli ~/projects/qcli
~/projects/qcli/install.sh       # links `q` into ~/.local/bin and downloads llama.cpp
q --pull small                   # or: tiny, big, all
q
```

Every download is checked against a pinned SHA-256 (`llamacpp.json`, `models.json`).

## Models

| name    | model                                     | size    | notes                                            |
|---------|-------------------------------------------|---------|--------------------------------------------------|
| `tiny`  | Qwen3.5 4B uncensored (Huihui abliterated) | 2.7 GB  | fastest, for busy or small machines              |
| `small` | Qwen3.5 9B uncensored (Huihui abliterated) | 5.6 GB  | the default                                      |
| `big`   | Qwen4 35B-A3B uncensored (OpenUncensored)  | 28.6 GB | newest and smartest; wants 32 GB+ RAM to be quick |

These are community "abliterated" builds, not official Qwen releases. Add your own GGUF models in `~/.config/qcli/models.json` using the same fields as `models.json`.

## Use

```sh
q                               # chat
q -m big -e high                # bigger model, more thinking
q "what is a monad?"            # one-shot answer
cat notes.md | q "summarize"    # stdin is added to the prompt
q --no-tools "..."              # no skills or MCP this time
```

In a chat:

| command | what it does |
|---|---|
| `/effort low\|medium\|high\|max` | how hard the model thinks (see below) |
| `/think` | show or hide the model's reasoning |
| `/model NAME` | switch model and keep the conversation |
| `/skills`, `/skill NAME [msg]` | list skills, or force one for your next message |
| `/mcp`, `/tools on\|off` | list MCP tools, or turn tool use off |
| `/system TEXT` | set the system prompt |
| `/retry`, `/clear` | regenerate the last answer, or start over |
| `/save FILE`, `/load FILE` | keep a conversation (saved with mode 600) |
| `"""` | start and end a multi-line message |

Tab completes commands, models, effort levels and skill names.

### Effort

| effort | thinking |
|---|---|
| `low` | none, answers straight away |
| `medium` | up to 1,024 tokens (default) |
| `high` | up to 4,096 tokens |
| `max` | unlimited |

## Skills

A skill is a folder with a `SKILL.md`:

```markdown
---
name: my-skill
description: One line saying when to use it
---
Instructions for the model...
```

The model sees each skill's name and description, and loads the full instructions with a `load_skill` tool when a request matches. Extra files in the folder can be read through the same tool. You can also force a skill with `/skill NAME`.

- `skills/` in this repo is synced to every device.
- `~/.config/qcli/skills/` is private to one device and is never committed. A skill there overrides one with the same name in the repo.

## MCP servers

Put local stdio MCP servers in `~/.config/qcli/mcp.json` (see `mcp.example.json`):

```json
{
  "mcpServers": {
    "files": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/home/you/Documents"],
      "autoApprove": ["read_text_file", "list_directory"]
    }
  }
}
```

`q` asks before every tool call (`y` / `n` / `a` = always this session) unless the tool is listed in `autoApprove` (or `"autoApprove": "*"`). Other per-server options are `env`, `cwd`, `timeout` (seconds) and `disabled`.

Only stdio servers are supported, so every server is a local process you chose to run. A server can still go online by itself (a web-fetch server, for example, or `npx` downloading a package on first run). Choose servers with that in mind.

## Privacy

- After `--setup` and `--pull`, `q` makes no network requests. llama-server runs with `--offline`, with the web UI, MCP proxy and slots endpoints off.
- The model server listens on a UNIX socket inside a `0700` temp directory, so only your user can reach it. No TCP port is opened.
- No chat history, input history or logs are kept. The server log lives in that temp directory and is deleted on exit.
- On Linux, child processes are stopped by the kernel if `q` dies. On any platform, servers left behind by a crashed run are stopped the next time `q` starts.
- Nothing here sends usage data anywhere, and neither does llama.cpp.

## Files

| where | what | synced? |
|---|---|---|
| this repo | code, `models.json`, shared skills | yes (git) |
| `~/.config/qcli/` | `config.json`, `mcp.json`, `models.json`, private skills | no |
| `~/.local/share/qcli/` | llama.cpp binaries and model files | no, downloaded per device |

`config.json` sets your defaults (see `config.example.json`): model, effort, system prompt, show_thinking, ctx, threads.

## Speed tips

On a laptop CPU, the model is much faster when the machine has free RAM and isn't busy. If answers are slow, close heavy apps or browser tabs, plug in, switch to the performance power profile, or use `-m tiny`.
