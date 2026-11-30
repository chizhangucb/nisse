#!/usr/bin/env python3
"""Tests for the mechanical ingest half. Fixtures and tmp dirs only, zero network.

Every Fireflies call goes through an injected fetcher that reads a canned
GraphQL payload, so no test can reach the live API.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.dirname(HERE))

import wiki_check as tt  # noqa: E402
import wiki_ingest as wi  # noqa: E402
import wiki_ledger as al  # noqa: E402

CANNED = json.load(open(os.path.join(FIXTURES, "ingest_fireflies_response.json")))


def make_fetcher(list_ids=("FF1", "FF2")):
    """Injected stand-in for the GraphQL client. Never touches the network."""
    def fetcher(query, variables=None):
        if "transcripts(" in query:
            rows = [r for r in CANNED["listing"]["transcripts"] if r["id"] in list_ids]
            for extra in list_ids:
                if extra not in [r["id"] for r in rows]:
                    row = dict(CANNED["transcripts"][extra])
                    row.pop("sentences", None)
                    rows.append(row)
            return {"transcripts": rows}
        return {"transcript": CANNED["transcripts"][variables["id"]]}
    return fetcher


class AdapterTests(unittest.TestCase):
    def test_fireflies_normalization(self):
        result = wi.fetch_fireflies("2026-07-30", "2026-07-30", fetcher=make_fetcher(("FF1",)))
        self.assertEqual(len(result.meetings), 1)
        m = result.meetings[0]
        self.assertEqual(m.source, "fireflies")
        self.assertEqual(m.date, "2026-07-30")
        self.assertEqual(m.duration_min, 31)
        self.assertEqual(m.speakers, ["Ada Lovelace", "Bo Chen"])
        self.assertEqual(m.attendees, ["Ada Lovelace", "Bo Chen"])
        self.assertEqual(m.sentence_count, 7)
        self.assertEqual(len(wi.merge_turns(m.sentences)), 6)
        self.assertTrue(m.extra_metadata["fred_joined"])

    def test_fireflies_date_range_excludes_outside_meetings(self):
        result = wi.fetch_fireflies("2026-07-01", "2026-07-02", fetcher=make_fetcher(("FF1",)))
        self.assertEqual(result.meetings, [])

    def test_unknown_source_is_rejected_by_the_adapter_seam(self):
        # The seam is a closed choice list: a source with no mechanical adapter
        # is landed by the skill via the scaffold path, never invented here.
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            wi.main(["--since", "2026-07-24", "--until", "2026-07-31",
                     "--source", "nonesuch"])
        self.assertIn("invalid choice", err.getvalue())


def make_paged_fetcher(total, calls=None):
    """List fetcher that honors `skip`/`limit`, so pagination can be exercised.

    Returns `total` synthetic in-window rows across as many pages as it takes.
    Never returns sentences; use with_sentences=False.
    """
    def fetcher(query, variables=None):
        if "transcripts(" in query:
            if calls is not None:
                calls.append(variables.get("skip", 0))
            skip = variables.get("skip", 0)
            limit = variables["limit"]
            rows = [{"id": f"P{i}", "title": "Paged Meeting",
                     "dateString": "2026-05-10T12:00:00.000Z", "duration": 30,
                     "speakers": [{"name": "X"}], "meeting_attendees": []}
                    for i in range(skip, min(skip + limit, total))]
            return {"transcripts": rows}
        raise AssertionError("no sentence fetch expected in a listing test")
    return fetcher


class PaginationTests(unittest.TestCase):
    def test_pagination_walks_every_page(self):
        calls = []
        result = wi.fetch_fireflies("2026-05-01", "2026-05-31",
                                    fetcher=make_paged_fetcher(110, calls),
                                    with_sentences=False)
        self.assertEqual(len(result.meetings), 110)
        # every page distinct: no row fetched twice
        ids = {m.provider_id for m in result.meetings}
        self.assertEqual(len(ids), 110)
        self.assertEqual(calls, [0, 50, 100])   # skip advanced by LIST_LIMIT

    def test_single_short_page_stops_after_one_call(self):
        calls = []
        result = wi.fetch_fireflies("2026-05-01", "2026-05-31",
                                    fetcher=make_paged_fetcher(10, calls),
                                    with_sentences=False)
        self.assertEqual(len(result.meetings), 10)
        self.assertEqual(calls, [0])

    def test_exactly_one_full_page_probes_the_next(self):
        calls = []
        result = wi.fetch_fireflies("2026-05-01", "2026-05-31",
                                    fetcher=make_paged_fetcher(wi.LIST_LIMIT, calls),
                                    with_sentences=False)
        self.assertEqual(len(result.meetings), wi.LIST_LIMIT)
        # a full first page forces a second, empty page to confirm the end
        self.assertEqual(calls, [0, wi.LIST_LIMIT])


class ReprocessEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.sources_dir = os.path.join(self.tmp, "sources")
        os.makedirs(self.sources_dir)
        os.makedirs(os.path.join(self.tmp, "wiki", "metadata"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _seed_sources(self, rows):
        for slug, raw in rows:
            al.append_wiki_source(self.tmp, month="2026-05", slug=slug, raw=raw)

    def test_only_garble_ledger_lines_are_candidates(self):
        self._seed_sources([
            ("2026-05-15_lei_owner_weekly",
             "[[2026-05-15_lei_owner_weekly]] | meeting 2026-05-15, Lei | work | "
             "verbatim | hiring | Garbled capture: BD plus perf critique"),
            ("2026-05-29_david_owner_sync",
             "2026-05-29_david_owner_sync | ledger | silent capture, no raw, no content"),
            ("2026-05-30_wwn_rzts_xwi",
             "2026-05-30_wwn_rzts_xwi | ledger, raw only | truncated near-empty capture"),
            ("2026-05-08_maggie_owner_catchup",
             "[[2026-05-08_maggie_owner_catchup]] | meeting 2026-05-08, the owner/Maggie | work "
             "| verbatim | | Garbled; attempted unrecoverable earlier, healed"),
        ])
        _full, _series, candidates = wi.read_index_slugs(self.tmp)
        self.assertIn("2026-05-15_lei_owner_weekly", candidates)
        self.assertNotIn("2026-05-29_david_owner_sync", candidates)     # silent, no garble
        self.assertNotIn("2026-05-30_wwn_rzts_xwi", candidates)       # truncated, no garble
        self.assertNotIn("2026-05-08_maggie_owner_catchup", candidates)  # unrecoverable word

    def test_eligible_excludes_slugs_that_already_have_a_source_page(self):
        candidates = {"2026-05-15_lei_owner_weekly", "2026-05-13_chase_owner"}
        with open(os.path.join(self.sources_dir, "2026-05-13_chase_owner.md"), "w") as f:
            f.write("landed page")
        eligible = wi.reprocess_eligible_slugs(candidates, self.sources_dir)
        self.assertEqual(eligible, {"2026-05-15_lei_owner_weekly"})


class DedupeTests(unittest.TestCase):
    def _meetings(self, ids):
        fetcher = make_fetcher(ids)
        return wi.fetch_fireflies("2026-07-30", "2026-07-30", fetcher=fetcher).meetings

    def test_winner_is_the_capture_with_the_most_sentences(self):
        kept, flags = wi.dedupe_captures(self._meetings(("FF1", "FF2")))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].provider_id, "FF1")
        self.assertEqual(flags, [])
        self.assertEqual(kept[0].extra_metadata["excluded_captures"], ["FF2"])

    def test_loser_with_unique_segment_is_flagged_not_dropped(self):
        kept, flags = wi.dedupe_captures(self._meetings(("FF1", "FF3")))
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(flags), 1)
        self.assertIn("NEEDS-JUDGMENT", flags[0]["reason"])
        self.assertTrue(kept[0].extra_metadata["dedupe_conflict"])

    def test_fred_joined_breaks_a_sentence_count_tie(self):
        a = wi.NormalizedMeeting("fireflies", "A", "Tie Meeting", "2026-07-30", 30, [], ["X"],
                                 [("X", 0, "one")], "", {"fred_joined": False})
        b = wi.NormalizedMeeting("fireflies", "B", "Tie Meeting", "2026-07-30", 30, [], ["X"],
                                 [("X", 0, "one")], "", {"fred_joined": True})
        kept, _ = wi.dedupe_captures([a, b])
        self.assertEqual(kept[0].provider_id, "B")

    def test_non_strict_dedupe_skips_the_coverage_judgment(self):
        kept, flags = wi.dedupe_captures(self._meetings(("FF1", "FF3")), strict=False)
        self.assertEqual(len(kept), 1)
        self.assertEqual(flags, [])

    def test_distinct_meetings_are_not_merged(self):
        a = wi.NormalizedMeeting("fireflies", "A", "One", "2026-07-30", 30, [], ["X"],
                                 [("X", 0, "one")], "", {})
        b = wi.NormalizedMeeting("fireflies", "B", "Two", "2026-07-30", 30, [], ["X"],
                                 [("X", 0, "two")], "", {})
        kept, flags = wi.dedupe_captures([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(flags, [])


class FormattingTests(unittest.TestCase):
    def test_consecutive_same_speaker_sentences_merge_into_one_turn(self):
        turns = wi.merge_turns([("Ada", 10, "One."), ("Ada", 18, "Two."), ("Bo", 30, "Three.")])
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0], ("Ada", 10, "One. Two."))

    def test_raw_mirror_header_and_turn_format(self):
        m = wi.fetch_fireflies("2026-07-30", "2026-07-30",
                               fetcher=make_fetcher(("FF1",))).meetings[0]
        text = wi.render_raw_mirror(m)
        self.assertIn("# Fixture Weekly Sync", text)
        self.assertIn("- Date: 2026-07-30", text)
        self.assertIn("- Duration: 31 min", text)
        self.assertIn("- Speakers: Ada Lovelace, Bo Chen", text)
        self.assertIn("- Invited: Ada Lovelace, Bo Chen", text)
        self.assertIn("- Captured by: Fireflies (API ingest)", text)
        self.assertIn("- Source: https://app.fireflies.ai/view/FF1", text)
        self.assertIn("\n---\n", text)
        body = text.split("\n---\n", 1)[1]
        first = body.split("\n\n")[0]
        self.assertTrue(first.startswith("**Ada Lovelace** [00:10]: Opening the sync."))
        self.assertIn("Two sentences from the same speaker.", first)
        self.assertIn("**Bo Chen** [29:50]: Closing.", body)

    def test_slugify_drops_bracketed_prefixes_and_punctuation(self):
        self.assertEqual(wi.slugify("Weekly GTM & Partnership Meeting"),
                         "weekly_gtm_partnership_meeting")
        self.assertEqual(wi.slugify("[Placeholder] Sync"), "sync")

    def test_stamp_uses_hours_past_an_hour(self):
        self.assertEqual(wi.stamp(70), "01:10")
        self.assertEqual(wi.stamp(3671), "1:01:11")


class ClobberGuardTests(unittest.TestCase):
    def test_existing_raw_file_stops_the_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "2026-07-30_fixture.md")
            wi.write_raw_mirror(path, "first")
            with self.assertRaises(wi.ClobberError):
                wi.write_raw_mirror(path, "second")
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "first")

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "2026-07-30_fixture.md")
            wi.write_raw_mirror(path, "body", dry_run=True)
            self.assertFalse(os.path.exists(path))


class SlugTests(unittest.TestCase):
    def test_known_series_slug_is_reused(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Project DecaCorn Weekly", "2026-07-30",
                                 30, [], ["X"], [("X", 0, "hi")], "", {})
        slug, reason = wi.resolve_series_slug(m, {"project_decacorn_weekly": 4}, [])
        self.assertEqual(slug, "project_decacorn_weekly")
        self.assertIsNone(reason)

    def test_title_containing_an_established_series_reuses_that_series(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Project DecaCorn Weekly", "2026-07-30",
                                 30, [], ["X"], [("X", 0, "hi")], "", {})
        slug, reason = wi.resolve_series_slug(m, {"decacorn_weekly": 5}, [])
        self.assertEqual(slug, "decacorn_weekly")
        self.assertIsNone(reason)

    def test_same_letters_different_word_split_reuses_the_series(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Hiring Stand-up", "2026-07-30",
                                 30, [], ["X"], [("X", 0, "hi")], "", {})
        slug, reason = wi.resolve_series_slug(m, {"hiring_standup": 9}, [])
        self.assertEqual(slug, "hiring_standup")
        self.assertIsNone(reason)

    def test_partial_token_never_counts_as_a_series_match(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Decacornish Weekly", "2026-07-30",
                                 30, [], ["X"], [("X", 0, "hi")], "", {})
        slug, reason = wi.resolve_series_slug(m, {"decacorn_weekly": 5}, [])
        self.assertEqual(slug, "decacornish_weekly")
        self.assertIsNone(reason)

    def test_two_contained_series_is_needs_judgment(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Hiring Stand-up Weekly", "2026-07-30",
                                 30, [], ["X"], [("X", 0, "hi")], "", {})
        slug, reason = wi.resolve_series_slug(
            m, {"hiring_stand": 3, "stand_up_weekly": 4}, [])
        self.assertIn("ambiguous", reason)

    def test_same_attendee_set_reuses_a_single_prior_series(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Untitled Meet", "2026-07-30", 30,
                                 [], ["the owner Zhang", "Lei Lei"], [("X", 0, "hi")], "", {})
        prior = [("lei_owner_weekly", frozenset({"the owner Zhang", "Lei Lei"}))]
        slug, reason = wi.resolve_series_slug(m, {"lei_owner_weekly": 3}, prior)
        self.assertEqual(slug, "lei_owner_weekly")
        self.assertIsNone(reason)

    def test_two_candidate_series_is_needs_judgment(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Untitled Meet", "2026-07-30", 30,
                                 [], ["the owner Zhang", "Lei Lei"], [("X", 0, "hi")], "", {})
        prior = [("lei_owner_weekly", frozenset({"the owner Zhang", "Lei Lei"})),
                 ("lei_owner_sync", frozenset({"the owner Zhang", "Lei Lei"}))]
        slug, reason = wi.resolve_series_slug(
            m, {"lei_owner_weekly": 3, "lei_owner_sync": 2}, prior)
        self.assertIn("ambiguous", reason)


class IndexAndLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, "wiki", "metadata"))
        self.meeting = wi.NormalizedMeeting("fireflies", "A", "Fixture Weekly Sync",
                                            "2026-07-30", 31, [], ["Ada Lovelace"],
                                            [("Ada Lovelace", 0, "hi")],
                                            "https://app.fireflies.ai/view/A", {})

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_append_writes_a_source_row(self):
        line = wi.append_index_line(self.meeting, "2026-07-30_fixture_weekly_sync",
                                    self.tmp)
        rows = al.read_wiki_sources(self.tmp)
        self.assertEqual([r["slug"] for r in rows], ["2026-07-30_fixture_weekly_sync"])
        self.assertEqual(rows[0]["month"], "2026-07")
        self.assertIn("[[2026-07-30_fixture_weekly_sync]] | meeting 2026-07-30, "
                      "Fixture Weekly Sync | work | verbatim |", rows[0]["raw"])
        # the returned value is still the markdown-style "- ..." line
        self.assertTrue(line.startswith("- [[2026-07-30_fixture_weekly_sync]]"))

    def test_both_slugs_land_as_rows(self):
        older = wi.NormalizedMeeting("fireflies", "B", "Older Sync", "2026-07-28", 20, [],
                                     ["Ada Lovelace"], [("Ada Lovelace", 0, "hi")], "", {})
        wi.append_index_line(older, "2026-07-28_older_sync", self.tmp)
        wi.append_index_line(self.meeting, "2026-07-30_fixture_weekly_sync", self.tmp)
        slugs = {r["slug"] for r in al.read_wiki_sources(self.tmp)}
        self.assertEqual(slugs, {"2026-07-28_older_sync", "2026-07-30_fixture_weekly_sync"})

    def test_index_append_is_idempotent_by_hard_stop(self):
        wi.append_index_line(self.meeting, "2026-07-30_fixture_weekly_sync", self.tmp)
        with self.assertRaises(wi.ClobberError):
            wi.append_index_line(self.meeting, "2026-07-30_fixture_weekly_sync", self.tmp)

    def test_replace_appends_a_fresh_row_as_current_state(self):
        slug = "2026-07-30_fixture_weekly_sync"
        al.append_wiki_source(self.tmp, month="2026-07", slug=slug,
                              raw=f"{slug} | ledger | Garbled capture: something")
        line = wi.append_index_line(self.meeting, slug, self.tmp, replace=True)
        # the append-log keeps the garble row as history; the fresh row is last
        rows = [r for r in al.read_wiki_sources(self.tmp) if r["slug"] == slug]
        self.assertEqual(len(rows), 2)
        self.assertNotIn("Garbled capture", rows[-1]["raw"])
        self.assertEqual("- " + rows[-1]["raw"], line)
        # read_index_slugs dedups to the fresh row, so the slug is no candidate now
        full, _series, candidates = wi.read_index_slugs(self.tmp)
        self.assertIn(slug, full)
        self.assertNotIn(slug, candidates)

    def test_log_line_format(self):
        line = wi.append_log_line(self.meeting, "2026-07-30_fixture_weekly_sync",
                                  self.tmp, today="2026-07-31")
        self.assertEqual(line, "- 2026-07-31 | ingest | [[2026-07-30_fixture_weekly_sync]] "
                               "landed via fireflies; scaffold pending judgment half")
        rows = al.read_wiki_log(self.tmp)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["date"], "2026-07-31")
        self.assertEqual(rows[0]["op"], "ingest")
        self.assertIn("[[2026-07-30_fixture_weekly_sync]] landed via fireflies",
                      rows[0]["detail"])


class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        self.meeting = wi.fetch_fireflies("2026-07-30", "2026-07-30",
                                          fetcher=make_fetcher(("FF1",))).meetings[0]

    def test_frontmatter_is_filled_mechanically_and_judgment_left_blank(self):
        text = wi.render_source_scaffold(self.meeting, "2026-07-30_fixture_weekly_sync",
                                         wi.TEMPLATE, today="2026-07-31")
        self.assertIn("type: source", text)
        self.assertIn("project: work", text)
        self.assertIn("created: 2026-07-30", text)
        self.assertIn("ingested: 2026-07-31", text)
        self.assertIn("via: fireflies", text)
        self.assertIn("origin: raw/transcripts/2026-07-30_fixture_weekly_sync.md", text)
        self.assertIn("participants: [Ada Lovelace, Bo Chen]", text)
        for blank in ("meeting_type:", "context:", "confidential:", "distilled:", "tags:"):
            self.assertRegex(text, r"(?m)^" + blank + r"\s*(#.*)?$|^" + blank + r"\s*\[\]")

    def test_body_carries_todo_markers_and_the_transcript_pointer(self):
        text = wi.render_source_scaffold(self.meeting, "2026-07-30_fixture_weekly_sync",
                                         wi.TEMPLATE, today="2026-07-31")
        self.assertIn("TODO wiki-ingest judgment half", text)
        self.assertIn("Fireflies: https://app.fireflies.ai/view/FF1", text)
        self.assertIn("Raw mirror: `wiki/raw/transcripts/"
                      "2026-07-30_fixture_weekly_sync.md`", text)
        self.assertIn("Excluded captures: none", text)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for sub in ("raw", "sources"):
            os.makedirs(os.path.join(self.tmp, sub))
        os.makedirs(os.path.join(self.tmp, "wiki", "metadata"))
        self.ctx = {
            "index_slugs": set(),
            "series_counts": {},
            "prior_pages": [],
            "scorer": wi.load_quality_scorer(),
            "raw_dir": os.path.join(self.tmp, "raw"),
            "sources_dir": os.path.join(self.tmp, "sources"),
            "root": self.tmp,
            "template": wi.TEMPLATE,
            "today": "2026-07-31",
            "dry_run": False,
            "write_scaffold": True,
            "run_checks": tt.run_checks,
        }
        self.meeting = wi.fetch_fireflies("2026-07-30", "2026-07-30",
                                          fetcher=make_fetcher(("FF1",))).meetings[0]

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_full_landing_writes_every_artifact(self):
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "LANDED", rec["notes"])
        self.assertTrue(os.path.isfile(os.path.join(
            self.ctx["raw_dir"], "2026-07-30_fixture_weekly_sync.md")))
        self.assertTrue(os.path.isfile(os.path.join(
            self.ctx["sources_dir"], "2026-07-30_fixture_weekly_sync.md")))
        slugs = {r["slug"] for r in al.read_wiki_sources(self.tmp)}
        self.assertIn("2026-07-30_fixture_weekly_sync", slugs)
        self.assertTrue(any(r["op"] == "ingest" for r in al.read_wiki_log(self.tmp)))

    def test_already_ingested_slug_hard_stops(self):
        self.ctx["index_slugs"].add("2026-07-30_fixture_weekly_sync")
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "SKIPPED")
        self.assertIn("already ingested", rec["notes"][0])
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_dry_run_lands_nothing(self):
        self.ctx["dry_run"] = True
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "LANDED")
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))
        self.assertEqual(al.read_wiki_sources(self.tmp), [])

    def test_tripwire_failure_blocks_index_and_log(self):
        self.meeting.duration_min = 200          # capture covers a fraction of it
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FAILED")
        self.assertEqual(al.read_wiki_sources(self.tmp), [])
        # the tripwire runs before the raw mirror is written, so a
        # FAIL must never leave a mirror orphaned on disk with no index entry.
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))
        self.assertEqual(al.read_wiki_log(self.tmp), [])

    def test_tripwire_failure_retries_cleanly_not_clobber_guard(self):
        # regression: since a tripwire FAIL no longer writes the raw
        # mirror, a retry (e.g. next weekly run, same meeting still "missing"
        # from the index) re-hits the same tripwire FAIL, never a clobber
        # guard. That's what makes the failure self-consistent instead of
        # permanently stuck.
        self.meeting.duration_min = 200
        first = wi.land_meeting(self.meeting, self.ctx)
        second = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(first["status"], "FAILED")
        self.assertEqual(second["status"], "FAILED")
        self.assertTrue(any("tripwire FAIL" in n for n in second["notes"]))
        self.assertFalse(any("clobber guard" in n for n in second["notes"]))
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_dedupe_conflict_stops_before_any_write(self):
        self.meeting.extra_metadata["dedupe_conflict"] = True
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FLAGGED")
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_garbled_capture_is_flagged_and_never_mirrored(self):
        speakers = ["Ada Lovelace", "Bo Chen"]
        garbled = [(speakers[i % 2], i * 300, "Uh.") for i in range(6)]
        self.meeting.sentences = garbled
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FLAGGED")
        self.assertIn("garbled", rec["notes"][0])
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_scaffold_exists_fails_before_raw_mirror(self):
        # a pre-existing source page must FAIL before the raw mirror is
        # written, or the mirror is orphaned with no index entry (raw/ immutable,
        # so a retry clobber-guards forever). Same shape as the index guard.
        slug = "2026-07-30_fixture_weekly_sync"
        with open(os.path.join(self.ctx["sources_dir"], f"{slug}.md"),
                  "w", encoding="utf-8") as f:
            f.write("pre-existing source page\n")
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FAILED")
        self.assertTrue(any("source page already exists" in n for n in rec["notes"]))
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))
        self.assertEqual(al.read_wiki_sources(self.tmp), [])
        self.assertEqual(al.read_wiki_log(self.tmp), [])

    def test_scaffold_exists_retries_cleanly_not_clobber_guard(self):
        # No mirror was written, so a retry re-hits the same clean FAIL, never a
        # clobber guard on an orphaned raw mirror.
        slug = "2026-07-30_fixture_weekly_sync"
        with open(os.path.join(self.ctx["sources_dir"], f"{slug}.md"),
                  "w", encoding="utf-8") as f:
            f.write("pre-existing source page\n")
        first = wi.land_meeting(self.meeting, self.ctx)
        second = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(first["status"], "FAILED")
        self.assertEqual(second["status"], "FAILED")
        self.assertFalse(any("clobber guard" in n for n in second["notes"]))
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_index_carries_slug_fails_before_raw_mirror(self):
        # the index clobber guard must FAIL before the raw mirror is
        # written. Drift case: the on-disk shard carries the slug but the
        # in-memory index_slugs set does not, so the SKIPPED short-circuit
        # doesn't catch it and control reaches the index guard.
        slug = "2026-07-30_fixture_weekly_sync"
        wi.append_index_line(self.meeting, slug, self.ctx["root"])
        self.assertTrue(wi.index_carries_slug(slug, self.ctx["root"]))
        self.assertNotIn(slug, self.ctx["index_slugs"])
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FAILED")
        self.assertTrue(any("index guard" in n for n in rec["notes"]))
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))
        self.assertFalse(os.listdir(self.ctx["sources_dir"]))
        self.assertEqual(al.read_wiki_log(self.tmp), [])

    def test_index_carries_slug_retries_cleanly_not_clobber_guard(self):
        # No mirror written on the index-guard FAIL, so a retry re-hits the same
        # clean index-guard FAIL, never a clobber guard on an orphaned mirror.
        slug = "2026-07-30_fixture_weekly_sync"
        wi.append_index_line(self.meeting, slug, self.ctx["root"])
        first = wi.land_meeting(self.meeting, self.ctx)
        second = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(first["status"], "FAILED")
        self.assertEqual(second["status"], "FAILED")
        self.assertTrue(any("index guard" in n for n in second["notes"]))
        self.assertFalse(any("clobber guard" in n for n in second["notes"]))
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_missing_scorer_degrades_gracefully(self):
        self.ctx["scorer"] = None
        self.assertIsNone(wi.garble_check("text", None))

    def _make_garbled(self):
        speakers = ["Ada Lovelace", "Bo Chen"]
        self.meeting.sentences = [(speakers[i % 2], i * 300, "Uh.") for i in range(6)]

    def _clean_asr_text(self):
        a = ("We reviewed the quarterly roadmap this morning and aligned on three "
             "priorities: finishing the payments integration workstream, tightening "
             "partner onboarding, and drafting a clearer settlement policy before the "
             "next board update. Henry will own the on-ramp vendor comparison and "
             "circulate a short memo by Friday for everyone to react to.")
        b = ("Agreed on all of that. I also want us to confirm the dispute handling "
             "flow with the vendor, run one more load test against the staging "
             "cluster, and lock the launch window so marketing can schedule the "
             "announcement. If the numbers hold we ship the developer preview and "
             "start collecting structured feedback from the first cohort.")
        return ("# Fixture Weekly Sync\n\n- Date: 2026-07-30\n---\n"
                f"**Ada Lovelace** [00:00]: {a}\n\n**Bo Chen** [02:30]: {b}\n")

    def test_auto_retranscribe_lands_recovered_mirror(self):
        self._make_garbled()
        self.meeting.duration_min = 3            # so the clean span clears tripwires
        self.ctx["auto_retranscribe"] = True
        self.ctx["root"] = self.tmp
        asr = os.path.join(self.ctx["raw_dir"],
                           "2026-07-30_fixture_weekly_sync_asr.md")

        def stub(provider_id, slug, root):
            with open(asr, "w", encoding="utf-8") as f:
                f.write(self._clean_asr_text())
            return 0, "retranscribed", ""
        self.ctx["retranscribe"] = stub

        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "LANDED", rec["notes"])
        self.assertTrue(rec["recovered"])
        # the engine's recovered mirror is used; the original garble is never mirrored
        self.assertTrue(os.path.isfile(asr))
        self.assertFalse(os.path.isfile(os.path.join(
            self.ctx["raw_dir"], "2026-07-30_fixture_weekly_sync.md")))
        page = os.path.join(self.ctx["sources_dir"],
                            "2026-07-30_fixture_weekly_sync.md")
        with open(page, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("origin: raw/transcripts/2026-07-30_fixture_weekly_sync_asr.md",
                      text)
        self.assertIn("Raw mirror: `wiki/raw/transcripts/"
                      "2026-07-30_fixture_weekly_sync_asr.md`", text)
        self.assertIn("recovered:", text)
        self.assertTrue(any(r["op"] == "ingest" for r in al.read_wiki_log(self.tmp)))

    def test_auto_retranscribe_abort_falls_back_to_flag(self):
        self._make_garbled()
        self.ctx["auto_retranscribe"] = True
        self.ctx["root"] = self.tmp
        self.ctx["retranscribe"] = lambda pid, slug, root: (1, "", "over cap")
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FLAGGED")
        self.assertIn("auto-retranscribe failed or over cap", " ".join(rec["notes"]))
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))
        self.assertEqual(al.read_wiki_sources(self.tmp), [])

    def test_dry_run_defers_auto_retranscribe_without_spending(self):
        self._make_garbled()
        self.ctx["auto_retranscribe"] = True
        self.ctx["dry_run"] = True
        self.ctx["root"] = self.tmp
        called = []
        self.ctx["retranscribe"] = lambda pid, slug, root: called.append(1) or (0, "", "")
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FLAGGED")
        self.assertEqual(called, [])          # never spends on a dry run
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_reprocess_relands_a_garble_ledger_line_and_replaces_it(self):
        slug = "2026-07-30_fixture_weekly_sync"
        al.append_wiki_source(self.tmp, month="2026-07", slug=slug,
                              raw=f"{slug} | ledger | Garbled capture: something")
        self.ctx["index_slugs"].add(slug)
        self.ctx["reprocess"] = True
        self.ctx["reprocess_eligible"] = {slug}
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "LANDED", rec["notes"])
        # the fresh row is appended; read_index_slugs dedups to it as current state
        rows = [r for r in al.read_wiki_sources(self.tmp) if r["slug"] == slug]
        self.assertNotIn("Garbled capture", rows[-1]["raw"])
        self.assertIn(f"[[{slug}]]", rows[-1]["raw"])
        full, _series, candidates = wi.read_index_slugs(self.tmp)
        self.assertIn(slug, full)
        self.assertNotIn(slug, candidates)

    def test_reprocess_still_skips_a_non_eligible_indexed_slug(self):
        slug = "2026-07-30_fixture_weekly_sync"
        self.ctx["index_slugs"].add(slug)
        self.ctx["reprocess"] = True
        self.ctx["reprocess_eligible"] = set()      # e.g. a silent ledger line
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "SKIPPED")
        self.assertFalse(os.listdir(self.ctx["raw_dir"]))

    def test_existing_source_page_fails_rather_than_overwrites(self):
        page = os.path.join(self.ctx["sources_dir"], "2026-07-30_fixture_weekly_sync.md")
        with open(page, "w", encoding="utf-8") as f:
            f.write("existing page")
        rec = wi.land_meeting(self.meeting, self.ctx)
        self.assertEqual(rec["status"], "FAILED")
        with open(page, encoding="utf-8") as f:
            self.assertEqual(f.read(), "existing page")

class LandedMeetingTitles(unittest.TestCase):
    """A meeting landed under an overridden series slug stays recognized."""

    def _hub(self, rows):
        hub = tempfile.mkdtemp()
        d = os.path.join(hub, "wiki", "metadata")
        os.makedirs(d)
        with open(os.path.join(d, "sources.jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        self.addCleanup(shutil.rmtree, hub)
        return hub

    def test_reads_both_row_shapes(self):
        hub = self._hub([
            {"month": "2026-11", "slug": "2026-11-25_catch_up",
             "raw": "[[2026-11-25_catch_up]] | meeting 2026-11-25, KK <> Sam | work "
                    "| verbatim | TODO annotation (wiki-ingest judgment half)"},
            {"month": "2026-11", "slug": "2026-11-20_dana_sam_sync",
             "raw": "meeting 2026-11-20, Dana - Sam | work | LEDGER: silent capture"},
        ])
        got = wi.landed_meeting_titles(hub)
        self.assertEqual(got[("2026-11-25", "KK <> Sam")], "2026-11-25_catch_up")
        self.assertEqual(got[("2026-11-20", "Dana - Sam")], "2026-11-20_dana_sam_sync")

    def test_override_is_not_a_second_ingest(self):
        hub = self._hub([
            {"month": "2026-11", "slug": "2026-11-25_catch_up",
             "raw": "[[2026-11-25_catch_up]] | meeting 2026-11-25, KK <> Sam | work "
                    "| verbatim | TODO annotation"},
        ])
        titles = wi.landed_meeting_titles(hub)
        # resolve_series_slug derives kk_sam from this title, never catch_up
        self.assertEqual(wi.slugify("KK <> Sam"), "kk_sam")
        self.assertEqual(titles.get(("2026-11-25", "KK <> Sam")), "2026-11-25_catch_up")


class PipeInProviderTitle(unittest.TestCase):
    """A provider title containing " | " must still key the clobber guard.

    Examples: "Zoom | Sam/Marc/Chris", "Partner Sync | Monthly", "Panel Prep
    | Spring Summit". The
    title regex used to stop at the first pipe, so the stored key was a prefix
    that could never match the provider's real title. Two failures followed:
    the guard went blind, so such a meeting could land twice under two slugs;
    and two same-day meetings sharing the text before their first pipe
    collapsed onto one key, so the guard could refuse the second falsely.
    """

    def _hub(self, rows):
        hub = tempfile.mkdtemp()
        d = os.path.join(hub, "wiki", "metadata")
        os.makedirs(d)
        with open(os.path.join(d, "sources.jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        self.addCleanup(shutil.rmtree, hub)
        return hub

    def test_interior_pipe_is_part_of_the_title(self):
        hub = self._hub([
            {"month": "2026-11", "slug": "2026-11-18_partner_bi_weekly_sync",
             "raw": "[[2026-11-18_partner_bi_weekly_sync]] | meeting "
                    "2026-11-18, Zoom | Sam/Marc/Chris | work | verbatim "
                    "| TODO annotation (wiki-ingest judgment half)"},
        ])
        titles = wi.landed_meeting_titles(hub)
        self.assertEqual(titles.get(("2026-11-18", "Zoom | Sam/Marc/Chris")),
                         "2026-11-18_partner_bi_weekly_sync")
        # and the truncated prefix must NOT be a key, or the guard fires falsely
        self.assertNotIn(("2026-11-18", "Zoom"), titles)

    def test_two_titles_sharing_a_prefix_stay_distinct(self):
        hub = self._hub([
            {"month": "2026-09", "slug": "2026-09-22_a",
             "raw": "[[2026-09-22_a]] | meeting 2026-09-22, Sync | Alpha | work "
                    "| verbatim | TODO annotation"},
            {"month": "2026-09", "slug": "2026-09-22_b",
             "raw": "[[2026-09-22_b]] | meeting 2026-09-22, Sync | Beta | work "
                    "| verbatim | TODO annotation"},
        ])
        titles = wi.landed_meeting_titles(hub)
        self.assertEqual(titles.get(("2026-09-22", "Sync | Alpha")), "2026-09-22_a")
        self.assertEqual(titles.get(("2026-09-22", "Sync | Beta")), "2026-09-22_b")

    def test_a_plain_title_still_reads(self):
        hub = self._hub([
            {"month": "2026-09", "slug": "2026-09-15_decacorn_weekly",
             "raw": "[[2026-09-15_decacorn_weekly]] | meeting 2026-09-15, "
                    "Project DecaCorn Weekly | work | verbatim | TODO annotation"},
        ])
        titles = wi.landed_meeting_titles(hub)
        self.assertEqual(titles.get(("2026-09-15", "Project DecaCorn Weekly")),
                         "2026-09-15_decacorn_weekly")


class SeriesAliases(unittest.TestCase):
    """A consolidated series: the Sam/Priya 1:1s collapse into one survivor.
    SERIES_ALIASES ships empty, so each test installs the example map."""

    def setUp(self):
        self._saved = wi.SERIES_ALIASES
        wi.SERIES_ALIASES = {"sam_priya_daily": "sam_priya",
                             "sam_priya_weekly": "sam_priya"}

    def tearDown(self):
        wi.SERIES_ALIASES = self._saved

    def test_canonical_series_maps_retired_names(self):
        self.assertEqual(wi.canonical_series("sam_priya_daily"), "sam_priya")
        self.assertEqual(wi.canonical_series("sam_priya_weekly"), "sam_priya")

    def test_canonical_series_passes_through_everything_else(self):
        for slug in ("decacorn_weekly", "sam_priya", "daily_sync", "catch_up"):
            self.assertEqual(wi.canonical_series(slug), slug)

    def test_retired_title_lands_in_the_surviving_series(self):
        m = wi.NormalizedMeeting("fireflies", "A", "Sam Priya Weekly", "2026-12-01", 30,
                                 [], ["X"],
                                 [("X", 0, "hi")], "", {})
        slug, reason = wi.resolve_series_slug(m, {"sam_priya_weekly": 32}, [])
        self.assertEqual(slug, "sam_priya")
        self.assertIsNone(reason)

    def test_roster_matching_both_retired_names_is_no_longer_ambiguous(self):
        roster = frozenset({"Sam Rivera", "Priya Patel"})
        m = wi.NormalizedMeeting("fireflies", "A", "gac-zajw-gmd", "2026-12-01", 30,
                                 [], ["Sam Rivera", "Priya Patel"],
                                 [("Sam Rivera", 0, "hi")], "", {})
        prior = [("sam_priya_daily", roster), ("sam_priya_weekly", roster)]
        counts = {"sam_priya_daily": 3, "sam_priya_weekly": 32}
        slug, reason = wi.resolve_series_slug(m, counts, prior)
        self.assertEqual(slug, "sam_priya")
        self.assertIsNone(reason, "both retired names collapse to one survivor")

    def test_a_real_ambiguity_still_flags(self):
        roster = frozenset({"Sam Rivera", "Priya Patel"})
        m = wi.NormalizedMeeting("fireflies", "A", "zzz-code", "2026-12-01", 30,
                                 [], ["Sam Rivera", "Priya Patel"],
                                 [("Sam Rivera", 0, "hi")], "", {})
        prior = [("demo_flow", roster), ("sam_priya_weekly", roster)]
        counts = {"demo_flow": 4, "sam_priya_weekly": 32}
        slug, reason = wi.resolve_series_slug(m, counts, prior)
        self.assertIsNotNone(reason, "demo_flow is a genuinely different series")


class DiarizedWinsDedupe(unittest.TestCase):
    """The owner's call: the named capture is the merge base even when
    another capture holds more sentences."""

    @staticmethod
    def _cap(pid, speakers, n, fred=False):
        return wi.NormalizedMeeting(
            "fireflies", pid, "daily sync", "2026-11-17", 56, [], speakers,
            [(speakers[0], float(i), "hi") for i in range(n)], "",
            {"fred_joined": fred})

    def test_is_diarized(self):
        self.assertFalse(wi.is_diarized(self._cap("A", ["Speaker 1", "Speaker 2"], 2)))
        self.assertFalse(wi.is_diarized(self._cap("B", ["unassigned"], 1)))
        self.assertTrue(wi.is_diarized(self._cap("C", ["Sam Rivera"], 1)))
        self.assertTrue(wi.is_diarized(self._cap("D", ["Speaker 1", "Sam Rivera"], 2)))

    def test_named_capture_wins_over_a_fuller_undiarized_one(self):
        # the real 2026-11-17 daily sync shape: 893 undiarized vs 787 named
        undiarized = self._cap("U", ["Speaker 1", "Speaker 2"], 60)
        named = self._cap("N", ["Sam Rivera", "Priya Patel"], 40)
        kept, _flags = wi.dedupe_captures([undiarized, named], strict=False)
        self.assertEqual([m.provider_id for m in kept], ["N"])

    def test_sentence_count_still_decides_between_two_named_captures(self):
        small = self._cap("S", ["Sam Rivera"], 10)
        big = self._cap("B", ["Sam Rivera", "Priya Patel"], 50)
        kept, _flags = wi.dedupe_captures([small, big], strict=False)
        self.assertEqual([m.provider_id for m in kept], ["B"])

    def test_fred_joined_still_breaks_a_tie(self):
        plain = self._cap("P", ["Sam Rivera"], 20, fred=False)
        fred = self._cap("F", ["Sam Rivera"], 20, fred=True)
        kept, _flags = wi.dedupe_captures([plain, fred], strict=False)
        self.assertEqual([m.provider_id for m in kept], ["F"])

    def test_all_undiarized_falls_back_to_sentence_count(self):
        a = self._cap("A", ["Speaker 1"], 10)
        b = self._cap("B", ["Speaker 1", "Speaker 2"], 30)
        kept, _flags = wi.dedupe_captures([a, b], strict=False)
        self.assertEqual([m.provider_id for m in kept], ["B"])


class CrossTitleDuplicates(unittest.TestCase):
    """One recording captured under two titles (a human title vs a raw meeting
    code like qmx-amyy-iwe) is flagged, not
    silently landed twice. Two Fireflies bots ASR the same audio differently,
    so detection keys on n-gram timing under a constant offset."""

    LINES = [
        "so the build server is basically what runs every test on each commit",
        "and some of the runners will have two cores reserved for the slow suite",
        "the scripts clean and validate the logs and then cut them into pieces",
        "the most useful signal is the retry data from the flaky test dashboard",
        "we borrow capacity from the other team's pool to cover that spike",
        "whenever you hit the queue threshold it automatically scales across",
        "i do have a hard stop in about four minutes so let us wrap this up now",
        "ideally we ship the new release next quarter once the pipeline works",
        "the frame counts do not really need to be shown to the user at all here",
        "she is also the co-author of the deploy tooling and she will be leaving",
    ]

    def _cap(self, pid, title, lines, offset=0.0, step=60.0):
        sents = [("Speaker 1", offset + k * step, t) for k, t in enumerate(lines)]
        return wi.NormalizedMeeting("fireflies", pid, title, "2026-11-14", 120,
                                    [], ["Speaker 1"], sents, "", {})

    def test_flags_one_recording_under_two_titles(self):
        a = self._cap("A", "Orbit", self.LINES)
        b = self._cap("B", "qmx-amyy-iwe", self.LINES, offset=557.0)
        flags = wi.cross_title_duplicates([a, b])
        self.assertEqual(len(flags), 1)
        self.assertIn("cross-title duplicate NEEDS-JUDGMENT", flags[0]["reason"])
        self.assertIn("one recording under two", flags[0]["reason"])

    def test_reports_the_recovered_offset(self):
        a = self._cap("A", "Orbit", self.LINES)
        b = self._cap("B", "qmx-amyy-iwe", self.LINES, offset=557.0)
        verdict, agreeing, span, offset = wi.same_recording(a, b)
        self.assertTrue(verdict)
        self.assertAlmostEqual(offset, -557.0, delta=OFFSET_TOL)
        self.assertGreaterEqual(agreeing, wi.MIN_AGREEING_NGRAMS)

    def test_same_title_is_left_to_dedupe_captures(self):
        a = self._cap("A", "Orbit", self.LINES)
        b = self._cap("B", "orbit", self.LINES, offset=557.0)
        self.assertEqual(wi.cross_title_duplicates([a, b]), [])

    def test_unrelated_same_day_meetings_are_not_flagged(self):
        a = self._cap("A", "Orbit", self.LINES)
        b = self._cap("B", "daily sync", [
            "we need to assemble the camera cables before the arm will run at all",
            "the bambu printer is around two or three thousand dollars i believe",
            "my hand is a bit clumsy so it might take an hour to put together",
            "i am planning to get a three d printer for us later on once we are set",
        ])
        self.assertEqual(wi.cross_title_duplicates([a, b]), [])

    def test_a_few_stock_phrases_cannot_carry_a_false_positive(self):
        stock = ["that makes a lot of sense to me", "yeah i think that is right"]
        a = self._cap("A", "one", stock + ["an entirely different first topic here"])
        b = self._cap("B", "two", stock + ["a completely unrelated second topic here"])
        verdict, agreeing, _span, _off = wi.same_recording(a, b)
        self.assertFalse(verdict)
        self.assertLess(agreeing, wi.MIN_AGREEING_NGRAMS)

    def test_agreement_must_span_real_time_not_one_cluster(self):
        # plenty of agreeing n-grams, but all inside 30 seconds
        a = self._cap("A", "one", self.LINES, step=3.0)
        b = self._cap("B", "two", self.LINES, offset=100.0, step=3.0)
        verdict, agreeing, span, _off = wi.same_recording(a, b)
        self.assertGreaterEqual(agreeing, wi.MIN_AGREEING_NGRAMS)
        self.assertLess(span, wi.MIN_AGREEING_SPAN_S)
        self.assertFalse(verdict)

    def test_different_days_are_never_compared(self):
        a = self._cap("A", "Orbit", self.LINES)
        b = self._cap("B", "qmx-amyy-iwe", self.LINES, offset=557.0)
        b.date = "2026-11-15"
        self.assertEqual(wi.cross_title_duplicates([a, b]), [])

    def test_untimed_sentences_are_skipped(self):
        m = wi.NormalizedMeeting("fireflies", "A", "x", "2026-11-14", 10, [],
                                 ["Speaker 1"],
                                 [("Speaker 1", None, self.LINES[0])], "", {})
        self.assertEqual(wi.ngram_times(m), {})


OFFSET_TOL = wi.OFFSET_BUCKET_S


class SpeakerRosterDedupe(unittest.TestCase):
    """Fireflies repeats names in its speakers array; the roster must not."""

    def test_provider_duplicates_are_collapsed_in_order(self):
        row = {"id": "A", "title": "Product Cycle Automation daily",
               "dateString": "2026-11-17T00:00:00.000Z",
               "speakers": [{"name": "Priya Patel"}, {"name": "Priya Patel"},
                            {"name": "Jordan Doe"}]}
        m = wi.normalize_fireflies(row, [])
        self.assertEqual(m.speakers, ["Priya Patel", "Jordan Doe"])

    def test_distinct_rosters_are_untouched(self):
        row = {"id": "A", "title": "t", "dateString": "2026-11-17T00:00:00.000Z",
               "speakers": [{"name": "Sam Rivera"}, {"name": "Alex Kim"}]}
        self.assertEqual(wi.normalize_fireflies(row, []).speakers,
                         ["Sam Rivera", "Alex Kim"])

    def test_nameless_entries_are_dropped(self):
        row = {"id": "A", "title": "t", "dateString": "2026-11-17T00:00:00.000Z",
               "speakers": [{"name": "Sam Rivera"}, {}, {"name": None}]}
        self.assertEqual(wi.normalize_fireflies(row, []).speakers, ["Sam Rivera"])

    def test_fallback_from_sentences_still_dedupes(self):
        row = {"id": "A", "title": "t", "dateString": "2026-11-17T00:00:00.000Z"}
        sents = [{"speaker_name": "Sam Rivera", "start_time": 0.0, "text": "hi"},
                 {"speaker_name": "Sam Rivera", "start_time": 1.0, "text": "again"},
                 {"speaker_name": "Alex Kim", "start_time": 2.0, "text": "yes"}]
        self.assertEqual(wi.normalize_fireflies(row, sents).speakers,
                         ["Sam Rivera", "Alex Kim"])


class AnonymousRostersAreNotEvidence(unittest.TestCase):
    """An undiarized capture has no roster evidence, so the roster path must
    not fire. Before this, `[Speaker 1, Speaker 2]` matched every other
    undiarized page and flagged a 4-way ambiguity on noise."""

    @staticmethod
    def _m(speakers, title="zzz-code"):
        return wi.NormalizedMeeting("fireflies", "A", title, "2026-10-29", 30, [],
                                    list(speakers),
                                    [(speakers[0], 0.0, "hi")], "", {})

    def test_named_roster_drops_anonymous_labels(self):
        self.assertEqual(wi.named_roster(["Speaker 1", "Speaker 2"]), frozenset())
        self.assertEqual(wi.named_roster(["unassigned", "Unknown"]), frozenset())
        self.assertEqual(wi.named_roster(["Speaker 1", "Sam Rivera"]),
                         frozenset({"Sam Rivera"}))
        self.assertEqual(wi.named_roster(None), frozenset())

    def test_undiarized_capture_no_longer_matches_four_series(self):
        anon = frozenset({"Speaker 1", "Speaker 2"})
        prior = [("lee_dana", anon), ("catch_up", anon),
                 ("daily_sync", anon), ("mei_sam", anon)]
        counts = {"lee_dana": 4, "catch_up": 9, "daily_sync": 3, "mei_sam": 2}
        slug, reason = wi.resolve_series_slug(self._m(["Speaker 1", "Speaker 2"]),
                                             counts, prior)
        self.assertEqual(slug, "zzz_code")
        self.assertIsNone(reason, "an anonymous roster must not produce a match")

    def test_a_real_named_roster_still_resolves(self):
        roster = frozenset({"Sam Rivera", "Priya Patel"})
        prior = [("sam_priya", roster)]
        slug, reason = wi.resolve_series_slug(
            self._m(["Sam Rivera", "Priya Patel"]), {"sam_priya": 32}, prior)
        self.assertEqual(slug, "sam_priya")
        self.assertIsNone(reason)

    def test_a_named_capture_does_not_match_an_anonymous_prior_page(self):
        prior = [("catch_up", frozenset({"Speaker 1", "Speaker 2"}))]
        slug, reason = wi.resolve_series_slug(
            self._m(["Sam Rivera", "Lee Park"]), {"catch_up": 9}, prior)
        self.assertEqual(slug, "zzz_code")
        self.assertIsNone(reason)

    def test_a_real_ambiguity_between_named_series_still_flags(self):
        roster = frozenset({"Sam Rivera", "Priya Patel"})
        prior = [("demo_flow", roster), ("some_other", roster)]
        slug, reason = wi.resolve_series_slug(
            self._m(["Sam Rivera", "Priya Patel"]),
            {"demo_flow": 4, "some_other": 3}, prior)
        self.assertIsNotNone(reason)


class DedupeCoverageOffsetTests(unittest.TestCase):
    """A duplicate capture's clock is offset from the winner's.

    Two Fireflies bots join one call seconds or minutes apart, so the same
    utterance carries different timestamps in each capture. Comparing raw
    timestamps against the winner's coverage mis-reads speech the winner
    already holds as sitting outside it, which would fold duplicate content
    into an immutable raw/ mirror. Worked case: a real pair, a
    109.5s offset, winner carries at 02:12 what the loser stamps 00:24.
    """

    def _cap(self, pid, speakers, sentences, dur=45):
        return wi.NormalizedMeeting(
            source="fireflies", provider_id=pid,
            title="Weekly GTM & Partnership Meeting", date="2026-10-22",
            duration_min=dur, attendees=[], speakers=speakers,
            sentences=sentences, provider_link="", extra_metadata={})

    def _shared_text(self, i):
        # Distinct 5-gram-rich lines so same_recording can vote an offset.
        return (f"so the partnership pipeline item number {i} is the one we "
                f"should prioritise before the quarter closes properly")

    def test_offset_duplicate_is_not_reported_as_outside(self):
        OFF = 109.5
        win = self._cap("WIN", ["Sam Rivera", "Dana Shore"],
                        [("Sam Rivera", 81.0 + OFF * 0 + i * 30.0, self._shared_text(i))
                         for i in range(20)])
        # Same speech, every timestamp 109.5s EARLIER than the winner's.
        lose = self._cap("LOSE", ["Speaker 1", "Speaker 2"],
                         [("Speaker 1", (81.0 + i * 30.0) - OFF, self._shared_text(i))
                          for i in range(20)])
        kept, flags = wi.dedupe_captures([win, lose], strict=True)
        self.assertEqual([m.provider_id for m in kept], ["WIN"])
        self.assertEqual(flags, [],
                         "offset duplicate must not raise NEEDS-JUDGMENT")
        self.assertIn("LOSE",
                      kept[0].extra_metadata.get("excluded_captures", []))

    def test_genuine_outside_content_still_flags(self):
        win = self._cap("WIN", ["Sam Rivera", "Dana Shore"],
                        [("Sam Rivera", 600.0 + i * 30.0, self._shared_text(i))
                         for i in range(20)])
        lose = list(self._cap("LOSE", ["Speaker 1"],
                    [("Speaker 1", 600.0 + i * 30.0, self._shared_text(i))
                     for i in range(20)]).sentences)
        # A real tail the winner never recorded, far past any plausible offset.
        lose.append(("Speaker 1", 4000.0,
                     "one last thing before we drop, the renewal date moved to "
                     "the following month so please update the tracker today"))
        loser = self._cap("LOSE", ["Speaker 1"], lose)
        _kept, flags = wi.dedupe_captures([win, loser], strict=True)
        self.assertTrue(any("NEEDS-JUDGMENT" in f["reason"] for f in flags),
                        "genuinely uncovered turns must still flag")


class MandarinSameRecordingTests(unittest.TestCase):
    """same_recording must work on Mandarin, which has no word spaces.

    Whitespace tokens in Chinese are whole CLAUSES ("好，我们开聊吧。" -> 2 tokens),
    so a 5-token gram spans several clauses and two ASR passes over one audio
    stream never render it identically. Word grams therefore score ZERO on
    Mandarin and the detector went blind to every Mandarin duplicate. A real
    pair scored 0 agreeing word grams and over a thousand agreeing character
    grams.
    """

    def _cap(self, pid, sentences):
        return wi.NormalizedMeeting(
            source="fireflies", provider_id=pid, title="catch up",
            date="2026-10-15", duration_min=70, attendees=[],
            speakers=["Sam Rivera", "Mei Lin"], sentences=sentences,
            provider_link="", extra_metadata={})

    # Two renderings of one Mandarin stream: same speech, ASR differs in
    # punctuation and a few characters, exactly as two bots would transcribe it.
    A = ["我们现在先把这个合约的事情过一遍然后再聊后面的安排",
         "对这个事情我觉得应该先跟对方确认一下时间表再决定",
         "然后关于那个预算的部分我这边还需要再核对一下数字"]
    B = ["我们现在先把这个合约的事情过一遍，然后再聊后面的安排。",
         "对，这个事情我觉得应该先跟对方确认一下时间表，再决定。",
         "然后关于那个预算的部分，我这边还需要再核对一下数字。"]

    def test_mandarin_duplicate_is_detected(self):
        a = self._cap("A", [("Sam Rivera", 60.0 + i * 200.0, t)
                            for i, t in enumerate(self.A)])
        b = self._cap("B", [("Sam Rivera", i * 200.0, t)
                            for i, t in enumerate(self.B)])
        verdict, agreeing, span, offset = wi.same_recording(a, b)
        self.assertGreater(agreeing, 0,
                           "character grams must agree across ASR variants")
        self.assertAlmostEqual(offset, 60.0, delta=wi.OFFSET_BUCKET_S)
        self.assertGreaterEqual(span, 0.0)

    def test_word_grams_alone_would_have_missed_it(self):
        """Pin the reason the fix was needed, so nobody 'simplifies' it away."""
        a = self._cap("A", [("Sam Rivera", 60.0 + i * 200.0, t)
                            for i, t in enumerate(self.A)])
        b = self._cap("B", [("Sam Rivera", i * 200.0, t)
                            for i, t in enumerate(self.B)])
        word_only_a = {g for g in wi.ngram_times(a) if g.startswith("w:")}
        word_only_b = {g for g in wi.ngram_times(b) if g.startswith("w:")}
        self.assertEqual(word_only_a & word_only_b, set(),
                         "word grams are expected to find nothing in Mandarin")
        char_a = {g for g in wi.ngram_times(a) if g.startswith("c:")}
        char_b = {g for g in wi.ngram_times(b) if g.startswith("c:")}
        self.assertTrue(char_a & char_b)

    def test_distinct_mandarin_meetings_do_not_align(self):
        a = self._cap("A", [("Sam Rivera", i * 200.0, t)
                            for i, t in enumerate(self.A)])
        other = ["今天主要想聊一下招聘的进度以及下个季度的目标设定",
                 "我觉得这个方向还需要再看看市场的反馈才能下结论",
                 "好那就先这样我们下周再找时间详细聊一下这个计划"]
        b = self._cap("B", [("Sam Rivera", i * 200.0, t)
                            for i, t in enumerate(other)])
        verdict, agreeing, _span, _off = wi.same_recording(a, b)
        self.assertFalse(verdict)
        self.assertLess(agreeing, wi.MIN_AGREEING_NGRAMS)


class TitleCollisionTests(unittest.TestCase):
    """Two different meetings can share a generic title on one day.

    Grouping is by (source, date, slugified title), so "Sync up" twice in a day
    put two separate calls in one group and the shorter was discarded as a
    duplicate: a raw capture with no page, which Rule 4 forbids. Worked case:
    a Chris/Sam pair, both titled "Sync up", sharing zero speech.
    """

    def _cap(self, pid, sentences, title="Sync up"):
        return wi.NormalizedMeeting(
            source="fireflies", provider_id=pid, title=title,
            date="2026-10-12", duration_min=24, attendees=[],
            speakers=["Chris Vale", "Sam Rivera"], sentences=sentences,
            provider_link="", extra_metadata={})

    def test_same_title_different_speech_keeps_both(self):
        a = self._cap("A", [("Chris Vale", 10.0 + i * 60.0,
                             f"let us walk through the contract item {i} now")
                            for i in range(12)])
        b = self._cap("B", [("Sam Rivera", 5.0 + i * 60.0,
                             f"separately I want to raise the hiring plan {i}")
                            for i in range(12)])
        kept, flags = wi.dedupe_captures([a, b], strict=True)
        self.assertEqual({m.provider_id for m in kept}, {"A", "B"},
                         "a title collision must not drop a meeting")
        self.assertTrue(any("TITLE COLLISION" in f["reason"] for f in flags))

    def test_real_duplicate_still_collapses(self):
        shared = [f"let us walk through the contract item {i} now"
                  for i in range(12)]
        a = self._cap("A", [("Chris Vale", 10.0 + i * 60.0, t)
                            for i, t in enumerate(shared)])
        b = self._cap("B", [("Chris Vale", i * 60.0, t)
                            for i, t in enumerate(shared)])
        kept, flags = wi.dedupe_captures([a, b], strict=True)
        self.assertEqual(len(kept), 1, "a true duplicate must still collapse")
        self.assertFalse(any("TITLE COLLISION" in f["reason"] for f in flags))


class TitleCollisionEvidenceTests(unittest.TestCase):
    """Zero agreeing grams is only distinctness evidence if grams EXIST.

    A capture too short to produce any n-gram (a one-line fragment) scores zero
    agreeing grams for want of evidence, not because its speech differs. Reading
    that as "different meeting" would promote every fragment into its own page.
    """

    def test_fragment_capture_is_not_promoted_to_its_own_meeting(self):
        a = wi.NormalizedMeeting("fireflies", "A", "Weekly", "2026-10-13", 35,
                                 [], ["Sam Rivera"], [("Sam Rivera", 0.0, "one")],
                                 "", {})
        b = wi.NormalizedMeeting("fireflies", "B", "Weekly", "2026-10-13", 35,
                                 [], ["Sam Rivera"], [("Sam Rivera", 0.0, "two")],
                                 "", {})
        kept, flags = wi.dedupe_captures([a, b], strict=True)
        self.assertEqual(len(kept), 1,
                         "a gramless fragment must not become its own meeting")
        self.assertFalse(any("TITLE COLLISION" in f["reason"] for f in flags))

if __name__ == "__main__":
    unittest.main()
