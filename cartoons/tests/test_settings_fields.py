import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.settings_fields import report


class SettingsFieldsTests(TestCase):
    def test_only_names_from_values_and_conditions(self):
        source = '''
SECRET_KEY = "secret-string"
DATABASES = {"default": {"PASSWORD": "secret-password",
                        "secret-dict-key": "secret-value"}}
EMAIL_HOST_PASSWORD = get_value("secret-argument")
if check("secret-condition"):
    LEAF_BOT_TOKEN = "secret-token"
# secret-comment
'''
        output, partial = report(source)
        self.assertFalse(partial)
        self.assertEqual(output.splitlines(), [
            "SECRET_KEY", "DATABASES", "  DATABASES.default",
            "  DATABASES.default.PASSWORD", "  DATABASES.default.<other key>",
            "EMAIL_HOST_PASSWORD", "LEAF_BOT_TOKEN (conditional)",
        ])
        self.assertNotIn("secret-", output)

    def test_comparison_includes_optional_and_repeated_fields(self):
        source = 'DEBUG = False\nif not DEBUG:\n    DEBUG = True\nEXTRA = 1'
        template = 'DEBUG = True\nSECRET_KEY = ""\n# LEAF_PAY = ""\n'
        output, partial = report(source, template)
        self.assertFalse(partial)
        self.assertIn("Repeated assignments:\nDEBUG", output)
        self.assertIn("Absent active template fields:\nSECRET_KEY", output)
        self.assertIn("Absent optional template fields:\nLEAF_PAY", output)
        self.assertIn("Not in template:\nEXTRA", output)

    def test_unsupported_statement_is_not_executed_or_printed(self):
        output, partial = report('raise Exception("secret-message")')
        self.assertTrue(partial)
        self.assertEqual(output.strip(), "Unsupported statements on lines: 1")

    def test_syntax_error_does_not_print_source_line(self):
        script = Path(__file__).resolve().parents[2] / "scripts"
        with TemporaryDirectory() as root:
            path = Path(root) / "local_settings.py"
            source = 'SECRET_KEY = "secret-syntax-error\n'
            path.write_text(source, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(script / "settings_fields.py"),
                 str(path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("secret-syntax-error", result.stderr)
            self.assertEqual(path.read_text(encoding="utf-8"), source)
