#!/usr/bin/env python3
"""The public repo's pre-commit guard (tools/sensitive-data-guard.sh) against the two
staged shapes an outside review (2026-12-04, D8) found fail-open in the private repo's
guard: a staged file with a non-ASCII name, and a renamed file with lines appended.

Each case runs the guard in a throwaway git repo on synthetic content. The leak line is
assembled at run time from pieces, so this file's own source never matches the guard
(the guard scans the added lines of every staged file, this one included).

Run:  python -m unittest test_sensitive_guard
"""

import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "tools", "sensitive-data-guard.sh")
SH = shutil.which("sh") or shutil.which("bash")
GIT = shutil.which("git")

# a guard word and a figure on one line, built so no source line here carries both
WORD = "".join(["He", "ld"])
LEAK = WORD + " " + str(1200) + " " + "".join(["sha", "res"]) + " since July."


@unittest.skipUnless(SH and GIT and os.path.exists(GUARD), "needs sh, git and the guard script")
class SensitiveGuardStagedShapes(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="dp-guard-")
        self.git("init", "-q")
        self.git("config", "core.quotePath", "true")      # git's default, pinned
        self.git("config", "core.autocrlf", "false")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.env = {k: v for k, v in os.environ.items() if k != "ALLOW_SENSITIVE"}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def git(self, *args):
        return subprocess.run([GIT] + list(args), cwd=self.d, capture_output=True, text=True, encoding="utf-8")

    def write(self, rel, text):
        with open(os.path.join(self.d, rel), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def guard(self):
        return subprocess.run([SH, GUARD], cwd=self.d, capture_output=True, text=True, encoding="utf-8", env=self.env)

    def test_control_a_plain_added_leak_is_blocked(self):
        self.write("notes.md", "Public notes.\n" + LEAK + "\n")
        self.git("add", "-A")
        self.assertEqual(self.guard().returncode, 1)

    def test_non_ascii_filename_leak_is_blocked(self):
        self.write("notes-café.md", "Public notes.\n" + LEAK + "\n")
        self.git("add", "-A")
        self.assertIn('"notes-caf\\303\\251.md"', self.git("diff", "--cached", "--name-only").stdout)
        self.assertEqual(self.guard().returncode, 1)

    def _renamed(self, tail):
        body = "".join("Line %d of a public note about a fund's own filings.\n" % i for i in range(40))
        self.write("old-name.md", body)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("mv", "old-name.md", "new-name.md")
        self.write("new-name.md", body + tail)
        self.git("add", "-A")
        return self.git("diff", "--cached", "--name-status").stdout

    def test_renamed_file_with_appended_leak_is_blocked(self):
        ns = self._renamed(LEAK + "\n")
        self.assertRegex(ns, r"(?m)^R\d+\s+old-name\.md\s+new-name\.md")
        self.assertEqual(self.guard().returncode, 1)

    def test_local_word_file_extends_the_rule(self):
        # a made-up firm name, private to this clone's git dir; the public list never names one
        line = "Zorblax " + str(1200) + " " + "".join(["sha", "res"]) + "\n"
        self.write("notes.md", line)
        self.git("add", "-A")
        self.assertEqual(self.guard().returncode, 0, "without the local file the generic list does not know the word")
        gd = self.git("rev-parse", "--git-common-dir").stdout.strip()
        with open(os.path.join(self.d, gd, "sensitive-words"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# local only\nzorblax\n")
        self.assertEqual(self.guard().returncode, 1)

    def test_clean_rename_passes(self):
        self._renamed("")
        self.assertEqual(self.guard().returncode, 0)


if __name__ == "__main__":
    unittest.main()
