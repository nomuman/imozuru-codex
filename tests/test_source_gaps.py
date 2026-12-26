import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/imozuru/scripts"))
import report


class SourceGapsTest(unittest.TestCase):
    def test_distinguishes_last_file_other_files_and_no_quotes(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder)
            claims = [
                {"claim": "many", "quotes": [{"file": "a"}, {"file": "b"}]},
                {"claim": "only <one>", "quotes": [{"file": "a"}, {"file": "./a"}]},
                {"claim": "none", "quotes": []},
            ]
            html = report.source_gaps(src, claims)
            self.assertIn('href="#claim-2"', html)
            self.assertNotIn('href="#claim-3"', html)
            self.assertIn('only &lt;one&gt;', html)
            self.assertIn('別のファイルにも引用あり', html)
            self.assertEqual(report.source_gaps(src, [claims[-1]]), "")

    def test_demo_and_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            topic = Path(folder) / "study"
            shutil.copytree(ROOT / "examples/demo", topic)
            output = topic / "report.html"
            output.unlink(missing_ok=True)
            command = [sys.executable, "-B", report.__file__, str(topic)]
            subprocess.run([*command, "--check"], check=True, capture_output=True)
            self.assertFalse(output.exists())
            subprocess.run(command, check=True, capture_output=True)
            page = output.read_text(encoding="utf-8")
            self.assertIn('id="claim-2"', page)
            self.assertIn('href="#claim-2"', page)
            self.assertIn("sample-paper.txt", page)
            extracts = topic / "extracts.json"
            data = json.loads(extracts.read_text(encoding="utf-8"))
            data["claims"][0]["quotes"][0]["text"] = "made up"
            extracts.write_text(json.dumps(data), encoding="utf-8")
            result = subprocess.run(command, capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(output.read_text(encoding="utf-8"), page)

    def test_losing_numbers_even_when_other_quotes_survive(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder)
            claims = [{"claim": "１２ cases, 9 improved, 20% or 7.5%? <script>", "quotes": [
                {"file": "a", "text": "9 of 12 at 7.5%"},
                {"file": "./a", "text": "12", "ja": "20%"},
                {"file": "b", "text": "9 of 120 at 17.5%", "ja": "12 cases"},
            ]}]
            page = report.source_gaps(src, claims)
            self.assertIn("残る引用から消える数字　12、7.5", page)
            self.assertEqual(page.count("残る引用から消える数字"), 1)
            self.assertNotIn("<script>", page)
            claims[0]["quotes"].append({"file": "c", "text": "12 and 7.5"})
            self.assertNotIn("残る引用から消える数字", report.source_gaps(src, claims))

    def test_do_not_match_part_of_decimal_or_thousands(self):
        with tempfile.TemporaryDirectory() as folder:
            claims = [{"claim": "12,000 and 5", "quotes": [
                {"file": "a", "text": "12,000 of 20,000. 17.5"},
                {"file": "b", "text": "12 out of 100"},
            ]}]
            page = report.source_gaps(Path(folder), claims)
            self.assertIn("残る引用から消える数字　12,000", page)
            self.assertNotIn("12,000、5", page)

    def test_partial_numbers_and_ellipsis_do_not_pass_quote_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "sources"
            src.mkdir()
            for original, cropped in [
                ("112例", "12例"), ("112例", "11"), ("１１２例", "１２例"),
                ("1,234.56", "1,234"), ("1,234.56", "234.56"), ("1,234.56", ".56"),
                ("1,234.56", "1…56"), ("１，２３４．５６", "１，２３４"),
                (".5", "5"), ("．５", "５"), ("0.5", ".5"), ("-12", "12"), ("１２３", "１…３"),
            ]:
                with self.subTest(original=original, cropped=cropped):
                    (src / "a").write_text(original, encoding="utf-8")
                    quote = dict(file="a", line=1, text=cropped)
                    self.assertFalse(report.verify(src, quote)[0])
                    self.assertTrue(report.verify(src, dict(quote, text=original))[0])

    def test_partial_match_does_not_mask_a_later_complete_number(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "sources"
            src.mkdir()
            (src / "a").write_text("112例。12例のうち1,005例。5例、.5％。", encoding="utf-8")
            for text in ("12例", "12例…5例", "5例、.5％", "例のうち1,005例"):
                self.assertTrue(report.verify(src, dict(file="a", line=1, text=text))[0], text)
            self.assertEqual(report.number_tokens("．５% と 1,234.5"), [".5", "1,234.5"])

    def test_cropped_quote_leaves_previous_report_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            topic = Path(folder) / "study"
            shutil.copytree(ROOT / "examples/demo", topic)
            output = topic / "report.html"
            previous = output.read_bytes()
            (topic / "sources/a").write_text("112例", encoding="utf-8")
            (topic / "sources/b").write_text("効果あり", encoding="utf-8")
            data = {"title": "Test", "question": "Q", "stopped": "Done", "claims": [
                {"claim": "12例で効果あり", "status": "根拠あり", "quotes": [
                    {"file": "a", "line": 1, "text": "12例"},
                    {"file": "b", "line": 1, "text": "効果あり"}]}]}
            (topic / "extracts.json").write_text(json.dumps(data), encoding="utf-8")
            result = subprocess.run([sys.executable, "-B", report.__file__, str(topic)], capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(output.read_bytes(), previous)
