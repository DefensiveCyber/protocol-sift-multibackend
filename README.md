# protocol-sift Multi-Backend Installer, GUI & WSL2 Wizard

A security-first, hardware-aware multi-backend installer, launcher (`psift`), localhost Web GUI, and Windows WSL2 provisioning wizard for [teamdfir/protocol-sift](https://github.com/teamdfir/protocol-sift) on SANS SIFT workstations.

It keeps **Claude Code** as the agent harness (preserving `CLAUDE.md`, `settings.json`, skills, hooks, and case templates) while routing model execution through **AWS Bedrock**, **Local Ollama**, or **Airgap Offline** backends. Direct public Anthropic API calls are disabled by policy.

![protocol-sift Multi-Backend Installer GUI](docs/images/gui-install-screenshot.png)

---

## Features & Security Design

- **No Direct Public Anthropic API:** The `anthropic` backend is explicitly rejected. Claude is used only via **AWS Bedrock** (`CLAUDE_CODE_USE_BEDROCK=1`), alongside **Local Ollama** and **Airgap Offline** modes.
- **US/EU Model Provenance Policy:** Non-US/EU model families and Bedrock inference profiles are filtered out by default (`--allow-any-provider` / `ALLOW_ANY_PROVIDER=1` opt-in override).
- **Zero Persisted Secrets:** No API keys or AWS secrets are ever written into `~/.claude/settings.json`. Credentials resolve at runtime via AWS SSO (`awsAuthRefresh`), AWS Secrets Manager (`~/.local/bin/psift-key`, mode `0700`), ambient IAM/STS environment variables, or OS `secret-tool` keyring.
- **Untrusted Upstream Repo Handling:** Cloned `protocol-sift` repositories are treated strictly as untrusted data—upstream `install.sh` is never executed, and all paths are checked against `..` traversal and symlink escapes before backing up and copying `global/CLAUDE.md`, `global/settings.json`, `global/settings.local.json`, `skills/*/SKILL.md`, and `case-templates/`.
- **Agent Skills Frontmatter:** Idempotently injects quoted `agentskills.io` YAML frontmatter (`name`, `description`) into installed skill copies (`SKILLS_FRONTMATTER=1` default).
- **Optional `dfir-safe` Permission Profile:** Keeps upstream `settings.json` rules by default (`--permission-profile upstream`), or adds destructive-command denials (`dd`, `mkfs*`, `wipefs*`, `shred*`, `fdisk*`, `parted*`, `mount -o rw*`, `rm -rf /*`, `chmod -R *`) and `Write`/`Edit` confirmation prompts (`--permission-profile dfir-safe`).
- **WSL2 & Consumer GPU Aware:**
  - Probes `nvidia-smi` on `PATH` and `/usr/lib/wsl/lib/nvidia-smi` (WSL2 GPU passthrough).
  - Detects active `systemd` (PID 1) vs. non-systemd WSL2; when `systemd` isn't running (or its drop-in path isn't writable), `psift` manages `ollama serve` directly with `OLLAMA_CONTEXT_LENGTH`, `OLLAMA_FLASH_ATTENTION=1`, and `OLLAMA_KV_CACHE_TYPE=q8_0`.
  - Pre-warms Ollama models on launch, sets `API_TIMEOUT_MS=600000`, maps Claude Code's Haiku/Sonnet/Opus/subagent model aliases to the active Ollama model, and strips unused non-DFIR tools (`--disallowedTools ListAgents,SendMessage,WebFetch,WebSearch,NotebookEdit`).
  - Calibrates `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` against Claude Code's `100,000`-token `CLAUDE_CODE_AUTO_COMPACT_WINDOW` floor so compaction triggers cleanly inside Ollama's actual `num_ctx`.
- **Secure Localhost GUI & Static Demo:**
  - `psift-gui.py` binds strictly to `127.0.0.1` with a per-session `X-PSIFT-Token` CSRF header and strict allow-listed field validation—never collecting `sudo` passwords over HTTP.
  - `demo/psift-installer-demo.html` is generated from the exact same UI template with an injected mock `window.fetch` shim for no-Python previewing on any OS.

---

## Repository Structure

