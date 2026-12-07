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

    # ---- review F (2026-12-07): shapes that turned the patch into nothing to scan ----
    def write_bytes(self, rel, data):
        with open(os.path.join(self.d, rel), "wb") as fh:
            fh.write(data)

    def test_nul_byte_file_leak_is_blocked(self):
        self.write_bytes("a.md", b"x\x00bin\n" + LEAK.encode() + b"\n")
        self.git("add", "-A")
        self.assertEqual(self.guard().returncode, 1)

    def test_minus_diff_attribute_leak_is_blocked(self):
        self.write(".gitattributes", "*.md -diff\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "attrs")
        self.write("a.md", "x\n" + LEAK + "\n")
        self.git("add", "-A")
        self.assertEqual(self.guard().returncode, 1)

    def test_diff_external_leak_is_blocked(self):
        self.git("config", "diff.external", "true")
        self.write("a.md", "x\n" + LEAK + "\n")
        self.git("add", "-A")
        self.assertEqual(self.guard().returncode, 1)

    def test_line_starting_plus_plus_is_scanned(self):
        self.write("a.md", "x\n++" + LEAK + "\n")
        self.git("add", "-A")
        self.assertEqual(self.guard().returncode, 1)

    def test_type_change_leak_is_blocked(self):
        def blob(text):
            return subprocess.run([GIT, "hash-object", "-w", "--stdin"], cwd=self.d, input=text,
                                  capture_output=True, text=True, encoding="utf-8").stdout.strip()
        self.git("update-index", "--add", "--cacheinfo", "120000,%s,link.md" % blob("target.md"))
        self.git("commit", "-q", "-m", "link")
        self.git("update-index", "--cacheinfo", "100644,%s,link.md" % blob("x\n" + LEAK + "\n"))
        self.assertRegex(self.git("diff", "--cached", "--name-status").stdout, r"(?m)^T\s+link\.md")
        self.assertEqual(self.guard().returncode, 1)

    # ---- review G (2026-12-07): the local word file; synthetic words only ----
    def words(self, text, crlf=False):
        gd = self.git("rev-parse", "--git-common-dir").stdout.strip()
        with open(os.path.join(self.d, gd, "sensitive-words"), "w", encoding="utf-8",
                  newline="\r\n" if crlf else "\n") as fh:
            fh.write(text)

    def test_invalid_word_line_blocks_and_prints_nothing_of_the_file(self):
        self.write("notes.md", "A public line with no figure.\n")
        self.git("add", "-A")
        self.words("# local only\nzorblax\nquuxword(\n")
        r = self.guard()
        self.assertEqual(r.returncode, 1, "an invalid line must block, not silently disable the list")
        out = r.stdout + r.stderr
        self.assertIn("1 line(s) of the local word list", out)
        for w in ("zorblax", "quuxword", "local only"):
            self.assertNotIn(w, out)

    def test_invalid_word_line_blocks_even_with_allow_sensitive(self):
        self.write("notes.md", "A public line.\n")
        self.git("add", "-A")
        self.words("zorblax\n(\n")
        self.env["ALLOW_SENSITIVE"] = "1"
        self.assertEqual(self.guard().returncode, 1)

    def test_crlf_word_file_still_matches(self):
        self.write("notes.md", "Zorblax " + str(1200) + " " + "".join(["sha", "res"]) + "\n")
        self.git("add", "-A")
        self.words("# local only\r\nzorblax\r\n".replace("\r\n", "\n"), crlf=True)
        with open(os.path.join(self.d, ".git", "sensitive-words"), "rb") as fh:
            self.assertIn(b"\r\n", fh.read())
        self.assertEqual(self.guard().returncode, 1)

    def test_blank_and_comment_lines_are_not_entries(self):
        # an empty alternative would match every line with a figure; this one has no word
        self.write("notes.md", "Line 5: revenue grew " + str(12) + "% in the quarter.\n")
        self.git("add", "-A")
        self.words("# local only\n\n   \nzorblax\n\n# another comment\n")
        self.assertEqual(self.guard().returncode, 0)


    # ---- third review M2 (2026-12-07): config that changes what `git diff` prints ----
    def _leak_under(self, *cfg, cwd_sub=None):
        for kv in cfg:
            k, v = kv.split("=", 1)
            self.git("config", k, v)
        self.write("a.md", "x\n" + LEAK + "\n")
        self.git("add", "-A")
        cwd = self.d
        if cwd_sub:
            os.makedirs(os.path.join(self.d, cwd_sub), exist_ok=True)
            cwd = os.path.join(self.d, cwd_sub)
        return subprocess.run([SH, GUARD], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              env=self.env).returncode

    def test_m2_color_ui_always(self):
        self.assertEqual(self._leak_under("color.ui=always"), 1)

    def test_m2_color_diff_always(self):
        self.assertEqual(self._leak_under("color.diff=always"), 1)

    def test_m2_noprefix(self):
        self.assertEqual(self._leak_under("diff.noprefix=true"), 1)

    def test_m2_mnemonic_prefix(self):
        self.assertEqual(self._leak_under("diff.mnemonicPrefix=true"), 1)

    def test_m2_src_dst_prefix(self):
        self.assertEqual(self._leak_under("diff.srcPrefix=@@ ", "diff.dstPrefix=@@ "), 1)

    def test_m2_pager(self):
        self.assertEqual(self._leak_under("core.pager=false", "pager.diff=true"), 1)

    def test_m2_diff_relative_from_a_subdirectory(self):
        self.assertEqual(self._leak_under("diff.relative=true", cwd_sub="sub"), 1)

    def test_m2_renames_off_with_appended_leak(self):
        self.git("config", "diff.renames", "false")
        self._renamed(LEAK + "\n")
        self.assertEqual(self.guard().returncode, 1)

    def test_m2_quotepath_true_non_ascii(self):
        self.git("config", "core.quotePath", "true")
        self.write("café.md", "x\n" + LEAK + "\n")
        self.git("add", "-A")
        self.assertEqual(self.guard().returncode, 1)

    def test_m2_textconv_emptying_driver(self):
        self.write(".gitattributes", "*.md diff=empty\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "attrs")
        self.assertEqual(self._leak_under("diff.empty.textconv=true"), 1)

    # ---- third review M4: word-file shapes that used to disable an entry silently ----
    def _word_leak(self):
        self.write("notes.md", "Zorblax " + str(1200) + " " + "".join(["sha", "res"]) + "\n")
        self.git("add", "-A")

    def test_m4_bom_first_entry_still_matches(self):
        self._word_leak()
        gd = self.git("rev-parse", "--git-common-dir").stdout.strip()
        with open(os.path.join(self.d, gd, "sensitive-words"), "wb") as fh:
            fh.write(b"\xef\xbb\xbfzorblax\n")
        self.assertEqual(self.guard().returncode, 1)

    def test_m4_padded_entry_still_matches(self):
        self._word_leak()
        self.words("   zorblax  \t\n")
        self.assertEqual(self.guard().returncode, 1)

    def test_m4_inline_comment_blocks_and_prints_nothing(self):
        self.write("notes.md", "A public line.\n")
        self.git("add", "-A")
        self.words("zorblax # a made-up firm\n")
        r = self.guard()
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("zorblax", r.stdout + r.stderr)
        self.assertNotIn("made-up", r.stdout + r.stderr)

    def test_m4_empty_matching_entry_blocks(self):
        self.write("notes.md", "A public line.\n")
        self.git("add", "-A")
        self.words("zorblax\nq*\n")
        self.assertEqual(self.guard().returncode, 1)

    def test_m4_indented_comment_is_a_comment(self):
        self._word_leak()
        self.words("   # an indented comment\nzorblax\n")
        self.assertEqual(self.guard().returncode, 1)

    # ---- fourth review D11 / D9 ----
    def test_d11_doubled_bom_first_entry_still_matches(self):
        self._word_leak()
        gd = self.git("rev-parse", "--git-common-dir").stdout.strip()
        with open(os.path.join(self.d, gd, "sensitive-words"), "wb") as fh:
            fh.write(b"\xef\xbb\xbf\xef\xbb\xbfzorblax\n")
        self.assertEqual(self.guard().returncode, 1)

    def test_d9_no_work_tree_fails_closed(self):
        bare = tempfile.mkdtemp(prefix="dp-guard-bare-")
        try:
            subprocess.run([GIT, "init", "-q", "--bare"], cwd=bare, capture_output=True)
            r = subprocess.run([SH, GUARD], cwd=bare, capture_output=True, text=True, encoding="utf-8", env=self.env)
            self.assertEqual(r.returncode, 1, "rev-parse --show-toplevel fails in a bare repo: the guard must stop")
        finally:
            shutil.rmtree(bare, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
