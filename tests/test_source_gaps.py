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