| File / Directory | Purpose |
|---|---|
| `install.sh` | Thin POSIX/bash bootstrapper for Linux / SIFT / WSL2 (`python3 -m psift_installer`) |
| `psift-gui.py` | Launches the localhost Web GUI (`127.0.0.1`) |
| `Install-ProtocolSiftWSL.ps1` | Windows PowerShell 5.1+ wizard: checks host GPU/RAM & `.wslconfig`, provisions WSL2 Ubuntu, installs `ekristen/cast` + SIFT (`--mode=server`), stages airgap bundles, and runs `install.sh` or `psift-gui.py` |
| `psift_installer/__main__.py` | CLI entrypoint (`install`, `probe`, `gui`, `export-demo`) and equivalent CLI command builder |
| `psift_installer/hardware.py` | GPU VRAM (`PATH` + `/usr/lib/wsl/lib/nvidia-smi`), `/proc/meminfo` RAM, WSL2, and PID-1 `systemd` detection |
| `psift_installer/catalog.py` | Backend policy, US/EU model catalog, hardware tier sizing, Ollama `tools` capability requirements, and context/autocompact math |
| `psift_installer/bedrock.py` | Live AWS Bedrock profile/model discovery and loopback LiteLLM Converse proxy YAML generator |
| `psift_installer/security.py` | Traversal/symlink-escape checks, secret stripping, `dfir-safe` permission profile, input validators, and `~/.local/bin/psift-key` generator |
| `psift_installer/frontmatter.py` | Idempotent `agentskills.io` YAML frontmatter parser, validator, and injector |
| `psift_installer/installer.py` | Core install engine, Modelfile builder, temporary `ollama serve` manager, `~/.local/bin/psift` launcher, and `psift --check [--live]` diagnostics |
| `psift_installer/gui.py` | Stdlib `ThreadingHTTPServer` (`127.0.0.1`), CSRF & JSON validation, background job runner, and demo HTML exporter |
| `psift_installer/ui_template.py` | Shared HTML/CSS/JS UI template for the live GUI and standalone demo |
| `demo/psift-installer-demo.html` | Standalone browser preview with simulated API responses (no Python required) |
| `docs/images/gui-install-screenshot.png` | Screenshot of the Web GUI running a live install on WSL2 + SIFT + RTX 3090 Ti |
| `tests/` | `unittest` suite covering hardware, catalog, frontmatter, security, mocked backends, GUI HTTP/CSRF, and PowerShell syntax/dry-run |

---

## Supported Backends & Local Model Tiers

### 1. `ollama` (Local Open-Weight Models)
All catalog models are US/EU open-weight models verified to support Ollama's native `tools` capability (required by Claude Code; models without `tools` such as base `gemma3` are excluded and rejected via `/api/show`):

| Hardware Tier | Effective VRAM / RAM | Default Model | Other Catalog Models | Default `OLLAMA_CTX` | `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` |
|---|---|---|---|---|---|
| `8gb` | `7.5 – 14.9 GB` | `phi4-mini` (US, 2.5 GB) | `llama3.1:8b`, `granite3.3:8b`, `mistral:7b` | `32768` (`24576` for 7B–8B) | `27%` (`20%` at 24K) |
| `16gb` | `15.0 – 22.9 GB` | `gpt-oss:20b` (US, 12 GB in VRAM) | `mistral-nemo` (EU, 7.1 GB) | `32768` | `27%` |
| `24gb` | `23.0 – 29.9 GB` | `gpt-oss:20b` (US, 12 GB in VRAM) | `mistral-nemo` (EU, 7.1 GB) | `32768` | `27%` |
| `32gb` | `30.0 – 77.9 GB` | `gpt-oss:20b` | `mistral-small3.2`, `devstral` | `32768` | `27%` |
| `80gb` | `>= 78.0 GB` | `gpt-oss:120b` (US) | — | `131072` | `None` (`131072` native) |

> **Hardware notes from RTX 3090 Ti WSL2 testing:** Display-attached 24 GB GPUs report ~`23.99 GiB` total / ~`22.7 GiB` available VRAM. At `65536` ctx, `gpt-oss:20b` OOMs on the compute buffer by ~335 MiB, while at `32768` ctx it runs `100% GPU` (`12 GB`). Dense 24B models (`devstral`, `mistral-small3.2`) OOM on 24 GB display-attached cards at `24576`–`32768` ctx and therefore require `32gb`+ VRAM. Small open-weight models (12B–20B) remain noticeably less reliable than Bedrock Claude on multi-step tool instructions—always verify tool outputs (`Ctrl+O` in Claude Code).

