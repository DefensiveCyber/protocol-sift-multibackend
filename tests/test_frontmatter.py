import unittest

from psift_installer.frontmatter import (
    ensure_skill_frontmatter,
    parse_frontmatter,
    validate_frontmatter,
)


class TestFrontmatter(unittest.TestCase):
    def test_injection_and_idempotency(self):
        raw = "# Memory Analysis\n\nRun Volatility 3 plugins like `windows.pslist` and `windows.pstree`.\n"
        once = ensure_skill_frontmatter(raw, "memory-analysis")
        self.assertEqual(validate_frontmatter(once), [])
        fields, body = parse_frontmatter(once)
        self.assertEqual(fields["name"], "memory-analysis")
        self.assertIn("Volatility 3", fields["description"])
        self.assertIn("# Memory Analysis", body)

        twice = ensure_skill_frontmatter(once, "memory-analysis")
        self.assertEqual(once, twice)

    def test_yaml_quoting_special_chars(self):
        raw = "# Custom Skill\n\nInspect `C:\\Windows\\System32`: parse \"Registry\" hives.\n"
        out = ensure_skill_frontmatter(raw, "Windows_Artifacts")
        self.assertEqual(validate_frontmatter(out), [])
        fields, _ = parse_frontmatter(out)
        self.assertEqual(fields["name"], "windows-artifacts")


if __name__ == "__main__":
    unittest.main()
