#!/usr/bin/env python3
"""Tests for scripts/wiki_check.py.

Every test builds a throwaway wiki in a temp dir and runs the checker against
it, so the real wiki is never scanned. The conforming set asserts a clean pass;
each failure case triggers exactly one named rule.

Run: python3 -m unittest discover -s scripts/tests -v
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import wiki_baseline as wb  # noqa: E402
import wiki_check as wc  # noqa: E402

TAG_REGISTRY = """# Tag Registry

| Slug | Aliases | Description |
|------|---------|-------------|
| ci_pipeline | | continuous-integration tooling |
| partner | | Partnerships |
"""

# --- conforming pages --------------------------------------------------------

GOOD_SOURCE = """---
type: source
tags: [ci_pipeline]
project: work
created: 2026-08-17
via: fireflies
retrieval: full
distilled:
origin: raw/transcripts/2026-08-17_demo.md
---

# Summary
A short factual digest of the meeting.

# Signals
- **[[entities/acme]]** | acme shipped the integration | #ci_pipeline

# Distilled
(No durable updates.)
"""

GOOD_ENTITY = """---
type: entity
subtype: org
tags: [ci_pipeline]
project: work
created: 2026-08-01
updated: 2026-08-10
confidential:
---

# Current truth (last updated: 2026-08-10)
Acme is a partner. See [[concepts/partnership]].

# Evidence
- 2026-08-01 | acme signed | #ci_pipeline | Source: [[sources/2026-08-17_demo]] (primary)
"""

GOOD_CONCEPT = """---
type: concept
tags: [ci_pipeline]
project: work
created: 2026-08-01
updated: 2026-08-10
confidential:
---

# Current truth (last updated: 2026-08-10)
Partnerships are agreements. See [[entities/acme]].

# Evidence
- 2026-08-02 | partnerships matter | #ci_pipeline | Source: [[sources/2026-08-17_demo]] (primary)
"""

GOOD_CONFIDENTIAL = """---
type: entity
subtype: org
tags: [ci_pipeline]
project: work
created: 2026-08-01
updated: 2026-08-10
confidential: [finance]
---

# Current truth (last updated: 2026-08-10)
Deal context. See [[entities/acme]].

# Evidence
- 2026-08-03 | deal noted | #ci_pipeline | Source: [[sources/2026-08-17_demo]] (primary)
"""

GOOD_ARCHIVE = """---
type: archive
tags: [ci_pipeline]
---

Rotated evidence from [[entities/acme]].

# Evidence
- 2026-07-01 | an older folded claim | #ci_pipeline | Source: [[sources/2026-08-17_demo]] (primary)
"""


# Registers every living page the failure cases write, not just the ones
# build_conforming creates. Each of those cases isolates ONE rule via
# assert_only_rule, so an unregistered fixture page would add a second.
GOOD_INDEX = """# Wiki Index

## Entities

- [[acme]] | a company | work
- [[big]] | fixture page | work
- [[broken]] | fixture page | work
- [[ghost]] | fixture page | work
- [[leaked]] | fixture page | work
- [[ooo]] | fixture page | work
- [[unsourced]] | fixture page | work
- [[widget_factory]] | fixture page | work

## Concepts

- [[partnership]] | partnering | work

## Confidential

