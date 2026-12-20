<p align="center"><img src="assets/logo.svg" width="160" alt="q"></p>

<h1 align="center">q</h1>
<p align="center">A private command line for open-weight Qwen models, running entirely on your own machine and tuned to its hardware.</p>

`q` runs open-weight Qwen models with [llama.cpp](https://github.com/ggml-org/llama.cpp) on your CPU and GPUs. After setup it makes no network connections. The model server listens on a private UNIX socket (no TCP port, not even on localhost) and nothing you type is kept unless you turn on encrypted history.

## Install on a new device

Linux (x64/arm64) or macOS, with Python 3.10+:

```sh
git clone https://github.com/Sebastianfaure/qcli ~/projects/qcli
~/projects/qcli/install.sh       # links `q` into ~/.local/bin, downloads llama.cpp (GPU build where possible)
q --pull tiny                    # downloads the model, then tunes it for this machine's hardware
q
```

Every download is checked against a pinned SHA-256 (`llamacpp.json`, `models.json`).

## Models and hardware

| name    | model                                      | size   | notes |
|---------|--------------------------------------------|--------|-------|
| `tiny`  | Qwen3.5 4B (Huihui abliterated)              | 2.7 GB | the default: fast, fits a 4 GB GPU |
| `small` | Qwen3.5 9B (Huihui abliterated)              | 5.6 GB | smarter, slower (`q -m small`) |

These are community "abliterated" builds, not official Qwen releases. Add your own GGUF models in `~/.config/qcli/models.json` using the same fields as `models.json`.

`q --tune` benchmarks each model on the CPU, on each GPU, and split across GPUs. It keeps the fastest setup that also fits the model's full context. Results are saved per machine, and `q --models` shows where each model runs. Run it again after changing hardware or drivers.

Models stay loaded in the background between runs, so answers start straight away. After `keep_warm_minutes` (10) without use they unload and free the memory. `q --status` shows what is loaded and `q --stop` unloads it now. Use `--cold` for a single run that doesn't stay loaded.

## Use

```sh
q                                  # chat
q -e high                          # think harder
q "what is a monad?"               # one-shot answer
cat notes.md | q "summarize"       # stdin is added to the prompt
q -f main.py -f utils.py "review"  # attach files (or folders)
q -p coder                         # use a profile
q --resume                         # continue a saved chat (encrypted history)
q --voice                          # speak your question
```

In a chat, `@path` attaches a file or folder, and Tab completes paths. Type `"""` on its own line to start and end a multi-line message.

| command | what it does |
|---|---|
| `/effort low\|medium\|high\|max` | how hard the model thinks |
| `/think` | show or hide the model's reasoning |
| `/voice` or Ctrl-Space | dictate a message; Enter stops recording |
| `/agent TASK`, `/agents` | start a helper agent in the background; list, read or stop them |
| `/model NAME`, `/profile NAME` | switch model or profile and keep the conversation |
| `/skills`, `/skill NAME [msg]` | list skills, or force one for your next message |
| `/tools [on\|off]`, `/mcp` | list tools and turn them on or off, or list MCP tools |
| `/copy` | copy the last answer to the clipboard |
| `/retry`, `/compact`, `/clear` | redo the last answer, summarize old messages, or start over |
| `/history on\|off` | encrypted history for this chat |
| `/save FILE`, `/load FILE` | keep a conversation as plain JSON (mode 600) |

Every answer ends with a line showing how long it took, the tokens written and thought, the speed, and how full the context is. When the context is 80% full, older messages are summarized automatically.

### Effort

| effort | thinking |
|---|---|
| `low` | none, answers straight away |
| `medium` | up to 1,024 tokens (default) |
| `high` | up to 4,096 tokens |
| `max` | unlimited |

## Tools

Built-in tools work in the folder you start `q` from:

| tool | asks first? |
|---|---|
| `read_file`, `list_dir`, `search_files` | no |
| `write_file`, `edit_file` (shows the diff), `run_shell` (shows the command) | yes |

Answer `y`, `n`, or `a` (always for this session). Change which tools run without asking with `auto_approve` in `config.json`, or turn built-in tools off with `"builtin_tools": false`. `--no-tools` turns off all tools for one run.

## Helper agents

Helper agents do work behind the scenes in fresh contexts, and split it up intelligently. A **lead** agent takes the goal and:

1. **Scouts.** It looks up the files and folders the goal names directly, which takes milliseconds. Only if the goal names nothing concrete does the model look around with tools.
2. **Plans.** The model writes a structured plan, and the JSON format is enforced. When the goal covers several separate items, such as files, folders, projects or questions, each item gets its own part, with small items grouped to fit 4 parts. Small or inseparable jobs aren't split. A part waits for earlier parts only when it truly needs their results. Any file the goal names but the plan forgot is added to a part.
3. **Runs in waves.** Independent parts run in parallel. On the Arc GPU, 4 requests at once give about 2.3× the total throughput of one. Each agent is handed the files its part names, so it starts from the real contents instead of guessing. An agent that answers without having looked at anything is sent back once to check.
4. **Combines.** The reports are merged into one answer that keeps every specific detail, using only what the agents found.

Two ways to use it:

- **The model delegates.** For big jobs, the model calls `delegate` with the goal, and the lead's reports come back for it to answer from.
- **You start one.** `/agent review every script in ~/projects/qcli/remote and say which to run first` runs in the background while you keep chatting, and the prompt shows `⧉1`. When it finishes you get a notice, and the combined answer goes along with your next message. `/agents` lists teams and their parts, `/agents 2` shows the plan and report, and `/agents stop 2` or `/agents stop all` stops them.

Agents only get tools that need no approval: by default `read_file`, `list_dir` and `search_files`, plus MCP tools marked `autoApprove`. They never write files or run commands. They think at `"agent_effort"` (default `low`). Set `"agents": false` to turn them off. Your chat slows down while agents run, because they share the GPU and its 32k-token context.

## Profiles

Profiles bundle a system prompt, effort, model, skills and tools. `profiles.json` ships with `coder`, `editor` and `quick`. Add your own in `~/.config/qcli/profiles.json`:

```json
{ "lawyer": { "description": "Contract review", "system": "...", "effort": "high", "skills": ["..."], "tools": false } }
```

## Skills

A skill is a folder with a `SKILL.md`:

```markdown
---
name: my-skill
description: One line saying when to use it
---
Instructions for the model...
```

The model sees each skill's name and description, and loads the full instructions with a `load_skill` tool when a request matches. You can also force a skill with `/skill NAME`.

- `skills/` in this repo is synced to every device.
- `~/.config/qcli/skills/` is private to one device and overrides a repo skill with the same name.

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

Other per-server options are `env`, `cwd`, `timeout` (seconds) and `disabled`. Only stdio servers are supported, so each one is a local process you chose to run. A server can still go online by itself (a web-fetch server, for example, or `npx` downloading a package on first run).

## Voice dictation

Set it up once with `q --voice-setup`. This installs [faster-whisper](https://github.com/SYSTRAN/faster-whisper) in its own environment in `~/.local/share/qcli/voice/` and downloads the Whisper `small` model (about 460 MB). After that, dictation works fully offline.

In a chat, press Ctrl-Space or type `/voice`. A level meter shows while you speak. Press Enter to stop or Ctrl-C to cancel. The transcript lands in your prompt so you can fix it before sending, and anything you had already typed is kept in front of it. `q --voice "question"` records and asks in one go, adding what you say after the typed text.

The speech model stays loaded for the rest of the chat, so later dictations are quick. Pick a size with `"voice_model"` in `config.json`: `base` is fastest, `small` is the default, and `large-v3-turbo` is most accurate. Download the one you choose with `q --voice-setup NAME`. Set `"voice_language": "en"` to skip language detection. Recording uses `pw-record`, `arecord` or `ffmpeg`, whichever is installed. Recordings are written to the private run folder and deleted as soon as they are transcribed.

## Access from anywhere

Reach `q` from your phone or another computer over a private network you own, never the open internet. There are two ways in, and you can use both:

- **Tailscale** (easiest): an encrypted network of only your own devices, so there's nothing to set up in your router. Install the Tailscale app on each device and sign in with the same account.
- **WireGuard** (fully self-hosted, no third party): your own tunnel. It needs UDP 51820 forwarded to this computer in your router, and a public IP or dynamic-DNS name.

**One-time setup on this computer**

```sh
sudo ./remote/setup.sh          # SSH keys/Tailscale only, firewall, Tailscale SSH
q --web-install                 # keep the web page running in the background
tailscale serve --bg --https=443 http://127.0.0.1:8765   # private HTTPS link, tailnet only
```

`setup.sh` turns off SSH passwords and root login, allows only your user, and turns on a firewall that lets connections in only through Tailscale or WireGuard. Run `tailscale serve status` to see your link, which looks like `https://<computer>.<tailnet>.ts.net`. If it asks you to enable HTTPS certificates, follow the link it prints.

**From another computer, or a phone terminal app** (Termius, Blink, JuiceSSH):

```sh
ssh you@<computer-name>        # over Tailscale; Tailscale SSH signs you in, no keys needed
q                              # the full CLI, with tools and everything
```

**From a phone browser:** open the Tailscale link and sign in with your web key (`q --web-key` shows it). Add it to your home screen to use it like an app. The page has streaming answers, effort and model pickers, and a mic button. Dictation is transcribed on your computer, not on the phone. Chats live only in the open tab. The page has no tools, so a browser can never run anything on your computer. `q --web-key new` makes a new key and signs every device out.

**WireGuard instead of, or alongside, Tailscale**

```sh
sudo ./remote/wireguard.sh myhome.example.org phone work-laptop
q --web-install --bind 127.0.0.1 --bind 10.77.0.1
```

Each device gets a config, and a QR code to scan with the WireGuard app. Then use `ssh you@10.77.0.1`, or `http://10.77.0.1:8765` in a browser. Phone browsers only allow the mic over HTTPS, so use the keyboard's dictation there. SSH over WireGuard needs a key: add your device's public key to `~/.ssh/authorized_keys`.

**Keep in mind**
- Your computer must be on and awake. Closing the lid usually suspends it. To keep it awake on power, set `HandleLidSwitchExternalPower=ignore` in `/etc/systemd/logind.conf`.
- `q --web` refuses public addresses: it listens only on 127.0.0.1, Tailscale or private addresses, and every request needs your web key.
- Tailscale's coordination server sees which of your devices exist, but never your traffic, which is end-to-end encrypted. If that matters, use WireGuard.

## Encrypted history

History is off by default. Turn it on with `"history": true` in `config.json`, or `/history on` in a chat. Each chat is saved after every answer as a gpg-encrypted file (AES-256, passphrase-based) in `~/.local/share/qcli/history/`. Titles are stored inside the encrypted files too. The passphrase is asked once per run, kept only in memory and never cached by gpg-agent. Resume a chat with `q --resume`.

## Privacy

- After `--setup` and `--pull`, `q` makes no network requests. llama-server runs with `--offline`, with the web UI, MCP proxy and slots endpoints off.
- Model servers listen on UNIX sockets in `0700` folders, so only your user can reach them. No TCP port is opened.
- Dictation is transcribed on this machine, and recordings are deleted right away.
- No logs or plain-text history are kept. Input history lives only in memory.
- On Linux, child processes are stopped by the kernel if `q` dies, and leftovers from a crashed run are cleaned up on the next start.
- Nothing sends usage data anywhere, including llama.cpp.

## Files

| where | what | synced? |
|---|---|---|
| this repo | code, `models.json`, `profiles.json`, shared skills, tests | yes (git) |
| `~/.config/qcli/` | `config.json`, `mcp.json`, `models.json`, `profiles.json`, private skills, `web.json` (web key), `wireguard/` | no |
| `~/.local/share/qcli/` | llama.cpp, models, `tune.json`, encrypted history, voice | no |

`config.json` sets your defaults; see `config.example.json` for every option.

## Development

```sh
python3 -m unittest discover -s tests
```

The tests need no model and run on every push, on Linux and macOS.
