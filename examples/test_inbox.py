"""Exercise the complete inbox with fictitious sources and a thread URL."""
import concurrent.futures
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "core/inbox.py"


class TestInbox(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / "notes").mkdir()

    def cli(self, *args, check=True):
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), *args], capture_output=True, text=True)
        if not check:
            return result
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def note(self, name, description, body="A source with a useful observation."):
        path = self.root / "notes" / name
        path.write_text(f"---\ntype: note\nstatus: captured\ndescription: {description}\norigin: Example app\nupdated: 2026-01-01\n---\n\n{body}\n")
        return path

    def test_handoff_and_retries(self):
        original = self.note("example-note.md", "A note about the example", "Open something now.")
        self.assertEqual(self.cli("scan")["created"], ["N-0001"])
        self.assertEqual(self.cli("get", "N-0001", "--body")["body"].strip(), "Open something now.")
        self.assertNotEqual(self.cli("approve", "N-0001", "--project", "example", check=False).returncode, 0)
        self.cli("suggest", "N-0001", "--summary", "Suggested destination", "--project", "example")
        first = self.cli("approve", "N-0001", "--project", "example")
        second = self.cli("approve", "N-0001", "--project", "example")
        self.assertEqual(first["dispatch"], second["dispatch"])
        link = "t3-thread://example/project/thread"
        args = ("route", "N-0001", "--dispatch", first["dispatch"], "--thread", link)
        self.assertEqual(self.cli(*args), self.cli(*args))
        self.assertTrue(self.cli("start", "N-0001")["worked_at"])
        self.cli("close", "N-0001", "--result", "Decision in the example project", "--result-url", "https://example.org/decisions/example")
        shutil.copyfile(original, self.root / "notes" / "retry.md")
        self.assertEqual(self.cli("scan")["created"], [])
        self.assertEqual(len(self.cli("list")), 1)
        self.assertEqual(self.cli("get", "N-0001")["status"], "closed")
        self.assertIn("[Decision in the example project](https://example.org/decisions/example)", (self.root / "index.md").read_text())
        (self.root / "README.md").unlink()
        self.cli("scan")
        self.assertIn("## closed", (self.root / "README.md").read_text())

    def test_simultaneous_scans_use_unique_ids(self):
        self.note("first.md", "First")
        self.note("second.md", "Second")
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.cli("scan"), range(2)))
        self.assertEqual(sorted(note_id for run in results for note_id in run["created"]), ["N-0001", "N-0002"])

    def test_changed_source_is_flagged_without_allocating_a_new_identity(self):
        self.note("first.md", "First")
        self.cli("scan")
        self.note("first.md", "Changed")
        report = self.cli("scan")
        self.assertEqual(report["created"], [])
        self.assertEqual(report["invalid"][0]["error"], "captured source was edited")
        self.assertNotEqual(self.cli("get", "N-0001", "--body", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
