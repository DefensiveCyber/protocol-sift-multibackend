import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from psift_installer.bedrock import BedrockModelEntry
from psift_installer.gui import GuiAppState, export_demo_html, make_handler
from psift_installer.hardware import GpuDevice, HardwareInfo


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


class TestGuiServerAndDemo(unittest.TestCase):
    def setUp(self):
        hw = HardwareInfo(
            gpus=(GpuDevice("NVIDIA GeForce RTX 3090 Ti", 24576),),
            total_vram_gb=24.0,
            system_ram_gb=32.0,
            is_wsl2=True,
            has_systemd=False,
        )
        self.state = GuiAppState(
            csrf_token="test-csrf-token",
            hardware_fn=lambda: hw,
            discover_fn=lambda **_: [
                BedrockModelEntry("us.anthropic.claude-sonnet-4-20250514-v1:0", "Anthropic", "Claude Sonnet 4", True, True, False)
            ],
        )
        self.handler_cls = make_handler(self.state)

    def _req(self, path, method="GET", body=None, token="test-csrf-token"):
        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        header_lines = [
            f"{method} {path} HTTP/1.1",
            "Host: 127.0.0.1",
            "Content-Type: application/json",
            f"Content-Length: {len(payload)}",
        ]
        if token is not None:
            header_lines.append(f"X-PSIFT-Token: {token}")
        raw = ("\r\n".join(header_lines) + "\r\n\r\n").encode("utf-8") + payload
        sock = _FakeSocket(raw)
        self.handler_cls(sock, ("127.0.0.1", 54321), None)
        resp_raw = sock._wfile.getvalue()
        head, _, resp_body = resp_raw.partition(b"\r\n\r\n")
        status_line = head.decode("utf-8").splitlines()[0]
        status = int(status_line.split(" ", 2)[1])
        return status, json.loads(resp_body.decode("utf-8"))

    def test_csrf_and_anthropic_rejection_and_preview_command(self):
        status, _ = self._req("/api/preview-command", method="POST", body={"backend": "ollama"}, token="wrong")
        self.assertEqual(status, 403)

        status, data = self._req("/api/preview-command", method="POST", body={"backend": "anthropic"})
        self.assertEqual(status, 400)
        self.assertIn("disabled by security policy", data["error"])

        status, data = self._req(
            "/api/preview-command",
            method="POST",
            body={"backend": "ollama", "model": "gpt-oss:20b", "permission_profile": "dfir-safe"},
        )
        self.assertEqual(status, 200)
        self.assertIn("--backend ollama", data["command"])
        self.assertIn("--permission-profile dfir-safe", data["command"])

    def test_state_bedrock_discover_and_unknown_field_rejected(self):
        status, state = self._req("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["hardware"]["total_vram_gb"], 24.0)

        status, disc = self._req("/api/bedrock/discover", method="POST", body={"region": "us-east-1"})
        self.assertEqual(status, 200)
        self.assertEqual(len(disc["models"]), 1)

        # Reject unallow-listed fields (e.g. sudo_password injection)
        status, bad = self._req(
            "/api/install",
            method="POST",
            body={"backend": "ollama", "sudo_password": "secret"},
        )
        self.assertEqual(status, 400)
        self.assertIn("Unsupported fields rejected", bad["error"])

    def test_dry_run_install_job_via_gui(self):
        status, started = self._req(
            "/api/install",
            method="POST",
            body={"backend": "ollama", "model": "gpt-oss:20b", "dry_run": True},
        )
        self.assertEqual(status, 200)
        job_id = started["job_id"]
        for _ in range(30):
            _, job = self._req(f"/api/jobs/{job_id}")
            if job["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["ok"])
        self.assertTrue(any("[dry-run]" in line for line in job["logs"]))

    def test_demo_export_contains_mock_shim_and_no_sudo_box(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = export_demo_html(Path(tmp) / "demo.html")
            html = out.read_text(encoding="utf-8")
            self.assertIn("DEMO PREVIEW", html)
            self.assertIn("window.fetch = async function", html)
            self.assertNotIn("sudo_password", html)


if __name__ == "__main__":
    unittest.main()
