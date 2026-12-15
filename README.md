<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/openskydive-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/openskydive-logo-light.png">
    <img src="assets/openskydive-logo-light.png" alt="Open Skydive" width="320">
  </picture>
</h1>

<p align="center"><b>Say what you want. Your Mac does it.</b></p>

Open Skydive is an open-source voice-and-screen agent. It watches your screen, listens to you (or reads what you type), and drives the mouse and keyboard to get the job done. It works with the model you already have: an API key from OpenAI, Anthropic, Google, OpenRouter or DeepSeek, a model running on your own machine, or your existing **ChatGPT** or **Claude** subscription through the Codex and Claude Code command-line tools, with no API key at all.

## Install

macOS 14 or later, Apple silicon.

1. Download `OpenSkydive-macOS.dmg` from the [latest release](../../releases/latest) and drag the app to Applications.
2. The app is not notarized yet, so macOS blocks the first launch. Open **System Settings > Privacy & Security** and choose **Open Anyway** (or right-click the app and pick **Open**). You only do this once.
3. Follow onboarding: grant Screen Recording, Accessibility and Input Monitoring, pick a model, and run the dry run.

From source (Command Line Tools and Python 3.11+ or `uv`; no Xcode needed):

```bash
git clone <this repository> && cd open-skydive
make app                  # brain in .venv plus the app bundle
open app/build/OpenSkydive.app
make demo                 # scripted dry run, no key needed
make doctor               # what is missing, in plain words
```

## Choosing a model

Pick one in onboarding or Settings, or on the command line with `--provider vendor:model`:

| You have | Use |
|---|---|
| A ChatGPT plan | `chatgpt:` (runs your signed-in Codex CLI, `codex login`) |
| A Claude plan | `claudecode:` (runs your signed-in Claude Code CLI, `claude auth login`) |
| An API key | `openai:`, `anthropic:`, `gemini:`, `openrouter:`, `deepseek:` |
| Nothing to send to the cloud | `ollama:`, `lmstudio:`, `vllm:` or any OpenAI-compatible server |
| Just curious | `fake:` / Demo, a scripted model that never acts |

The plan-based options only run the other tool's command line. Open Skydive never reads its credentials, never passes it an API key, and runs it with every tool switched off so the model can only write commands.

## Using it

```bash
openskydive doctor                                       # permissions, keys, models
openskydive run --dry-run --text "open Safari and search for flights"
openskydive run --live --text "scroll down"              # real input; asks first
openskydive run --voice --provider claudecode:           # talk instead of type
openskydive replay runs/                                 # timing table of the last run
openskydive mcp                                          # let other agents use it
```

In the app, hold the talk shortcut (Control+Space by default), speak, and release. Three modes:

- **Dry-run** shows what it would do and sends nothing.
- **Background** acts inside another app while your pointer stays where it is.
- **Drive** uses the real mouse and keyboard.

A fourth, **Guide**, explains and points at things on screen and never acts.

## How it works

1. A change-gated, downscaled stream of screenshots and your request go to the planner model.
2. The planner writes one command per line, and each line runs as soon as it is complete.
3. Every line passes the safety gate first, then the executor on your machine.
4. Fresh frames come back and the loop continues until the planner says it is done.

Commands: `move`, `click`, `double`, `drag`, `scroll`, `type`, `press`, `wait`, `open`, `say`, `done`, plus element-by-number actions and on-screen drawing for Guide mode. Coordinates are screenshot pixels, mapped to screen points for you. Plain requests such as "scroll down", "next tab" or "open Safari" skip the model entirely.

## Safety

- The command line is dry-run unless you pass `--live` and confirm.
- Press **Esc twice** to stop everything. Touching the mouse or keyboard pauses it.
- It asks before anything hard to undo: sending, deleting, paying, entering credentials.
- Dangerous shell text is refused outright.
- Password fields are never read or sent.
- No telemetry. Run logs stay on your machine. Frames go only to the provider you chose, so pick a local model if that is not acceptable.

## Repository layout

| Path | What is there |
|---|---|
| `src/openskydive/` | The Python brain: planner loop, providers, safety gate, voice, MCP server |
| `app/` | The macOS app (SwiftUI) and its client library |
| `clients/` | Windows and Linux clients (Rust) |
| `protocol/` | The wire protocol between the brain and the clients |
| `scripts/` | DMG build, install and release helpers |
| `tests/` | Python test suite (`make test`) |

## Contributing

Run `make test` before opening a pull request. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE), which also keeps the copyright notice of the code this project grew from.
