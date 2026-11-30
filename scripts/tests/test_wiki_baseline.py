#!/usr/bin/env python3
"""Tests for scripts/wiki_baseline.py.

The ratchet's correctness rests on one asymmetry: `transcript-truncation` reads
the gitignored `wiki/raw/` mirror, so it reports violations on the owner's machine
and none in CI. If `expected()` got that wrong, the same baseline file would be
wrong in one of the two places, and the previous always-red gate would just be
replaced by an always-red gate somewhere else.

Run: python3 -m unittest discover -s tests -t tests
"""
import os
import shutil
import sys
import tempfile
import unittest

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import wiki_baseline as wb  # noqa: E402


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "baseline.txt")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_pairs_are_parsed(self):
        self.write("concepts/a | word-budget\nentities/b | signals-thin\n")
        self.assertEqual(wb.load(self.path),
                         {("concepts/a", "word-budget"), ("entities/b", "signals-thin")})

    def test_comments_and_blank_lines_are_skipped(self):
        self.write("# a header\n\n# word-budget: 1\nconcepts/a | word-budget\n\n")
        self.assertEqual(wb.load(self.path), {("concepts/a", "word-budget")})

    def test_a_page_containing_a_pipe_still_splits_on_the_last_one(self):
        # rpartition, not split: the rule is the last field.
        self.write("concepts/a | b | word-budget\n")
        self.assertEqual(wb.load(self.path), {("concepts/a | b", "word-budget")})

    def test_a_missing_file_is_an_empty_baseline(self):
        self.assertEqual(wb.load(os.path.join(self.dir, "nope.txt")), set())


class RawAsymmetryTest(unittest.TestCase):
    """The CI-versus-local divergence, pinned per page.

    The first version of this decided from the DIRECTORY and these tests passed
    anyway, because they built a truly empty `raw/transcripts/`. Reality is not
    empty: `.gitkeep` is tracked, so a clean checkout has the directory, and
    `os.scandir` counts dotfiles. A CI simulation in a detached worktree
    reported all truncation pairs as fixed. The fixtures below now model
    what a checkout actually looks like.
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.wiki = os.path.join(self.dir, "wiki")
        os.makedirs(os.path.join(self.wiki, "sources"))
        # A checkout always has the directory, via .gitkeep, and no transcripts.
        self.tdir = os.path.join(self.wiki, "raw", "transcripts")
        os.makedirs(self.tdir)
        open(os.path.join(self.tdir, ".gitkeep"), "w").close()
        with open(os.path.join(self.wiki, "sources", "s.md"), "w", encoding="utf-8") as fh:
            fh.write("---\ntype: source\norigin: raw/transcripts/s.md\n---\n\n# Summary\n")
        self.path = os.path.join(self.dir, "baseline.txt")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("concepts/a | word-budget\n"
                     "sources/s | transcript-truncation\n")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def add_mirror(self):
        with open(os.path.join(self.tdir, "s.md"), "w", encoding="utf-8") as fh:
            fh.write("a transcript")

    def test_a_gitkeep_only_directory_is_not_a_mirror(self):
        # The exact false positive a CI simulation caught.
        self.assertFalse(wb.raw_mirror_present(self.wiki))

    def test_a_missing_mirror_drops_the_raw_dependent_pair(self):
        # This is CI. Keeping the pair would report it as fixed on every run.
        self.assertEqual(wb.expected(self.wiki, self.path),
                         {("concepts/a", "word-budget")})

    def test_a_present_mirror_keeps_the_pair(self):
        self.add_mirror()
        self.assertTrue(wb.raw_mirror_present(self.wiki))
        self.assertEqual(wb.expected(self.wiki, self.path),
                         {("concepts/a", "word-budget"),
                          ("sources/s", "transcript-truncation")})

    def test_a_partial_mirror_is_decided_per_page(self):
        # The reason this is per page and not per directory: one source's
        # transcript can be on disk while another's is not.
        self.add_mirror()
        with open(os.path.join(self.wiki, "sources", "t.md"), "w", encoding="utf-8") as fh:
            fh.write("---\ntype: source\norigin: raw/transcripts/t.md\n---\n")
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write("sources/t | transcript-truncation\n")
        self.assertEqual(wb.expected(self.wiki, self.path),
                         {("concepts/a", "word-budget"),
                          ("sources/s", "transcript-truncation")})

    def test_a_non_raw_rule_is_never_dropped(self):
        # signals-thin reads the page's own caveat text and DOES fire in CI.
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("sources/s | signals-thin\n")
        self.assertEqual(wb.expected(self.wiki, self.path),
                         {("sources/s", "signals-thin")})

    def test_only_transcript_truncation_is_raw_dependent(self):
        self.assertEqual(wb.RAW_DEPENDENT, frozenset({"transcript-truncation"}))


class WriteRefusalTest(unittest.TestCase):
    """--write without the raw mirror is silent corruption, so it must refuse.

    Regenerating in a bare checkout drops all `transcript-truncation` pairs
    AND still reports a clean baseline on that machine. The hole only appears as
    new violations for whoever next runs it where the mirror exists. One flag,
    no error, wrong file.
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.wiki = os.path.join(self.dir, "wiki")
        os.makedirs(os.path.join(self.wiki, "metadata"))
        self.tdir = os.path.join(self.wiki, "raw", "transcripts")
        os.makedirs(self.tdir)
        open(os.path.join(self.tdir, ".gitkeep"), "w").close()
        self.path = os.path.join(self.dir, "baseline.txt")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("sources/s | transcript-truncation\n")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_write_refuses_without_a_raw_mirror(self):
        with self.assertRaises(SystemExit) as cm:
            wb.write(self.wiki, self.path)
        self.assertIn("refusing to regenerate", str(cm.exception))

    def test_the_refusal_leaves_the_file_untouched(self):
        before = open(self.path, encoding="utf-8").read()
        with self.assertRaises(SystemExit):
            wb.write(self.wiki, self.path)
        self.assertEqual(open(self.path, encoding="utf-8").read(), before)

    def test_force_is_required_to_get_past_it(self):
        # --force still fails here, but on the missing tag registry rather than
        # the mirror guard: it got past the refusal, which is what is pinned.
        with self.assertRaises(SystemExit) as cm:
            wb.write(self.wiki, self.path, force=True)
        self.assertNotIn("refusing to regenerate", str(cm.exception))


class OriginMirrorTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.wiki = os.path.join(self.dir, "wiki")
        os.makedirs(os.path.join(self.wiki, "sources"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def src(self, name, body):
        with open(os.path.join(self.wiki, "sources", name + ".md"), "w",
                  encoding="utf-8") as fh:
            fh.write(body)

    def test_a_wiki_prefixed_origin_resolves(self):
        self.src("a", "---\ntype: source\norigin: wiki/raw/transcripts/a.md\n---\n")
        self.assertEqual(wb.origin_mirror(self.wiki, "sources/a"),
                         os.path.join(self.wiki, "raw/transcripts/a.md"))

    def test_a_bare_origin_resolves(self):
        self.src("a", "---\ntype: source\norigin: raw/transcripts/a.md\n---\n")
        self.assertEqual(wb.origin_mirror(self.wiki, "sources/a"),
                         os.path.join(self.wiki, "raw/transcripts/a.md"))

    def test_no_origin_key_is_none(self):
        self.src("a", "---\ntype: source\n---\n")
        self.assertIsNone(wb.origin_mirror(self.wiki, "sources/a"))

    def test_an_empty_origin_is_none(self):
        self.src("a", "---\ntype: source\norigin:\n---\n")
        self.assertIsNone(wb.origin_mirror(self.wiki, "sources/a"))

    def test_a_missing_page_is_none(self):
        self.assertIsNone(wb.origin_mirror(self.wiki, "sources/nope"))

    def test_an_origin_line_in_the_body_is_not_frontmatter(self):
        # Parsing stops at the closing `---`, so prose cannot fake an origin.
        self.src("a", "---\ntype: source\n---\n\norigin: raw/transcripts/fake.md\n")
        self.assertIsNone(wb.origin_mirror(self.wiki, "sources/a"))


if __name__ == "__main__":
    unittest.main()
