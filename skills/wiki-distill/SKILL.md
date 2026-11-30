---
name: wiki-distill
description: Distill ingested sources into wiki knowledge - mine undistilled source pages into append-only evidence across entity, concept, and synthesis pages, batch-native, written without waiting and reported after. Use whenever the owner says distill, distill the pending sources, process the queue, extract the evidence, or update the entities from recent meetings, or names specific sources to distill. Also the follow-up step after wiki-ingest lands sources. Works on one source or the whole pending queue in a single pass. Not for landing new sources (wiki-ingest), not for promoting evidence into current truth or health checks (wiki-triage), not for answering questions from the wiki.
---

Batch-native extraction pass: **queue → read → draft → write → report**; one package covers the whole batch. Distill writes without waiting for the owner: evidence is append-only and sourced, and `# Current truth` moves only at triage, with the owner.

Read `wiki/AGENTS.md` and `references/distill-rules.md` first, in full. Precedence: schema > skill rules > this file.

## Is / is not

| Yes | No |
|-----|-----|
| Insert `# Evidence` bullets in date order, pipe format, each with source and trust class | Rewriting or deleting existing bullets, or touching `raw/` |
| Create missing entity/concept pages with `subtype:` set and inbound links | Touching `# Current truth` or `## Open decisions`, even when new evidence obviously changes them (wiki-triage) |
| Route lens-matching and could-go-either-way bullets to `confidential/` pages | Landing new sources (wiki-ingest) |
| Open a `> [!question] Open` block per contradiction, no silent winner | Answering questions from the wiki |

## The pass

1. **Build the queue:** scan `wiki/sources/` for empty `distilled:`. The owner names sources, or "pending" means all; a single source is a batch of one. Confirm scope if ambiguous.
2. **Read each source fully.** `# Signals` is the primary input; go back to the raw file when signals are thin or ambiguous.
3. **Draft the package:** one for the whole batch (contents table in `references/distill-rules.md`), cross-source dedup, proper nouns per `wiki/AGENTS.md`.
4. **Write.** Route mechanical writes to the script, never hand-edit what the package already decided:
   - **Existing pages:** build one JSON package and run `python3 scripts/wiki_distill_apply.py <package.json> --write`: it inserts Evidence bullets in date order, fills each `# Distilled`, stamps `distilled:` to today, mints new tags into `wiki/registry/tags.md`, and logs the pass. Dry-run first (omit `--write`), read the diff.
   - **New pages:** hand-author the page (subtype, wording, inbound links are judgment the script skips) and register it in `wiki/registry/pages_index.md`; a new org page lists its people in `people:`.
   - **Either way:** run `python3 scripts/wiki_check.py` after the apply and fix what it flags.
5. **Report the diff to the owner afterwards:** sources distilled, pages created/updated, contradictions opened, anything routed to `confidential/` (named to the owner only).
