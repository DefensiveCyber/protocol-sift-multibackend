import shutil
import subprocess
import unittest
from pathlib import Path


PS1_PATH = Path(__file__).resolve().parent.parent / "Install-ProtocolSiftWSL.ps1"


class TestPowerShellWizard(unittest.TestCase):
    def test_powershell_syntax_ast_valid(self):
        ps_exe = shutil.which("powershell.exe") or shutil.which("powershell")
        if not ps_exe:
            self.skipTest("powershell.exe not available")
        cmd = [
            ps_exe,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                f"$errors = $null; $tokens = $null; "
                f"[void][System.Management.Automation.Language.Parser]::ParseFile('{PS1_PATH}', [ref]$tokens, [ref]$errors); "
                f"if ($errors.Count -gt 0) {{ $errors | ForEach-Object {{ Write-Error $_.Message }}; exit 1 }}"
            ),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_powershell_dry_run_and_anthropic_rejection(self):
        ps_exe = shutil.which("powershell.exe") or shutil.which("powershell")
        if not ps_exe:
            self.skipTest("powershell.exe not available")

        ok_cmd = [
            ps_exe,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(PS1_PATH),
            "-Backend",
            "ollama",
            "-PermissionProfile",
            "dfir-safe",
            "-DryRun",
        ]
        proc = subprocess.run(ok_cmd, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("[DRY-RUN]", proc.stdout)
        self.assertIn("cast install --mode=server teamdfir/sift-saltstack", proc.stdout)
        self.assertIn("--permission-profile", proc.stdout)

        bad_cmd = [
            ps_exe,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(PS1_PATH),
            "-Backend",
            "anthropic",
            "-DryRun",
        ]
        bad_proc = subprocess.run(bad_cmd, capture_output=True, text=True, check=False)
        self.assertNotEqual(bad_proc.returncode, 0)
        self.assertIn("disabled by security policy", bad_proc.stderr + bad_proc.stdout)


if __name__ == "__main__":
    unittest.main()
