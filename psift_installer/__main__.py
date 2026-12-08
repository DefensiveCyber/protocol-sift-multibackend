"""CLI entrypoint for psift_installer (install, check, hardware probe, GUI, demo export)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from .catalog import ALLOWED_BACKENDS, compatible_models_for_hardware, validate_backend
from .hardware import detect_hardware
from .installer import DEFAULT_REPO_URL, InstallConfig, run_install


def build_cli_command(cfg: InstallConfig) -> str:
    """Format an equivalent, copyable CLI command for the given InstallConfig."""
    parts = ["./install.sh", "--backend", cfg.backend]
    if cfg.model:
        parts.extend(["--model", cfg.model])
    if cfg.backend == "bedrock":
        parts.extend(["--region", cfg.region])
        if cfg.aws_profile:
            parts.extend(["--aws-profile", cfg.aws_profile])
    if cfg.credential_mode != "aws-sso":
        parts.extend(["--credential-mode", cfg.credential_mode])
    if cfg.secret_id:
        parts.extend(["--secret-id", cfg.secret_id])
    if cfg.permission_profile != "upstream":
        parts.extend(["--permission-profile", cfg.permission_profile])
    if not cfg.skills_frontmatter:
        parts.append("--no-frontmatter")
    if cfg.allow_any_provider:
        parts.append("--allow-any-provider")
    if cfg.context_window is not None:
        parts.extend(["--context-window", str(cfg.context_window)])
    if cfg.repo_source:
        parts.extend(["--repo-source", cfg.repo_source])
    if cfg.backend == "airgap":
        if cfg.airgap_claude_bin:
            parts.extend(["--airgap-claude-bin", cfg.airgap_claude_bin])
        if cfg.airgap_ollama_archive:
            parts.extend(["--airgap-ollama-archive", cfg.airgap_ollama_archive])
        if cfg.airgap_models_dir:
            parts.extend(["--airgap-models-dir", cfg.airgap_models_dir])
    import shlex
    return " ".join(shlex.quote(p) for p in parts)


def _interactive_prompt(default_backend: str = "ollama") -> InstallConfig:
    print("protocol-sift multi-backend installer")
    print("Select backend (direct public Anthropic API is disabled by policy):")
    print("  1) bedrock  - AWS Bedrock (Claude native or non-Claude via local LiteLLM)")
    print("  2) ollama   - Local open-weight US/EU model via Ollama")
    print("  3) airgap   - Fully offline pre-staged Ollama + Claude binary")
    choice = input(f"Backend [{default_backend}]: ").strip().lower() or default_backend
    mapping = {"1": "bedrock", "2": "ollama", "3": "airgap"}
    backend = validate_backend(mapping.get(choice, choice))

    model = input("Model ID/tag (leave blank for auto-select): ").strip()
    perm = input("Permission profile [upstream / dfir-safe] (default: upstream): ").strip() or "upstream"

    kwargs: dict = {
        "backend": backend,
        "model": model,
        "permission_profile": perm,
    }
    if backend == "bedrock":
        kwargs["region"] = input("AWS Region [us-east-1]: ").strip() or "us-east-1"
        kwargs["credential_mode"] = input("Credential mode [aws-sso/secrets-manager/env]: ").strip() or "aws-sso"
        if kwargs["credential_mode"] == "aws-sso":
            kwargs["aws_profile"] = input("AWS SSO profile (optional): ").strip()
        elif kwargs["credential_mode"] == "secrets-manager":
            kwargs["secret_id"] = input("AWS Secrets Manager secret ID/ARN: ").strip()
    elif backend == "airgap":
        kwargs["credential_mode"] = "none"
        kwargs["repo_source"] = input("Local protocol-sift repo directory: ").strip()
        kwargs["airgap_claude_bin"] = input("Offline claude binary path: ").strip()
        kwargs["airgap_models_dir"] = input("Offline OLLAMA_MODELS directory: ").strip()
        kwargs["airgap_ollama_archive"] = input("Offline ollama binary/tarball (optional if on PATH): ").strip()
    else:
        kwargs["credential_mode"] = "none"

    return InstallConfig(**kwargs)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="psift-installer", description="Multi-backend installer for SANS protocol-sift")
    sub = parser.add_subparsers(dest="command")

    # Install subcommand (default when --backend or interactive)
    inst = sub.add_parser("install", help="Install protocol-sift for bedrock, ollama, or airgap")
    _add_install_flags(inst)

    # Probe hardware
    sub.add_parser("probe", help="Print detected GPU VRAM, RAM, WSL2, systemd, and compatible models as JSON")

    # GUI server
    gui_p = sub.add_parser("gui", help="Launch localhost web installer GUI")
    gui_p.add_argument("--port", type=int, default=0, help="Port on 127.0.0.1 (0 picks a free port)")
    gui_p.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser")
    gui_p.add_argument("--allow-windows", action="store_true", help="Allow GUI server preview on Windows")

    # Export demo HTML
    demo_p = sub.add_parser("export-demo", help="Generate standalone demo HTML with mock fetch shim")
    demo_p.add_argument("--output", default="demo/psift-installer-demo.html", help="Output HTML path")

    _add_install_flags(parser)
    return parser.parse_args(argv)


def _add_install_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--backend", default=os.environ.get("BACKEND", ""), help=f"One of: {', '.join(ALLOWED_BACKENDS)}")
    p.add_argument("--model", default=os.environ.get("MODEL", ""), help="Model tag or Bedrock model ID")
    p.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"), help="AWS region for Bedrock")
    p.add_argument("--aws-profile", default=os.environ.get("AWS_PROFILE", ""), help="AWS CLI/SSO profile")
    p.add_argument("--credential-mode", default=os.environ.get("CREDENTIAL_MODE", ""), help="aws-sso, secrets-manager, env, keyring, none")
    p.add_argument("--secret-id", default=os.environ.get("SECRET_ID", ""), help="AWS Secrets Manager secret ID/ARN")
    p.add_argument("--permission-profile", default=os.environ.get("PERMISSION_PROFILE", "upstream"), help="upstream or dfir-safe")
    p.add_argument("--no-frontmatter", action="store_true", help="Disable Agent Skills YAML frontmatter injection")
    p.add_argument("--allow-any-provider", action="store_true", help="Bypass default US/EU model provenance filter")
    p.add_argument("--allow-low-mem", action="store_true", help="Allow local install below 8 GB VRAM/RAM")
    p.add_argument("--context-window", type=int, default=None, help="Explicit OLLAMA_CTX / context window")
    p.add_argument("--litellm-port", type=int, default=4000, help="Loopback port for LiteLLM proxy")
    p.add_argument("--repo-source", default=os.environ.get("REPO_SOURCE", ""), help="Existing local protocol-sift directory")
    p.add_argument("--repo-url", default=os.environ.get("REPO_URL", DEFAULT_REPO_URL), help="Git URL to clone")
    p.add_argument("--airgap-claude-bin", default=os.environ.get("AIRGAP_CLAUDE_BIN", ""), help="Offline claude binary")
    p.add_argument("--airgap-ollama-archive", default=os.environ.get("AIRGAP_OLLAMA_ARCHIVE", ""), help="Offline ollama binary or tar.gz")
    p.add_argument("--airgap-models-dir", default=os.environ.get("AIRGAP_MODELS_DIR", ""), help="Offline OLLAMA_MODELS directory")
    p.add_argument("--claude-dir", default=os.environ.get("CLAUDE_DIR", ""), help="Override ~/.claude target directory")
    p.add_argument("--bin-dir", default=os.environ.get("BIN_DIR", ""), help="Override ~/.local/bin target directory")
    p.add_argument("--config-dir", default=os.environ.get("CONFIG_DIR", ""), help="Override ~/.config/psift target directory")
    p.add_argument("--dry-run", action="store_true", help="Validate and print plan without modifying files")
    p.add_argument("--interactive", action="store_true", help="Run interactive terminal prompts")
    p.add_argument("--json", action="store_true", help="Emit JSON output")


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)

    if args.command == "probe":
        hw = detect_hardware()
        payload = {"hardware": hw.to_dict(), "models": compatible_models_for_hardware(hw)}
        print(json.dumps(payload, indent=2))
        return 0

    if args.command == "export-demo":
        from .gui import export_demo_html
        out_path = export_demo_html(Path(args.output))
        print(f"Exported standalone demo HTML -> {out_path}")
        return 0

    if args.command == "gui":
        from .gui import run_gui_server
        return run_gui_server(port=args.port, open_browser=not args.no_browser, allow_windows=args.allow_windows)

    if args.interactive or (not args.backend and sys.stdin.isatty()):
        cfg = _interactive_prompt()
    else:
        if not args.backend:
            print("Error: --backend (bedrock|ollama|airgap) is required in non-interactive mode.", file=sys.stderr)
            return 2
        backend = validate_backend(args.backend)
        cred_mode = args.credential_mode or ("aws-sso" if backend == "bedrock" else "none")
        skills_fm = not args.no_frontmatter and os.environ.get("SKILLS_FRONTMATTER", "1") != "0"
        allow_any = args.allow_any_provider or os.environ.get("ALLOW_ANY_PROVIDER", "0") == "1"
        ctx_win = args.context_window
        if ctx_win is None and os.environ.get("OLLAMA_CTX"):
            ctx_win = int(os.environ["OLLAMA_CTX"])
        cfg = InstallConfig(
            backend=backend,
            model=args.model,
            region=args.region,
            aws_profile=args.aws_profile,
            credential_mode=cred_mode,
            secret_id=args.secret_id,
            permission_profile=args.permission_profile,
            skills_frontmatter=skills_fm,
            allow_any_provider=allow_any,
            allow_low_mem=args.allow_low_mem,
            context_window=ctx_win,
            litellm_port=args.litellm_port,
            repo_source=args.repo_source,
            repo_url=args.repo_url,
            airgap_claude_bin=args.airgap_claude_bin,
            airgap_ollama_archive=args.airgap_ollama_archive,
            airgap_models_dir=args.airgap_models_dir,
            claude_dir=args.claude_dir,
            bin_dir=args.bin_dir,
            config_dir=args.config_dir,
            dry_run=args.dry_run,
        )

    try:
        res = run_install(cfg, log_cb=None if args.json else print)
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"Installation failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res.to_dict(), indent=2))
    else:
        for w in res.warnings:
            print(f"WARNING: {w}")
        print(f"\nDone! Run `{res.launcher_path} --check` to verify, or `{res.launcher_path}` to start.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