### 2. `bedrock` (AWS Bedrock)
- **Claude models** (e.g. `us.anthropic.claude-sonnet-4-20250514-v1:0`): Uses native `CLAUDE_CODE_USE_BEDROCK=1` with no local proxy.
- **Non-Claude US/EU models** (e.g. `openai.gpt-oss-120b-1:0`, `amazon.nova-pro-v1:0`): Discovered live via `aws bedrock list-inference-profiles` / `list-foundation-models` and routed through a loopback LiteLLM proxy (`127.0.0.1:4000`, `bedrock/converse/...`).
- **Credentials:** Choose `--credential-mode aws-sso`, `secrets-manager` (installs `~/.local/bin/psift-key`), or `env`.

### 3. `airgap` (Fully Offline)
- Refuses `git clone`, `curl`, `pip`, and `ollama pull`.
- Stages user-supplied local `protocol-sift` directory, offline `claude` binary, optional `ollama` binary/tarball, and `OLLAMA_MODELS` directory into user-space (`~/.local/bin`, `~/.claude`).
- Forces `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`.

---

## Quick Start

### Windows Host -> WSL2 + SIFT + protocol-sift

1. **Ensure WSL2 Ubuntu and Windows NVIDIA drivers are installed:**
   ```powershell
   wsl --install -d Ubuntu-24.04
   wsl -d Ubuntu-24.04 -- /usr/lib/wsl/lib/nvidia-smi
   ```
2. **Install Ollama and Claude Code inside WSL2:**
   ```powershell
   wsl -d Ubuntu-24.04 -- bash -lc "curl -fsSL https://ollama.com/install.sh | sh"
   wsl -d Ubuntu-24.04 -- bash -lc "curl -fsSL https://claude.ai/install.sh | bash"
   ```
3. **Run the PowerShell wizard (preview with `-DryRun` first):**
   ```powershell
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
   .\Install-ProtocolSiftWSL.ps1 -Backend ollama -PermissionProfile dfir-safe -DryRun
   .\Install-ProtocolSiftWSL.ps1 -Backend ollama -PermissionProfile dfir-safe
   ```
   *(Pass `-SkipSiftInstall` on subsequent runs after SIFT is installed, or `-LaunchGui` to open the Web GUI at `http://127.0.0.1:8765/`.)*

### Native Linux / SIFT Workstation

```bash
# Local Ollama with DFIR-safe permissions
./install.sh --backend ollama --permission-profile dfir-safe

# AWS Bedrock with AWS SSO
./install.sh --backend bedrock --region us-east-1 --credential-mode aws-sso --aws-profile dfir-sso

# AWS Bedrock non-Claude model via LiteLLM + Secrets Manager
./install.sh --backend bedrock --region us-east-1 --model openai.gpt-oss-120b-1:0 \
  --credential-mode secrets-manager --secret-id prod/psift/bedrock

# Fully offline airgap install
./install.sh --backend airgap --repo-source /opt/airgap/protocol-sift \
  --airgap-claude-bin /opt/airgap/claude --airgap-models-dir /opt/airgap/ollama-models \
  --model gpt-oss:20b --permission-profile dfir-safe

# Launch the localhost Web GUI
python3 ./psift-gui.py
```

### Verification & Launching

```bash
~/.local/bin/psift --check --live
~/.local/bin/psift --print-env
mkdir -p ~/cases/case-001 && cd ~/cases/case-001 && ~/.local/bin/psift
```

---

## Development & Tests

Run the unit test suite (24 tests covering hardware detection, catalog tiers/origin filtering, YAML frontmatter, security/traversal checks, mocked backend installs, GUI CSRF/API validation, and PowerShell AST + `-DryRun` checks):

```bash
python -m unittest discover -s tests -v
```

Regenerate the static demo HTML after any UI template edits:

```bash
python -m psift_installer export-demo --output demo/psift-installer-demo.html
```