- [[deal]] | a deal | work
- [[open]] | fixture page | work
"""


def build_conforming(wiki):
    for d in ("sources", "entities", "concepts", "synthesis", "confidential",
              "archive", "metadata", "raw/transcripts", "raw/documents"):
        os.makedirs(os.path.join(wiki, d), exist_ok=True)
    write(wiki, "registry/tags.md", TAG_REGISTRY)
    write(wiki, "sources/2026-08-17_demo.md", GOOD_SOURCE)
    write(wiki, "entities/acme.md", GOOD_ENTITY)
    write(wiki, "concepts/partnership.md", GOOD_CONCEPT)
    write(wiki, "confidential/deal.md", GOOD_CONFIDENTIAL)
    write(wiki, "archive/concepts/old_partnership.md", GOOD_ARCHIVE)
    write(wiki, "registry/pages_index.md", GOOD_INDEX)


def write(wiki, rel, text):
    full = os.path.join(wiki, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(text)
    return full


def rules_for(violations, page):
    return {v.rule for v in violations if v.page == page}


class WikiCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.wiki = os.path.join(self.tmp, "wiki")
        build_conforming(self.wiki)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_checker(self):
        violations, _checked, found = wc.run(self.wiki)
        self.assertTrue(found, "tag registry should be found")
        return violations

    def assert_only_rule(self, page, rule):
        """The named page is the ONLY page that trips, and it trips exactly `rule`.

        This encodes the acceptance criterion's "one named failure per rule":
        the crafted fixture isolates a single rule, so an accidental second
        violation (on this page or any other) fails the test.
        """
        violations = self.run_checker()
        self.assertEqual({v.page for v in violations}, {page},
                         "only %s should trip, got %s"
                         % (page, sorted({v.page for v in violations})))
        self.assertEqual(rules_for(violations, page), {rule},
                         "expected only %s on %s, got %s"
                         % (rule, page, sorted(rules_for(violations, page))))


class TestConforming(WikiCheckTest):
    def test_clean_set_has_no_violations(self):
        violations = self.run_checker()
        self.assertEqual(violations, [], "conforming wiki should be clean")

    def test_main_exits_zero_and_prints_summary(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = wc.main([self.wiki])
        self.assertEqual(code, 0)
        self.assertIn("0 violation(s)", buf.getvalue())

    def test_json_output_shape(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            wc.main([self.wiki, "--json"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["violations"], [])


class TestFailures(WikiCheckTest):
    def test_project_personal_is_accepted(self):
        # Schema: vocabulary is work | personal | health | life.
        write(self.wiki, "sources/2026-08-18_pp.md",
              GOOD_SOURCE.replace("project: work", "project: personal"))
        self.assertEqual(self.run_checker(), [])

    def test_project_personal_projects_is_rejected(self):
        write(self.wiki, "sources/2026-08-18_pp.md",
              GOOD_SOURCE.replace("project: work", "project: personal_projects"))
        self.assert_only_rule("sources/2026-08-18_pp", "frontmatter")

    def test_frontmatter_bad_enum(self):
        write(self.wiki, "sources/2026-08-18_bad.md",
              GOOD_SOURCE.replace("via: fireflies", "via: nope"))
        self.assert_only_rule("sources/2026-08-18_bad", "frontmatter")

    def test_tag_unregistered(self):
        write(self.wiki, "entities/ghost.md",
              GOOD_ENTITY.replace("tags: [ci_pipeline]", "tags: [ghosttag]"))
        self.assert_only_rule("entities/ghost", "tag-unregistered")

    def test_required_sections_missing_distilled(self):
        no_distilled = GOOD_SOURCE.split("# Distilled")[0]
        write(self.wiki, "sources/2026-08-19_nodist.md", no_distilled)
        self.assert_only_rule("sources/2026-08-19_nodist", "required-sections")

    def test_evidence_append_only_out_of_order(self):
        out_of_order = GOOD_ENTITY.replace(
            "- 2026-08-01 | acme signed | #ci_pipeline | Source: "
            "[[sources/2026-08-17_demo]] (primary)",
            "- 2026-08-05 | later | #ci_pipeline | Source: [[sources/2026-08-17_demo]] (primary)\n"
            "- 2026-08-01 | earlier | #ci_pipeline | Source: [[sources/2026-08-17_demo]] (primary)")
        write(self.wiki, "entities/ooo.md", out_of_order)
        self.assert_only_rule("entities/ooo", "evidence-append-only")

    def test_sourced_claim_missing_wikilink(self):
        unsourced = GOOD_ENTITY.replace(
            "Source: [[sources/2026-08-17_demo]] (primary)",
            "Source: a meeting (primary)")
        write(self.wiki, "entities/unsourced.md", unsourced)
        self.assert_only_rule("entities/unsourced", "sourced-claim")

    def test_link_resolve_broken_link(self):
        broken = GOOD_ENTITY.replace("[[concepts/partnership]]", "[[no_such_page]]")
        write(self.wiki, "entities/broken.md", broken)
        self.assert_only_rule("entities/broken", "link-resolve")

    def test_retrieval_declared_missing(self):
        no_retrieval = GOOD_SOURCE.replace("retrieval: full\n", "")
        write(self.wiki, "sources/2026-08-20_noretr.md", no_retrieval)
        self.assert_only_rule("sources/2026-08-20_noretr", "retrieval-declared")

    def test_evidence_synthesis_split(self):
        leaked = GOOD_ENTITY.replace(
            "Acme is a partner. See [[concepts/partnership]].",
            "Acme is a partner. See [[concepts/partnership]].\n"
            "- 2026-08-01 | leaked evidence | #ci_pipeline | Source: "
            "[[sources/2026-08-17_demo]] (primary)")
        write(self.wiki, "entities/leaked.md", leaked)
        self.assert_only_rule("entities/leaked", "evidence-synthesis-split")

    def test_confidential_routing_no_lens(self):
        write(self.wiki, "confidential/open.md",
              GOOD_CONFIDENTIAL.replace("confidential: [finance]", "confidential:"))
        self.assert_only_rule("confidential/open", "confidential-routing")

    def test_signals_thin_no_bullets(self):
        thin = GOOD_SOURCE.replace(
            "- **[[entities/acme]]** | acme shipped the integration | #ci_pipeline\n", "")
        write(self.wiki, "sources/2026-08-21_thin.md", thin)
        self.assert_only_rule("sources/2026-08-21_thin", "signals-thin")

    def test_distilled_marker_missing(self):
        no_marker = GOOD_SOURCE.replace("distilled:\n", "")
        write(self.wiki, "sources/2026-08-22_nomarker.md", no_marker)
        self.assert_only_rule("sources/2026-08-22_nomarker", "distilled-marker")

    def test_unresolved_target_wrong_slug(self):
        write(self.wiki, "entities/widget_factory.md",
              GOOD_ENTITY.replace("[[concepts/partnership]]", "[[entities/acme]]"))
        wrong = GOOD_SOURCE.replace("[[entities/acme]]", "[[widget]]")
        write(self.wiki, "sources/2026-08-23_wrong.md", wrong)
        self.assert_only_rule("sources/2026-08-23_wrong", "unresolved-target")

    def test_word_budget_over_living_cap(self):
        big = GOOD_ENTITY + "\n" + ("word " * 2100)
        write(self.wiki, "entities/big.md", big)
        self.assert_only_rule("entities/big", "word-budget")

    def test_archive_folder_is_walked(self):
        # An archive page with a bad enum must be caught, proving archive/ is
        # walked as a content folder (annex was renamed to archive).
        write(self.wiki, "archive/entities/bad.md",
              GOOD_ARCHIVE.replace("type: archive", "type: nonsense"))
        self.assert_only_rule("archive/entities/bad", "frontmatter")

    def test_annex_type_retired(self):
        # `type: annex` is no longer a known page type; only `archive` is.
        write(self.wiki, "archive/entities/legacy.md",
              GOOD_ARCHIVE.replace("type: archive", "type: annex"))
        self.assert_only_rule("archive/entities/legacy", "frontmatter")

    def test_truncation_skips_non_meeting_source(self):
        # A document-origin source whose mirror exists but has no turns must
        # NOT trip transcript-truncation; those tripwires are for meeting
        # transcripts (raw/transcripts/) only.
        write(self.wiki, "raw/documents/deck.md",
              "# A deck\nSlide one.\nSlide two.\n")
        src = GOOD_SOURCE.replace(
            "origin: raw/transcripts/2026-08-17_demo.md",
            "origin: raw/documents/deck.md")
        write(self.wiki, "sources/2026-08-25_deck.md", src)
        violations = self.run_checker()
        self.assertNotIn("transcript-truncation",
                         rules_for(violations, "sources/2026-08-25_deck"))

    def test_transcript_truncation_backward_jump(self):
        mirror = (
            "# raw mirror\n"
            "Duration: 60 min\n"
            "\n---\n"
            "**Ada Lovelace** [0:00]: hello everyone\n"
            "**Bo Chen** [5:00]: hi there\n"
            "**Ada Lovelace** [2:00]: back in time\n"
        )
        write(self.wiki, "raw/transcripts/2026-08-24_trunc.md", mirror)
        src = GOOD_SOURCE.replace(
            "origin: raw/transcripts/2026-08-17_demo.md",
            "origin: raw/transcripts/2026-08-24_trunc.md")
        write(self.wiki, "sources/2026-08-24_trunc.md", src)
        self.assert_only_rule("sources/2026-08-24_trunc", "transcript-truncation")

    def test_exit_nonzero_on_violation(self):
        write(self.wiki, "entities/broken.md",
              GOOD_ENTITY.replace("[[concepts/partnership]]", "[[no_such_page]]"))
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = wc.main([self.wiki])
        self.assertEqual(code, 1)


class TestInlineComments(unittest.TestCase):
    """Frontmatter scalars drop a trailing YAML comment, like real YAML."""

    def test_hint_after_a_value_is_not_part_of_the_value(self):
        self.assertEqual(wc.parse_scalar("work    # work | personal"), "work")

    def test_hint_after_an_inline_list_is_dropped(self):
        self.assertEqual(wc.parse_scalar("[ci_pipeline] # 3-5 slugs"),
                         ["ci_pipeline"])

    def test_a_hint_only_value_reads_as_empty(self):
        self.assertEqual(wc.parse_scalar("   # work | personal"), "")

    def test_a_url_fragment_survives(self):
        # `origin:` is often a URL; its #fragment has no preceding space and
        # is part of the value, not a comment.
        self.assertEqual(wc.parse_scalar("https://example.com/a#frag"),
                         "https://example.com/a#frag")

    def test_a_hash_inside_quotes_survives(self):
        self.assertEqual(wc.parse_scalar('"a # b"'), "a # b")


class TestTagNamedLinksNoLongerExempt(WikiCheckTest):
    """`[[x]]` must resolve even when `x` is a registered tag.

    The old `bare in known_tags` skip made a live link and a dead one
    indistinguishable whenever the name was also a tag, which hides orphan
    classes: links left pointing at a page triage merged away, or at a
    folder path a page has moved out of. A topic with no page is written
    `#topic` in a Signals target slot, so link syntax always means a link.
    """

    def test_a_tag_named_link_with_no_page_trips(self):
        # Known-to-trip: `ci_pipeline` is in TAG_REGISTRY, and there is no
        # `ci_pipeline.md` page in the conforming fixture.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.", "Acme is a partner. See [[ci_pipeline]]."))
        self.assert_only_rule("entities/acme", "link-resolve")

    def test_a_hash_topic_hint_does_not_trip(self):
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.", "Acme is a partner. See `#ci_pipeline`."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-resolve"], [])

    def test_a_stale_folder_path_to_a_moved_page_trips(self):
        # The moved-page class: the page exists, the path does not.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. See [[confidential/partnership]]."))
        # `confidential-path-link` fires alongside it now, by design.
        self.assertIn("link-resolve", rules_for(self.run_checker(), "entities/acme"))

    def test_a_schema_placeholder_is_still_exempt(self):
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.", "Acme is a partner. Format: [[page]]."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-resolve"], [])

class TestMergedHeadingAndPathLinks(WikiCheckTest):
    """Guards for defects agents produce when rebuilding sections.

    `merged-heading` took five patterns to get right, so the false-positive
    cases are pinned as hard as the trip cases. Each loose version failed in a
    different direction and each looked fine until it ran on a real wiki.
    """

    def test_a_swallowed_heading_trips(self):
        # Known-to-trip. The real instance: rebuilding a section with
        # "\n".join(splitlines()) ate the newline before `# Transcript Link`.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("# Evidence", "a claim.# Evidence"))
        # Not assert_only_rule: swallowing the heading also destroys the
        # `# Evidence` section, so a structural rule fires too. That is the
        # point of the check, so asserting presence is the honest assertion.
        self.assertIn("merged-heading", rules_for(self.run_checker(), "entities/acme"))

    def test_a_backticked_mention_does_not_trip(self):
        # A pattern on section names alone matches these.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. The `# Signals` section was thin."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "merged-heading"], [])

    def test_a_double_quoted_mention_does_not_trip(self):
        # Backtick guards alone still let these through.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  'Acme is a partner. It has no "# Evidence" section '
                                  'to append to.'))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "merged-heading"], [])

    def test_real_headings_at_line_start_do_not_trip(self):
        # A negative lookbehind succeeds at line start, which matches every
        # real heading in a wiki. The conforming fixture is the guard.
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "merged-heading"], [])

    def test_a_merged_bullet_trips(self):
        # Known-to-trip. The usual cause is inserting into a section whose body
        # ends in newlines, computed one position off.
        bullet = ("- 2026-08-01 | acme signed | #ci_pipeline | "
                  "Source: [[sources/2026-08-17_demo]] (primary)")
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace(bullet,
                                  bullet + "- **[[partnership]]** | a second claim glued on"))
        self.assertIn("merged-bullet", rules_for(self.run_checker(), "entities/acme"))

    def test_a_double_dash_before_a_link_does_not_trip(self):
        # The false positive the first pattern produced: prose writes
        # `-- [[page]]`, and a bare \S guard read the first hyphen as the end
        # of a claim.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner, landed correctly -- "
                                  "[[concepts/partnership]] covers it."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "merged-bullet"], [])

    def test_an_inline_dash_list_does_not_trip(self):
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. See also - [[concepts/partnership]] inline."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "merged-bullet"], [])

    def test_a_stale_zero_yield_line_trips(self):
        # Known-to-trip: a page that says `(No durable updates.)` and then
        # lists updates. wiki-triage reads this section to judge distill yield,
        # so the stale line tells it nothing landed when plenty did.
        write(self.wiki, "sources/2026-08-17_demo.md",
              GOOD_SOURCE.replace("(No durable updates.)",
                                  "- (No durable updates.)\n"
                                  "- [[entities/acme]] | Evidence +1 | the integration shipped"))
        self.assertIn("stale-zero-yield",
                      rules_for(self.run_checker(), "sources/2026-08-17_demo"))

    def test_the_zero_yield_line_alone_does_not_trip(self):
        # The honest zero, and the whole point of keeping the line. Over-firing
        # here would push distill to pad rather than report an empty yield.
        write(self.wiki, "sources/2026-08-17_demo.md",
              GOOD_SOURCE.replace("(No durable updates.)", "- (No durable updates.)"))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "stale-zero-yield"], [])

    def test_entries_without_the_zero_yield_line_do_not_trip(self):
        # The intended end state.
        write(self.wiki, "sources/2026-08-17_demo.md",
              GOOD_SOURCE.replace("(No durable updates.)",
                                  "- [[entities/acme]] | Evidence +1 | the integration shipped"))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "stale-zero-yield"], [])

    def test_the_zero_yield_line_outside_distilled_does_not_trip(self):
        # Section scoping is the check, not a page-wide search. The placeholder
        # has to stand ALONE on its line here: a first version buried it in
        # prose, where `l.strip()` never matched it, and an unscoped mutant of
        # the guard passed the test anyway.
        write(self.wiki, "sources/2026-08-17_demo.md",
              GOOD_SOURCE
              .replace("A short factual digest of the meeting.",
                       "A short factual digest of the meeting.\n- (No durable updates.)")
              .replace("# Distilled\n(No durable updates.)",
                       "# Distilled\n- [[entities/acme]] | Evidence +1 | the integration shipped"))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "stale-zero-yield"], [])

    def test_a_doubled_zero_yield_line_trips(self):
        # An earlier repair pass duplicated the placeholder on a few pages, so
        # the sweep had to remove every occurrence in the section, not the first.
        write(self.wiki, "sources/2026-08-17_demo.md",
              GOOD_SOURCE.replace("(No durable updates.)",
                                  "- (No durable updates.)\n- (No durable updates.)\n"
                                  "- [[entities/acme]] | Evidence +1 | the integration shipped"))
        self.assertIn("stale-zero-yield",
                      rules_for(self.run_checker(), "sources/2026-08-17_demo"))

    def test_a_confidential_path_link_trips(self):
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. Terms on [[confidential/deal]]."))
        rules = rules_for(self.run_checker(), "entities/acme")
        self.assertIn("confidential-path-link", rules)

    def test_a_bare_slug_to_a_confidential_page_does_not_trip_this_rule(self):
        # Bare is the fix: it resolves in any folder, so it survives the page
        # moving out of confidential/. Rule 7's inbound ban is a separate rule
        # and still fires here, which is why this does not use assert_only_rule.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.", "Acme is a partner. Terms on [[deal]]."))
        rules = rules_for(self.run_checker(), "entities/acme")
        self.assertNotIn("confidential-path-link", rules)

    def test_a_sources_path_link_does_not_trip(self):
        # `sources/` keeps its prefix: those pages never move, and their links
        # sit inside append-only Evidence citations.
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "confidential-path-link"], [])


class TestConfidentialInboundLinks(WikiCheckTest):
    """Rule 7: "nothing links in with content" into `confidential/`.

    The usual offender is a scope note pointing a reader at where the
    sensitive detail went.

    The first test here is a fixture KNOWN TO TRIP, not
    only a conforming one that passes. A link check that silently matches
    nothing returns the same clean zero as a wiki with no violations, so a
    green run on conforming input proves nothing on its own.
    """

    def test_open_page_linking_into_confidential_trips(self):
        # Known-to-trip fixture. If this ever passes, the check is broken.
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. Terms live on [[deal]]."))
        self.assert_only_rule("entities/acme", "link-into-confidential")

    def test_folder_prefixed_link_also_trips(self):
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. See [[confidential/deal]]."))
        # Also trips `confidential-path-link` since 2026-11-28, by design: the
        # path form is banned whether or not the target is confidential.
        self.assertIn("link-into-confidential", rules_for(self.run_checker(), "entities/acme"))

    def test_piped_link_also_trips(self):
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. See [[deal|the deal page]]."))
        self.assert_only_rule("entities/acme", "link-into-confidential")

    def test_backticked_pointer_is_the_fix_and_does_not_trip(self):
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("Acme is a partner.",
                                  "Acme is a partner. Terms live on `confidential/deal`."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-into-confidential"], [])

    def test_conforming_wiki_does_not_trip(self):
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-into-confidential"], [])

    def test_a_source_page_may_link_in(self):
        # Rule 7 keeps a marked source in `sources/`, and its `# Distilled`
        # yield lines name every page the pass wrote. Scoping this check to
        # sources would report the design as a defect.
        write(self.wiki, "sources/2026-08-17_demo.md",
              GOOD_SOURCE.replace("# Distilled", "# Distilled\n\n- [[deal]] | 1 bullet"))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-into-confidential"], [])

    def test_a_confidential_page_may_link_out(self):
        write(self.wiki, "confidential/deal.md",
              GOOD_CONFIDENTIAL.replace("Deal context.", "Deal context. More at [[acme]]."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-into-confidential"], [])

    def test_a_confidential_page_may_link_another_confidential_page(self):
        write(self.wiki, "confidential/deal.md",
              GOOD_CONFIDENTIAL.replace("Deal context.", "Deal context. Also [[open]]."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-into-confidential"], [])

    def test_an_archive_page_is_not_scoped(self):
        write(self.wiki, "archive/concepts/old_partnership.md",
              GOOD_ARCHIVE.replace("Rotated evidence", "See [[deal]]. Rotated evidence"))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-into-confidential"], [])

    def test_rule_files_are_not_link_targets(self):
        # `confidential/AGENTS.md` is a path-scoped rule file, not a page, so a
        # link naming it is not an inbound link into the knowledge tree.
        write(self.wiki, "confidential/AGENTS.md", "# Rules\n")
        write(self.wiki, "entities/acme.md",
              GOOD_ENTITY.replace("# Acme", "# Acme\n\nSee [[AGENTS]]."))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "link-into-confidential"], [])


class TestIndexRegistration(WikiCheckTest):
    """Schema: "Creating a page also registers it in `registry/pages_index.md`".

    Without a check the catalog drifts silently, one distill pass at a time.
    """

    def test_conforming_wiki_is_registered(self):
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "index-registered"], [])

    def test_unregistered_living_page_trips(self):
        write(self.wiki, "entities/phantom.md", GOOD_ENTITY)
        self.assert_only_rule("entities/phantom", "index-registered")

    def test_a_source_page_is_not_catalogued(self):
        """Meeting sources live in sources.jsonl by design, not the index."""
        write(self.wiki, "sources/2026-08-18_other.md", GOOD_SOURCE)
        self.assertEqual(
            [v.page for v in self.run_checker() if v.rule == "index-registered"], [])

    def test_archive_page_is_not_catalogued(self):
        write(self.wiki, "archive/concepts/older.md", GOOD_ARCHIVE)
        self.assertEqual(
            [v.page for v in self.run_checker() if v.rule == "index-registered"], [])

    def test_path_scoped_rule_files_are_not_catalogued(self):
        """confidential/AGENTS.md is a rules file, not a knowledge page."""
        write(self.wiki, "confidential/AGENTS.md", "# Rules\n\nScoped rules.\n")
        self.assertEqual(
            [v.page for v in self.run_checker() if v.rule == "index-registered"], [])

    def test_missing_index_reports_once_not_per_page(self):
        os.remove(os.path.join(self.wiki, "registry/pages_index.md"))
        found = [v for v in self.run_checker() if v.rule == "index-registered"]
        self.assertEqual([v.page for v in found], ["registry/pages_index.md"])

    def test_full_path_row_also_counts(self):
        """A row written as [[entities/acme]] registers the page too."""
        write(self.wiki, "registry/pages_index.md",
              GOOD_INDEX.replace("[[acme]]", "[[entities/acme]]"))
        self.assertEqual(
            [v for v in self.run_checker() if v.rule == "index-registered"], [])


class TestRealWiki(unittest.TestCase):
    """Run the checker over this repo's live wiki and ratchet the known set.

    A zero-violation assertion goes red the first time a real corpus outgrows
    a rule, and a gate that is always red is not a gate. So it is a ratchet.
    `scripts/tests/wiki_baseline.txt` lists the accepted
    (page, rule) pairs. Anything outside it fails, and anything in it that stops
    violating also fails, so the file can only shrink. Rationale and the
    raw-mirror asymmetry live in `scripts/wiki_baseline.py`.
    """

    def setUp(self):
        self.wiki = wc.DEFAULT_WIKI
        if not os.path.isdir(self.wiki):
            self.skipTest("no live wiki root at %s" % self.wiki)

    def test_the_wiki_is_readable_and_registered(self):
        violations, checked, found = wc.run(self.wiki)
        self.assertTrue(found, "live wiki tag registry should be found")
        self.assertGreater(checked, 0, "live wiki should have pages to check")
        self.assertIsNotNone(violations)

    def test_no_violation_outside_the_accepted_baseline(self):
        act = wb.actual(self.wiki)
        exp = wb.expected(self.wiki)
        new = sorted(act - exp)
        self.assertEqual(
            new, [],
            "%d violation(s) not in scripts/tests/wiki_baseline.txt:\n%s\n\n"
            "Fix them, or if they are genuinely accepted run\n"
            "    python3 scripts/wiki_baseline.py --write"
            % (len(new), "\n".join("%s | %s" % pr for pr in new)))

    def test_the_baseline_has_no_entries_that_already_pass(self):
        # The ratchet. Without this the file would accumulate forever and keep
        # accepting violations nobody has had in months.
        act = wb.actual(self.wiki)
        exp = wb.expected(self.wiki)
        fixed = sorted(exp - act)
        self.assertEqual(
            fixed, [],
            "%d baseline entr(ies) no longer violate, so delete them from\n"
            "scripts/tests/wiki_baseline.txt (or run\n"
            "    python3 scripts/wiki_baseline.py --write\n"
            "):\n%s" % (len(fixed), "\n".join("%s | %s" % pr for pr in fixed)))

    def test_the_baseline_is_not_a_blanket_rule_waiver(self):
        # A rule may be waived per page, never wholesale: if every page firing a
        # rule is accepted AND the rule has no clean pages, the rule has stopped
        # meaning anything. Word budget is deliberately allowed to be broad.
        #
        # `never-promoted` entered the baseline wholesale on 2026-11-30 with 99
        # pages, and that is deliberate. The judgment: every one of the 99 is a
        # true finding (a page either carries `# Current truth` or it does not,
        # so there are no false positives to bury a real one among), each has
        # exactly one action attached (triage the page), and the backlog is
        # drained a page at a time over months rather than in one pass. Under a
        # shrink-only ratchet that makes it a burn-down list: every promotion is
        # permanent progress and no new unpromoted page can appear unnoticed.
        # The opposite case, a noisy rule, must NOT be baselined: a scan whose
        # findings are mostly false would hide its real ones here forever.
        base = wb.load()
        by_rule = {}
        for page, rule in base:
            by_rule.setdefault(rule, set()).add(page)
        self.assertLessEqual(
            set(by_rule) - {"word-budget", "transcript-truncation", "signals-thin",
                            "never-promoted"}, set(),
            "a new rule has entered the baseline wholesale: %s. Accepting a rule's "
            "first violations is a judgment call, so make it explicitly here."
            % sorted(set(by_rule) - {"word-budget", "transcript-truncation",
                                    "signals-thin", "never-promoted"}))


if __name__ == "__main__":
    unittest.main()
