from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO / "plugins/resolve-evals/skills/resolve-evals"
SCRIPT = SKILL_DIR / "scripts/eval_freeze.py"


def write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def run(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


class EvalFreezeTests(unittest.TestCase):
    def test_lock_and_verify_clean_files_and_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            write(root, "evals/cases.jsonl", '{"id":"c1","expected":"ok"}\n')
            write(root, "evals/rubric.md", "# Rubric\nMust be accurate.\n")
            write(root, "grader.py", "def grade(x): return x == 'ok'\n")
            write(root, "src/app.py", "def run(): return 'bad'\n")

            lock_path = root / ".resolve-evals-lock.json"
            locked = run(
                "lock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals",
                "grader.py",
            )
            self.assertEqual(locked.returncode, 0, locked.stderr)
            lock_summary = json.loads(locked.stdout)
            self.assertEqual(lock_summary["locked_files"], 3)
            self.assertEqual(lock_summary["directories"], ["evals"])

            # Editing an unlocked application file must keep verification green.
            write(root, "src/app.py", "def run(): return 'ok'\n")
            verified = run("verify", "--root", str(root), "--lock", str(lock_path))
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            self.assertTrue(json.loads(verified.stdout)["ok"])

    def test_verify_detects_modified_deleted_and_added_eval_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            write(root, "evals/cases.jsonl", '{"id":"c1"}\n')
            write(root, "evals/rubric.md", "strict rule\n")
            lock_path = root / ".resolve-evals-lock.json"
            self.assertEqual(
                run(
                    "lock",
                    "--root",
                    str(root),
                    "--lock",
                    str(lock_path),
                    "--paths",
                    "evals",
                ).returncode,
                0,
            )

            # Silent weakening of rubric + deleted cases + added sneaky file
            write(root, "evals/rubric.md", "lenient rule\n")
            (root / "evals/cases.jsonl").unlink()
            write(root, "evals/extra.jsonl", '{"id":"c2"}\n')

            verified = run("verify", "--root", str(root), "--lock", str(lock_path))
            self.assertEqual(verified.returncode, 2)
            report = json.loads(verified.stdout)
            self.assertFalse(report["ok"])
            self.assertEqual([item["path"] for item in report["modified"]], ["evals/rubric.md"])
            self.assertEqual(report["missing"], ["evals/cases.jsonl"])
            self.assertEqual(report["added"], ["evals/extra.jsonl"])

    def test_unlock_blocks_verify_until_relocked_and_preserves_audit_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            write(root, "evals/rubric.md", "old rubric\n")
            write(root, "evals/cases.jsonl", '{"id":"c1"}\n')
            lock_path = root / ".resolve-evals-lock.json"
            self.assertEqual(
                run(
                    "lock",
                    "--root",
                    str(root),
                    "--lock",
                    str(lock_path),
                    "--paths",
                    "evals",
                ).returncode,
                0,
            )

            # Short/empty reason is rejected.
            bad_unlock = run(
                "unlock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals/rubric.md",
                "--reason",
                "fix",
            )
            self.assertNotEqual(bad_unlock.returncode, 0)

            reason = "User approved: rubric contradicted prompt date format in c1"
            unlocked = run(
                "unlock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals/rubric.md",
                "--reason",
                reason,
            )
            self.assertEqual(unlocked.returncode, 0, unlocked.stderr)

            # Edit approved file; verify still fails with exit 2 because it is still unlocked.
            write(root, "evals/rubric.md", "new rubric aligned with prompt\n")
            while_unlocked = run("verify", "--root", str(root), "--lock", str(lock_path))
            self.assertEqual(while_unlocked.returncode, 2)
            self.assertEqual(
                [item["path"] for item in json.loads(while_unlocked.stdout)["still_unlocked"]],
                ["evals/rubric.md"],
            )

            # status exits 0 while reporting still_unlocked.
            status = run("status", "--root", str(root), "--lock", str(lock_path))
            self.assertEqual(status.returncode, 0)
            self.assertFalse(json.loads(status.stdout)["ok"])

            relocked = run(
                "relock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals/rubric.md",
            )
            self.assertEqual(relocked.returncode, 0, relocked.stderr)
            relock_data = json.loads(relocked.stdout)
            self.assertTrue(relock_data["relocked"][0]["changed"])

            verified = run("verify", "--root", str(root), "--lock", str(lock_path))
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            report = json.loads(verified.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(len(report["unlock_history"]), 1)
            self.assertEqual(report["unlock_history"][0]["reason"], reason)
            self.assertIsNotNone(report["unlock_history"][0]["relocked_at"])

    def test_refuses_symlinks_hardlinks_and_root_escape(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "project"
            outside = base / "outside.txt"
            outside.write_text("secret\n", encoding="utf-8")
            write(root, "evals/real.json", "{}\n")
            (root / "evals/link.json").symlink_to(outside)
            lock_path = root / ".resolve-evals-lock.json"

            escaped = run(
                "lock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "../outside.txt",
            )
            self.assertNotEqual(escaped.returncode, 0)

            linked = run(
                "lock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals/link.json",
            )
            self.assertNotEqual(linked.returncode, 0)

            dir_with_link = run(
                "lock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals",
            )
            self.assertNotEqual(dir_with_link.returncode, 0)

            (root / "evals/link.json").unlink()
            os.link(root / "evals/real.json", root / "evals/hard.json")
            hard = run(
                "lock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals/real.json",
            )
            self.assertNotEqual(hard.returncode, 0)

    def test_refuses_overwrite_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            write(root, "evals/cases.jsonl", '{"id":"c1"}\n')
            lock_path = root / ".resolve-evals-lock.json"
            self.assertEqual(
                run(
                    "lock",
                    "--root",
                    str(root),
                    "--lock",
                    str(lock_path),
                    "--paths",
                    "evals/cases.jsonl",
                ).returncode,
                0,
            )
            second = run(
                "lock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals/cases.jsonl",
            )
            self.assertNotEqual(second.returncode, 0)
            forced = run(
                "lock",
                "--root",
                str(root),
                "--lock",
                str(lock_path),
                "--paths",
                "evals/cases.jsonl",
                "--force",
            )
            self.assertEqual(forced.returncode, 0, forced.stderr)


if __name__ == "__main__":
    unittest.main()
