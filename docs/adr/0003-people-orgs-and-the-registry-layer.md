---
status: accepted
date: 2026-11-30
---

# People, orgs, and a curated `wiki/registry/` layer

The question was whether people and companies should become two separate entity objects. They already are, in four places, and none of those places is joined to the others. The split is not missing; the join is. Following the join to where it should live moved a folder, changed a format, and renamed three files, which is why one ADR covers all of it. This mirrors the upstream repo's ADR-0003.

Where the split already lived:

- **`subtype:` on every entity page**: `person | org | product`.
- **Two name-resolution stores.** `wiki/metadata/name_registry.md` held orgs and products; people and not-name ASR artifacts lived in the contact store at the repo root, `contacts/`.
- **A contact schema that already models the relation**: every row carries `affiliation`, `role` and `wiki`.

Where the join failed:

- `affiliation` was free text, so it rarely resolved to an org page.
- `wiki` was often empty even when the person had a page, so pages were unreachable from their own row.
- `metadata/index.md` had one flat `## Entities` section, so `subtype:` could not be read without grepping frontmatter.
- Nothing pointed from an org to its people.

Two further facts decided where the join goes. The store has to be hand-editable, which `wiki/metadata/` forbids by its own rule that metadata JSONL is written only via `scripts/wiki_ledger.py`. And that folder already held two kinds of thing under one name: machine ledgers (`log.jsonl`, `sources.jsonl`) and curated vocabularies an agent writes prose into (`name_registry.md`, `tag_registry.md`, `index.md`). That ambiguity stops being survivable the moment a file in it is meant to be edited by hand.

The model:

```
wiki/registry/        curated, hand-editable, validated by a guard
  people.json         person identity, aliases, affiliation, role, wiki pointer
  orgs_products.md    companies and products, a Type column marks which
  tags.md             the controlled tag vocabulary
  pages_index.md      derived catalog of every page
  not_names.jsonl     ASR strings that are not names at all

wiki/metadata/        machine ledgers, append-only, script-only
  log.jsonl  sources.jsonl
```

- **One `entities/` folder stays, `subtype:` stays the discriminator.** Wikilinks are bare slugs resolved by name, so a folder split would carry no information `subtype:` does not.
- **The store is the person-to-org join.** `affiliation` takes an org page slug when one exists, `external` when the org is deliberately pageless, `internal` for the owner's own team, and stays empty when unknown. `wiki` is required for any person with a page. Org pages get the reciprocal, a `people:` frontmatter list, so the edge reads from either end.
- **The store holds identity, never facts.** Name, aliases, affiliation, role, the `wiki` pointer, provenance. What a person said, did, or is worth belongs on their entity page.
- **The folder boundary is the rule.** Everything in `registry/` may be hand-edited and a guard validates it. Everything in `metadata/` is appended by a script and never touched by hand.
- **`people.json` replaces `contacts/contacts.jsonl`, pretty-printed.** One JSON object keyed by slug, two-space indent, slug-sorted: hand-editable, per-field git diffs, the slug as the key rather than a repeated field. `scripts/contacts.py` keeps the lock and stays the scripted write path. JSON, not YAML, because the repo is stdlib-only by design.
- **`orgs_products.md` gains a `Type` column** (`org | product`), mirroring `subtype:`.
- **`metadata/index.md` becomes `registry/pages_index.md` and groups Entities by subtype.** It keeps `index` in the name because it is derived: the pages are authoritative.
- **`registry/` gets a second writer, scoped.** `scripts/contacts.py` writes `people.json`; `wiki_ledger.py` keeps its monopoly on `metadata/`.

**Relation to ADR-0002.** That ADR records the page model. This one adds a layer beside it rather than revising it, and ADR-0002 carries a dated footnote pointing here.

## Considered options

- **Split into `entities/people/` and `entities/orgs/`.** Rejected. It moves every entity file and changes no capability: links are bare slugs, so the split is legible to a human browsing the tree and to nothing else.
- **Turn the contact store into entity pages.** Rejected. Every person would get two homes with no rule for which wins, and not-name artifacts are not people at all.
- **A `relations/` page type.** Rejected. No reader wants a page whose content is one edge, and Rule 2 already records a relation as an inbound link.
- **Leave the store at the repo root.** Rejected. One function in two directories is only explained by the order things landed.
- **Move it into `wiki/metadata/` unchanged.** Rejected. That folder is script-only and append-only; the store is neither.
- **Keep JSONL.** Rejected on editability: long single-line records are hard to edit by hand. Per-field diffs compensate for losing one-line-per-record diffs.
- **YAML.** Rejected. It would be the repo's first third-party dependency, and the `notes` field already serves the comments it would add.
- **Split orgs and products into two files.** Rejected. The file answers "I heard this, what is it?"; a column carries the type without forcing a call on every contested row.
- **Put `affiliation` on the entity page instead of the store.** Rejected. Person resolution already lives in the store; writing the relation twice recreates the divergence ADR-0002 collapsed.

## Consequences

- **Renames:** `contacts/contacts.jsonl` -> `wiki/registry/people.json`, `contacts/not_names.jsonl` -> `wiki/registry/not_names.jsonl`, `metadata/name_registry.md` -> `registry/orgs_products.md`, `metadata/tag_registry.md` -> `registry/tags.md`, `metadata/index.md` -> `registry/pages_index.md`. Historical prose in source pages stays as written (Rule 1).
- **ADR-0001 is amended, not superseded.** Its root layout loses `contacts/`; the repo-shape guard is updated in the same change.
- **The guard.** `scripts/contacts.py validate` runs from a test and enforces the schema and that every record carries its keys. It also warns on an `affiliation` that is neither empty, a sentinel, nor an org page slug, and on free text matching a Rule 7 keyword class, which is what keeps an open store safe to keep open.
- **`wiki_check.py` checks the catalog**: a living page with no `registry/pages_index.md` row is an `index-registered` violation.
- **wiki-distill gains one step** when it creates an org page: add the `people:` entries it already resolved to write the evidence.
- **What this does not fix.** It records that a founder founded their company; it does not stop the same claim being distilled onto both pages. Per-bullet dedup across a person and their org stays a distill judgment call.
