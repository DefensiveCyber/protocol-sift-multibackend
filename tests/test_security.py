import tempfile
import unittest
from pathlib import Path

from psift_installer.security import (
    apply_permission_profile,
    render_psift_key_script,
    safe_resolve_inside,
    validate_aws_region,
    validate_model_id,
    validate_secret_id,
)


class TestSecurity(unittest.TestCase):
    def test_safe_resolve_inside_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            (root / "CLAUDE.md").write_text("# test", encoding="utf-8")
            resolved = safe_resolve_inside(root, "CLAUDE.md")
            self.assertEqual(resolved, (root / "CLAUDE.md").resolve())

            with self.assertRaises(ValueError):
                safe_resolve_inside(root, "../outside.txt")
            with self.assertRaises(ValueError):
                safe_resolve_inside(root, "/etc/passwd")

    def test_permission_profiles_strip_secrets_and_add_dfir_safe(self):
        upstream = {
            "permissions": {"allow": ["Bash(*)"], "deny": ["Bash(sudo *)"]},
            "env": {"ANTHROPIC_API_KEY": "sk-ant-leak", "CUSTOM_OK": "1"},
        }
        clean_up = apply_permission_profile(upstream, "upstream")
        self.assertNotIn("ANTHROPIC_API_KEY", clean_up["env"])
        self.assertEqual(clean_up["env"]["CUSTOM_OK"], "1")
        self.assertEqual(clean_up["permissions"]["allow"], ["Bash(*)"])

        dfir = apply_permission_profile(upstream, "dfir-safe")
        self.assertIn("Bash(dd *)", dfir["permissions"]["deny"])
        self.assertIn("Bash(mkfs*)", dfir["permissions"]["deny"])
        self.assertIn("Write", dfir["permissions"]["ask"])
        self.assertIn("Edit", dfir["permissions"]["ask"])

    def test_input_validators_reject_injection(self):
        self.assertEqual(validate_aws_region("us-east-1"), "us-east-1")
        with self.assertRaises(ValueError):
            validate_aws_region("us-east-1; rm -rf /")
        with self.assertRaises(ValueError):
            validate_secret_id("bad secret with spaces")
        with self.assertRaises(ValueError):
            validate_model_id("model;whoami")

    def test_psift_key_helper_rendering(self):
        script = render_psift_key_script("secrets-manager", region="us-west-2", secret_id="dfir/psift", aws_profile="soc")
        self.assertIn("secretsmanager", script)
        self.assertIn("aws-export", script)
        self.assertIn("'dfir/psift'", script)
        self.assertIn("'soc'", script)
        compile(script, "psift-key", "exec")


if __name__ == "__main__":
    unittest.main()
