# Orgs and Products

Canonical spellings for non-person proper nouns that transcription mangles: companies and their products. One row per resolved name. The `Type` column says which kind, mirroring `subtype: org | product` on entity pages; a contested row gets `org` plus a note, never a confident guess.

People are not here. A person's identity and mishearings live in `wiki/registry/people.json`, and the anti-registry (things that look like names and are not) is `wiki/registry/not_names.jsonl`; both are read with `python3 scripts/contacts.py resolve <name>`. Proper-noun resolution order is in `wiki/AGENTS.md`.

**Resolved once, applies everywhere.** Ingest and distill check here and the contact store before flagging a name; a variant already resolved is not a gap.

| Canonical | Type | Variants | Status | Source |
|---|---|---|---|---|
| Acme DevTools | org | (example) "Acne Dev Tools" | confirmed | 2026-01-05 weekly sync, slide title |
