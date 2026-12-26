import json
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

    def command(self, script, *args, stdin=""):
        return subprocess.run(
            [sys.executable, "-B", SCRIPTS / f"{script}.py", *args],
            cwd=self.root, input=stdin, text=True, capture_output=True, timeout=8,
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

    def test_generated_pages_embed_line_seed_jp_without_remote_fonts(self):
        import base64
        demo = self.root / "demo"
        shutil.copytree(SCRIPTS.parents[2] / "examples/demo", demo)
        (demo / "report.html").unlink()
        for command, directory, name in (("report", "demo", "report"), ("dashboard", ".", "index")):
            with self.subTest(command=command):
                result = self.command(command, directory)
                self.assertEqual(result.returncode, 0, result.stderr)
                page = (self.root / directory / (name + ".html")).read_text(encoding="utf-8")
                self.assertIn("font-src data:;", page)
                self.assertIn('font-family:"LINE Seed JP"', page)
                self.assertEqual(page.count("data:font/woff2;base64,"), 1)
                data = page.split("data:font/woff2;base64,", 1)[1].split(")", 1)[0]
                font = SCRIPTS.parent / "assets/LINESeedJP-Regular.woff2"
                self.assertTrue(base64.b64decode(data, validate=True) == font.read_bytes())
                self.assertIn("© LY Corporation", page)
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

    def test_check_rejects_an_unrenderable_report_and_preserves_the_old_page(self):
        (self.root / "extracts.json").write_text('{"title":"demo","claims":[{}]}', encoding="utf-8")
        report = self.root / "report.html"
        report.write_text("previous", encoding="utf-8")
        for mode in (("--check",), ()):
            result = self.command("report", self.root, *mode)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("照合 OK", result.stdout)
            self.assertIn("extracts.json", result.stderr)
            self.assertEqual(report.read_text(encoding="utf-8"), "previous")

    def test_bad_record_cannot_leak_a_query_or_append_part_of_the_batch(self):
        good = {"query": "test", "hits": []}
        for item, field in (
            ({"by": "private"}, "query"),
            ({"query": "private", "hits": {}}, "hits"),
            ({"query": "private", "hits": [{"url": "https://example.test", "also": 8}]}, "also"),
            ({"query": "private", "hits": [{"url": "https://example.test", "also": "abc"}]}, "also"),
            ({"query": "private", "hits": [{"url": "https://example.test", "also": [1]}]}, "also"),
            ({"query": "private", "hits": [], "round": -1}, "round"),
        ):
            with self.subTest(field=field):
                result = self.command("digest", "add", self.root, "--round", "1", stdin=json.dumps([good, item]))
                self.assertEqual(result.returncode, 1)
                self.assertIn("2件目", result.stderr)
                self.assertIn(field, result.stderr)
                self.assertNotIn("private", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((self.root / "queries.jsonl").exists())

    def test_report_errors_identify_the_quote_without_its_filename(self):
        quote = {"file": "private.txt", "line": 1, "text": "private"}
        data = {"claims": [{"quotes": [quote]}]}
        (self.root / "extracts.json").write_text(json.dumps(data), encoding="utf-8")
        result = self.command("report", self.root, "--check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("claims[0].quotes[0]", result.stdout)
        self.assertNotIn("private", result.stdout + result.stderr)

    def test_query_errors_report_the_physical_line_but_no_query_or_directory(self):
        (self.root / "digest.json").write_text("{}", encoding="utf-8")
        for invalid in ('{"query":"private","hits":{}}', '{"query":"private",'):
            (self.root / "queries.jsonl").write_text("\n\n" + invalid + "\n", encoding="utf-8")
            result = self.command("digest", self.root, "--check")
            self.assertEqual(result.returncode, 1)
            self.assertIn("queries.jsonl:3", result.stderr)
            self.assertNotIn("private", result.stderr)
            self.assertNotIn(str(self.root), result.stderr)

    def test_missing_inputs_identify_the_file_without_printing_a_traceback(self):
        for script, name in (("report", "extracts.json"), ("digest", "digest.json")):
            with self.subTest(script=script):
                result = self.command(script, ".", "--check")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
