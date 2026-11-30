#!/usr/bin/env python3
"""Tests for scripts/wiki_signals_lens_gap.py.

Every test builds a throwaway wiki in a temp dir, so the real wiki is never
scanned. The first test is the regression that earns this file: the scan once
reported a clean zero because its regex only read block-style
frontmatter while this wiki writes `confidential:` inline. A false zero from
this check is indistinguishable from good news, so both forms are pinned.

Run: python3 -m unittest discover -s scripts/tests -v
"""

import os
import shutil
import sys
import tempfile
import unittest

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import wiki_signals_lens_gap as lg  # noqa: E402


def write(wiki, rel, text):
    path = os.path.join(wiki, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def source(lens_line, targets, extra_section=""):
    """A source page declaring `lens_line`, routing `targets` in # Signals."""
    signals = "\n".join(
        "- **[[%s]]** | a claim worth distilling." % t for t in targets)
    return """---
type: source
tags: [widget]
project: work
%s
---

# Signals

%s

# Unresolved Points

%s
""" % (lens_line, signals, extra_section or "- nothing open.")


def page(lens_line=""):
    return """---
type: concept
tags: [widget]
project: work
%s
---

# Widget

# Evidence
""" % lens_line


class LensGapTest(unittest.TestCase):
    def setUp(self):
        self.wiki = tempfile.mkdtemp()
        # One confidential page per lens, so a gap is always about routing
        # rather than about the lens having nowhere to go.
        write(self.wiki, "confidential/team_changes.md", page("confidential: [personnel]"))
        write(self.wiki, "confidential/deal_terms.md", page("confidential: [legal]"))
        write(self.wiki, "concepts/widget.md", page())

    def tearDown(self):
        shutil.rmtree(self.wiki, ignore_errors=True)

    def test_inline_frontmatter_is_parsed(self):
        # The false-zero regression: inline is the form this wiki actually uses.
        self.assertEqual(lg.lenses("confidential: [personnel, finance]\n"),
                         {"personnel", "finance"})

    def test_block_frontmatter_is_parsed(self):
        self.assertEqual(
            lg.lenses("confidential:\n  - personnel\n  - finance\n"),
            {"personnel", "finance"})

    def test_no_confidential_key_is_no_lenses(self):
        self.assertEqual(lg.lenses("type: source\ntags: [widget]\n"), set())

    def test_empty_inline_list_is_no_lenses(self):
        self.assertEqual(lg.lenses("confidential: []\n"), set())

    def test_routed_lens_is_not_a_gap(self):
        write(self.wiki, "sources/2026-09-15_ok.md",
              source("confidential: [personnel]", ["team_changes", "widget"]))
        declared, gaps = lg.scan(self.wiki)
        self.assertEqual(declared, 1)
        self.assertEqual(gaps, [])

    def test_unrouted_lens_is_a_gap(self):
        write(self.wiki, "sources/2026-09-15_gap.md",
              source("confidential: [personnel]", ["widget"]))
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(len(gaps), 1)
        slug, declared, unrouted, bearing = gaps[0]
        self.assertEqual(slug, "2026-09-15_gap")
        self.assertEqual(declared, ["personnel"])
        self.assertEqual(unrouted, ["personnel"])
        self.assertEqual(bearing, [])

    def test_a_claim_outside_signals_does_not_count_as_routed(self):
        # The founding case: the claim is on the page, in # Unresolved Points,
        # where no distill pass reads it.
        write(self.wiki, "sources/2026-09-15_stranded.md",
              source("confidential: [personnel]", ["widget"],
                     extra_section="- Whether Sam relocates."))
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual([g[0] for g in gaps], ["2026-09-15_stranded"])

    def test_only_the_unrouted_lens_is_reported(self):
        write(self.wiki, "sources/2026-09-15_partial.md",
              source("confidential: [personnel, legal]", ["deal_terms"]))
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(gaps[0][2], ["personnel"])
        self.assertEqual(gaps[0][3], ["deal_terms"])

    def test_a_target_not_declaring_the_lens_does_not_cover_it(self):
        # deal_terms declares legal only, so a personnel claim parked there
        # still reads as a gap. Documented as a false positive, pinned so the
        # behaviour cannot change silently.
        write(self.wiki, "sources/2026-09-15_parked.md",
              source("confidential: [personnel]", ["deal_terms"]))
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(gaps[0][2], ["personnel"])

    def test_sources_declaring_nothing_are_not_counted(self):
        write(self.wiki, "sources/2026-09-15_open.md", source("", ["widget"]))
        declared, gaps = lg.scan(self.wiki)
        self.assertEqual(declared, 0)
        self.assertEqual(gaps, [])

    def test_date_window_bounds_are_inclusive(self):
        for d in ("2026-09-12", "2026-09-13", "2026-11-25", "2026-11-26"):
            write(self.wiki, "sources/%s_gap.md" % d,
                  source("confidential: [personnel]", ["widget"]))
        _declared, gaps = lg.scan(self.wiki, "2026-09-13", "2026-11-25")
        self.assertEqual([g[0] for g in gaps],
                         ["2026-09-13_gap", "2026-11-25_gap"])

    def test_folder_prefixed_signal_target_resolves(self):
        write(self.wiki, "sources/2026-09-15_prefixed.md",
              source("confidential: [personnel]", ["confidential/team_changes"]))
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(gaps, [])

    def test_path_scoped_rule_files_are_not_lens_owners(self):
        write(self.wiki, "confidential/AGENTS.md", page("confidential: [personnel]"))
        write(self.wiki, "sources/2026-09-15_rules.md",
              source("confidential: [personnel]", ["AGENTS"]))
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(gaps[0][2], ["personnel"])

class DetectorCorrectionsTest(unittest.TestCase):
    """The three ways this scan was wrong, each pinned.

    All three were found by reading the pages instead of trusting the scan,
    which had reported a different count for the same wiki each time.
    """

    def setUp(self):
        self.wiki = tempfile.mkdtemp()
        write(self.wiki, "confidential/team_changes.md", page("confidential: [personnel]"))
        write(self.wiki, "concepts/widget.md", page())

    def tearDown(self):
        shutil.rmtree(self.wiki, ignore_errors=True)

    def test_multi_target_bold_span_is_parsed(self):
        # Pages often write `**[[a]], [[b]]**`, one bold span with bare
        # inner links. A bolded-wikilink pattern sees only `a`,
        # so every later target went invisible and the page read as unrouted.
        src = """---
type: source
tags: [widget]
project: work
confidential: [personnel]
---

# Signals

- **[[widget]], [[team_changes]]** | Sam Rivera (01:00-01:30): a people-specific.
"""
        write(self.wiki, "sources/2026-09-15_bold.md", src)
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(gaps, [], "the second target in a shared bold span must count")

    def test_path_prefixed_target_in_a_shared_span_is_parsed(self):
        src = """---
type: source
tags: [widget]
project: work
confidential: [personnel]
---

# Signals

- **[[widget]], [[confidential/team_changes]]** | Sam Rivera (01:00-01:30): a claim.
"""
        write(self.wiki, "sources/2026-09-15_path.md", src)
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(gaps, [])

    def test_a_link_in_the_claim_text_is_not_a_target(self):
        # Targets are everything before the first pipe. Reading the whole line
        # would let a link inside the prose silently satisfy a lens.
        src = """---
type: source
tags: [widget]
project: work
confidential: [personnel]
---

# Signals

- **[[widget]]** | Sam Rivera (01:00-01:30): a claim mentioning [[team_changes]] in passing.
"""
        write(self.wiki, "sources/2026-09-15_prose.md", src)
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual([g[0] for g in gaps], ["2026-09-15_prose"])

    def test_already_distilled_material_is_not_a_gap(self):
        # Many reported gaps had already landed as Evidence. A Signals
        # target is advisory: distill applies Rule 7 per bullet at write time,
        # so it routes a people-specific to a confidential page even when the
        # Signals line points somewhere open. Proposing lines for these would
        # have produced duplicate Evidence.
        write(self.wiki, "confidential/team_changes.md", """---
type: concept
tags: [widget]
project: work
confidential: [personnel]
---

# Team changes

# Evidence
- 2026-09-15 | landed already | #personnel | Source: [[sources/2026-09-15_landed]] (primary)
""")
        src = """---
type: source
tags: [widget]
project: work
confidential: [personnel]
---

# Signals

- **[[widget]]** | Sam Rivera (01:00-01:30): a claim.
"""
        write(self.wiki, "sources/2026-09-15_landed.md", src)
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual(gaps, [], "material already on a lens-bearing page is not stranded")

    def test_unlanded_material_is_still_a_gap(self):
        # The guard on the test above: the cross-check must not swallow
        # everything. Same fixture, no Evidence citing this source.
        src = """---
type: source
tags: [widget]
project: work
confidential: [personnel]
---

# Signals

- **[[widget]]** | Sam Rivera (01:00-01:30): a claim.
"""
        write(self.wiki, "sources/2026-09-15_notlanded.md", src)
        _declared, gaps = lg.scan(self.wiki)
        self.assertEqual([g[0] for g in gaps], ["2026-09-15_notlanded"])


if __name__ == "__main__":
    unittest.main()
