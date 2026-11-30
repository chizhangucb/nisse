# scripts/

Deterministic mechanics. Skills route judgment; scripts do mechanics. If a step needs no model, it belongs here as plain code.

- Tests live in `scripts/tests/`.
- Git guards live in `scripts/guards/`, with their own README.
- A script survives only while something calls it. Nothing here runs behind a session.

What ships:

- `wiki_check.py`: the one mechanical enforcement point for `wiki/AGENTS.md`. Prints `<page> | <rule> | <fix>` per violation, exits non-zero when the wiki is dirty. Run it on any wiki root: `python3 scripts/wiki_check.py wiki`.
- `wiki_ledger.py`: the only sanctioned writer for `wiki/metadata/*.jsonl`. Append-only, one whole line under an flock. Hand-editing those files breaks the append contract.
- `wiki_ingest.py`: mechanical half of ingest. Acquires meetings, mirrors them to `raw/`, scaffolds the source page, writes the index and log lines. Judgment calls come back as NEEDS-JUDGMENT lines for the skill.
- `wiki_distill_apply.py`: applies a distill plan's evidence bullets to their pages and stamps `distilled:`.
- `evidence_archive.py`: rotates folded evidence off a living page into `wiki/archive/<same-subpath>.md`, leaving a dated pointer. Runs right after a distill pass that pushed a page over budget, or at triage.
- `contacts.py`: the contact store in `wiki/registry/` (`people.json` plus `not_names.jsonl`, ADR-0003). `resolve <name>` is proper-noun resolution for people; `validate` is the schema, alias, affiliation-join, and Rule 7 keyword guard. The scripted writer for those files; hand edits are fine, `validate` checks them.
- `wiki_baseline.py`: the accepted-violation ratchet for `wiki_check.py` over the live wiki (`scripts/tests/wiki_baseline.txt`). A new (page, rule) pair fails the suite, and so does a listed pair that stopped violating, so the file only shrinks. `--write` regenerates it.
- `wiki_signals_lens_gap.py`: finds source pages whose `confidential:` lens no `# Signals` target can route, so distill would never reach that material. An upper bound for a reader, not a verdict.
- `transcript_quality_score.py`: deterministic garble detector for meeting captures (no model, no cost); checks ingest and verifies re-transcriptions.
- `wiki_retranscribe.py`: AssemblyAI re-transcription engine (local audio in, verbatim `_asr.md` mirror out, verify-or-abort, cost cap), driven by `/wiki-retranscribe`. Needs `ASSEMBLYAI_API_KEY`.

`scripts/guards/` holds the two git guards: the pre-push secret and `CONFIDENTIAL` scan with its installer, and the destructive-git PreToolUse hook. See `scripts/guards/README.md` for what each blocks and how to install them.

Each script states what it reads and writes at the top of the file.
