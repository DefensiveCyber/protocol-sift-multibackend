"""Stdlib-only localhost GUI server and standalone demo HTML exporter."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

from .__main__ import build_cli_command
from .bedrock import discover_bedrock_models
from .catalog import compatible_models_for_hardware
from .hardware import detect_hardware
from .installer import InstallConfig, run_install, validate_config
from .ui_template import render_gui_html


def _config_from_payload(payload: dict[str, Any]) -> InstallConfig:
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object.")

    allowed_keys = {
        "backend",
        "model",
        "region",
        "aws_profile",
        "credential_mode",
        "secret_id",
        "permission_profile",
        "skills_frontmatter",
        "allow_any_provider",
        "allow_low_mem",
        "context_window",
        "repo_source",
        "airgap_claude_bin",
        "airgap_ollama_archive",
        "airgap_models_dir",
        "claude_dir",
        "bin_dir",
        "config_dir",
        "dry_run",
    }
    unknown = set(payload.keys()) - allowed_keys
    if unknown:
        raise ValueError(f"Unsupported fields rejected: {sorted(unknown)}")

    ctx_raw = payload.get("context_window")
    ctx_val = int(ctx_raw) if ctx_raw not in (None, "") else None

    return InstallConfig(
        backend=str(payload.get("backend", "")),
        model=str(payload.get("model", "")),
        region=str(payload.get("region", "us-east-1") or "us-east-1"),
        aws_profile=str(payload.get("aws_profile", "")),
        credential_mode=str(payload.get("credential_mode", "none") or "none"),
        secret_id=str(payload.get("secret_id", "")),
        permission_profile=str(payload.get("permission_profile", "upstream") or "upstream"),
        skills_frontmatter=bool(payload.get("skills_frontmatter", True)),
        allow_any_provider=bool(payload.get("allow_any_provider", False)),
        allow_low_mem=bool(payload.get("allow_low_mem", False)),
        context_window=ctx_val,
        repo_source=str(payload.get("repo_source", "")),
        airgap_claude_bin=str(payload.get("airgap_claude_bin", "")),
        airgap_ollama_archive=str(payload.get("airgap_ollama_archive", "")),
        airgap_models_dir=str(payload.get("airgap_models_dir", "")),
        claude_dir=str(payload.get("claude_dir", "")),
        bin_dir=str(payload.get("bin_dir", "")),
        config_dir=str(payload.get("config_dir", "")),
        dry_run=bool(payload.get("dry_run", False)),
    )


class GuiAppState:
    def __init__(
        self,
        csrf_token: Optional[str] = None,
        install_fn: Callable[..., Any] = run_install,
        discover_fn: Callable[..., list] = discover_bedrock_models,
        hardware_fn: Callable[..., Any] = detect_hardware,
    ) -> None:
        self.csrf_token = csrf_token or secrets.token_urlsafe(24)
        self.install_fn = install_fn
        self.discover_fn = discover_fn
        self.hardware_fn = hardware_fn
        self.jobs: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()


def make_handler(state: GuiAppState) -> type[BaseHTTPRequestHandler]:
    class PsiftGuiHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, data: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str, status: int = 200) -> None:
            raw = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 65536:
                raise ValueError("Invalid request body length.")
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw)

        def _require_csrf(self) -> bool:
            token = self.headers.get("X-PSIFT-Token", "")
            return secrets.compare_digest(token, state.csrf_token)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                self._send_html(render_gui_html(csrf_token=state.csrf_token, demo_mode=False))
                return
            if parsed.path == "/api/state":
                hw = state.hardware_fn()
                self._send_json({
                    "demo_mode": False,
                    "hardware": hw.to_dict(),
                    "models": compatible_models_for_hardware(hw),
                    "ollama_installed": bool(shutil.which("ollama")),
                    "claude_installed": bool(shutil.which("claude")),
                })
                return
            if parsed.path.startswith("/api/jobs/"):
                job_id = parsed.path.rsplit("/", 1)[-1]
                with state.lock:
                    job = state.jobs.get(job_id)
                if not job:
                    self._send_json({"ok": False, "error": "Job not found."}, status=404)
                    return
                self._send_json(job)
                return
            self._send_json({"ok": False, "error": "Not found"}, status=404)

        def do_POST(self) -> None:
            if not self._require_csrf():
                self._send_json({"ok": False, "error": "Missing or invalid X-PSIFT-Token."}, status=403)
                return
            parsed = urllib.parse.urlparse(self.path)
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json({"ok": False, "error": f"Invalid JSON payload: {exc}"}, status=400)
                return

            if parsed.path == "/api/paths/check":
                paths = body.get("paths", {})
                if not isinstance(paths, dict):
                    self._send_json({"ok": False, "error": "'paths' must be an object."}, status=400)
                    return
                results = {}
                for k, v in paths.items():
                    p_str = str(v or "").strip()
                    exists = bool(p_str and Path(p_str).expanduser().exists())
                    results[str(k)] = {"path": p_str, "exists": exists}
                self._send_json({"ok": True, "results": results})
                return

            if parsed.path == "/api/bedrock/discover":
                try:
                    models = state.discover_fn(
                        region=str(body.get("region", "us-east-1")),
                        aws_profile=str(body.get("aws_profile", "")),
                        allow_any_provider=bool(body.get("allow_any_provider", False)),
                    )
                    self._send_json({"ok": True, "models": [m.to_dict() for m in models]})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if parsed.path == "/api/preview-command":
                try:
                    cfg = _config_from_payload(body)
                    validate_config(cfg)
                    self._send_json({"ok": True, "command": build_cli_command(cfg)})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if parsed.path == "/api/install":
                try:
                    cfg = _config_from_payload(body)
                    validate_config(cfg)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return

                job_id = secrets.token_hex(8)
                with state.lock:
                    state.jobs[job_id] = {"status": "running", "ok": False, "logs": ["Queued install..."]}

                def worker() -> None:
                    def append_log(msg: str) -> None:
                        with state.lock:
                            state.jobs[job_id]["logs"].append(msg)

                    try:
                        res = state.install_fn(cfg, log_cb=append_log)
                        with state.lock:
                            state.jobs[job_id]["status"] = "done"
                            state.jobs[job_id]["ok"] = True
                            state.jobs[job_id]["result"] = res.to_dict()
                    except Exception as exc:
                        with state.lock:
                            state.jobs[job_id]["status"] = "error"
                            state.jobs[job_id]["ok"] = False
                            state.jobs[job_id]["error"] = str(exc)

                threading.Thread(target=worker, daemon=True).start()
                self._send_json({"ok": True, "job_id": job_id})
                return

            self._send_json({"ok": False, "error": "Not found"}, status=404)

    return PsiftGuiHandler


def create_gui_server(
    port: int = 0,
    state: Optional[GuiAppState] = None,
) -> tuple[ThreadingHTTPServer, GuiAppState]:
    app_state = state or GuiAppState()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app_state))
    return server, app_state


def export_demo_html(output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    html = render_gui_html(csrf_token="demo-token", demo_mode=True)
    output_path.write_text(html, encoding="utf-8")
    return output_path


def run_gui_server(port: int = 0, open_browser: bool = True, allow_windows: bool = False) -> int:
    if os.name == "nt" and not allow_windows:
        print(
            "psift GUI installer targets Linux / SANS SIFT (including WSL2).\n"
            "On Windows, run `.\\Install-ProtocolSiftWSL.ps1` to provision WSL2 + SIFT and launch inside WSL,\n"
            "open `demo/psift-installer-demo.html` to preview the UI, or pass `--allow-windows` for local preview.",
            file=sys.stderr,
        )
        return 0

    server, _ = create_gui_server(port=port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    print(f"protocol-sift GUI listening on {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down GUI server.")
    finally:
        server.server_close()
    return 0
