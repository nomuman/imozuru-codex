import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/imozuru/scripts"


class CommandTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def command(self, script, *args):
        return subprocess.run(
            [sys.executable, "-B", SCRIPTS / f"{script}.py", *args],
            cwd=self.root, input="", text=True, capture_output=True, timeout=8,
        )

    def test_help_works_outside_a_research_folder(self):
        for script in ("dashboard", "report", "digest"):
            with self.subTest(script=script):
                result = self.command(script, "--help")
                self.assertEqual(result.returncode, 0)
                self.assertIn("--help", result.stdout)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_dashboard_rejects_incomplete_or_conflicting_modes_before_writing(self):
        for args in [("--runs",), ("--out",), ("--bundle",), ("--dmp",), ("--dump", "--out", "x"),
                     ("--bundle", "x", "--out", "y"), ("--serve", "65536")]:
            with self.subTest(args=args):
                result = self.command("dashboard", ".", *args)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_dashboard_accepts_options_before_root_and_keeps_dump_read_only(self):
        (self.root / "books").mkdir()
        result = self.command("dashboard", "--dump", ".")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split("\t")[:4], ["books", "-", "-", "0"])
        self.assertFalse((self.root / "index.html").exists())

    def test_generated_pages_do_not_fetch_remote_fonts(self):
        demo = self.root / "demo"
        shutil.copytree(SCRIPTS.parents[2] / "examples/demo", demo)
        (demo / "report.html").unlink()
        for command, directory, name in (("report", "demo", "report"), ("dashboard", ".", "index")):
            with self.subTest(command=command):
                result = self.command(command, directory)
                self.assertEqual(result.returncode, 0, result.stderr)
                page = (self.root / directory / (name + ".html")).read_text(encoding="utf-8")
                self.assertFalse("fonts.googleapis.com" in page)
                self.assertFalse("fonts.gstatic.com" in page)

    def test_bad_option_cannot_replace_an_existing_report(self):
        for script in ("report", "digest"):
            with self.subTest(script=script):
                report = self.root / (script + ".html")
                report.write_text("previous", encoding="utf-8")
                result = self.command(script, ".", "--chek")
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(report.read_text(encoding="utf-8"), "previous")

    def test_malformed_extract_file_never_replaces_the_page(self):
        output = self.root / "report.html"
        output.write_text("previous", encoding="utf-8")
        for broken in ("{", "[]", '{"title": "private", "claims": [{}]}'):
            (self.root / "extracts.json").write_text(broken, encoding="utf-8")
            result = self.command("report", ".")
            self.assertEqual(result.returncode, 2)
            self.assertIn("extracts.json", result.stderr)
            self.assertNotIn("private", result.stderr)
            self.assertEqual(output.read_text(encoding="utf-8"), "previous")

    def test_missing_inputs_identify_the_file_without_printing_a_traceback(self):
        for script, name in (("report", "extracts.json"), ("digest", "digest.json")):
            with self.subTest(script=script):
                result = self.command(script, ".", "--check")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
