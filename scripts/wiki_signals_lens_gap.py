#!/usr/bin/env python3
"""Find source pages whose Rule 7 callout claims a lens that `# Signals` cannot route.

A source page declares its lenses in frontmatter (`confidential: [personnel, ...]`),
set at ingest from the Rule 7 callout. Distill reads `# Signals` and nothing
else, so a declared lens with no Signals target on a page carrying that lens is
material no distill pass can reach, however correct the callout is.

The founding case: a callout said `personnel` covers a statement about someone
relocating, and the statement sat in `# Unresolved Points`, outside Signals.
In a real corpus about half the sources that declare a lens routed nothing
carrying it.

A hit is an upper bound, not a verdict. Two false positives it cannot tell apart
from a real gap, both needing a reader:

- A lens is credited only to a target page that declares it, so a personnel claim
  parked on `confidential/deal_terms` (which declares `legal` only) reads
  as a gap. The fix there may be widening that page's lenses, not new bullets.
- A lens can be legitimate page-level caution, marking a page as carrying
  personnel-adjacent conduct with no single claim worth its own bullet.

Run: python3 -I scripts/wiki_signals_lens_gap.py [FROM] [TO]
"""
import glob
import os
import re
import sys

# `confidential:` is written inline in this wiki (`[personnel, finance]`).
# A block-style-only regex matches nothing and the scan reports a clean zero,
# which is how this check once returned a false zero. Both forms parse.
_LENS_KEY = re.compile(r"^confidential:[ \t]*(.*)$", re.M)
_LENS_BLOCK = re.compile(r"\s*\n((?:\s*-\s*\w+\s*\n)+)")
_LENS_ITEM = re.compile(r"-\s*(\w+)")
_SIGNAL_TARGET = re.compile(r"\*\*\[\[([^\]]+)\]\]\*\*")

# Path-scoped rule files that live inside a layer but are not knowledge pages.
NOT_PAGES = ("AGENTS", "CLAUDE")


def lenses(text):
    """The `confidential:` lenses a page declares, inline or block form."""
    m = _LENS_KEY.search(text)
    if not m:
        return set()
    inline = m.group(1).strip()
    if inline.startswith("["):
        return {x.strip() for x in inline.strip("[]").split(",") if x.strip()}
    if inline:
        return set()
    block = _LENS_BLOCK.match(text[m.end():])
    return set(_LENS_ITEM.findall(block.group(1))) if block else set()


def section(text, name):
    """The body of a `# <name>` section, up to the next `# ` heading."""
    m = re.search(r"^# %s\s*$(.*?)(?=^# |\Z)" % re.escape(name), text, re.M | re.S)
    return m.group(1) if m else ""


def signal_targets(text):
    """The page names `# Signals` routes to, folder prefixes stripped.

    A Signals line is `- <targets> | Speaker (time): claim`, so the targets are
    everything before the first pipe. Reading the whole line would count links
    inside the claim text as targets.

    Do NOT key this on a bolded-wikilink pattern. Pages often write multiple
    targets as one bold span with bare inner links, `**[[a]], [[b]]**`, and
    that pattern sees only the first of them, so second-and-later targets go
    invisible and the page reads as unrouted.
    """
    out = set()
    for line in section(text, "Signals").splitlines():
        if not line.lstrip().startswith("-"):
            continue
        head = line.split(" | ", 1)[0]
        for raw in re.findall(r"\[\[([^\]\[|#]+)", head):
            out.add(raw.split("/")[-1].strip())
    return out


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def lens_owners(wiki):
    """Which lenses each living page declares, keyed by bare slug."""
    owners = {}
    for path in glob.glob(os.path.join(wiki, "*", "*.md")):
        slug = os.path.basename(path)[:-3]
        if slug in NOT_PAGES:
            continue
        owners[slug] = lenses(_read(path))
    return owners


def lens_owners_with_evidence(wiki):
    """Per lens: the confidential pages carrying it, and the sources each cites.

    Returns `(owners, cited)` where `owners[lens]` is a set of page slugs and
    `cited[page]` is the set of source slugs that page's Evidence already cites.
    """
    owners, cited = {}, {}
    for path in glob.glob(os.path.join(wiki, "confidential", "*.md")):
        slug = os.path.basename(path)[:-3]
        if slug in NOT_PAGES:
            continue
        text = _read(path)
        for lens in lenses(text):
            owners.setdefault(lens, set()).add(slug)
        seen = set()
        for bullet in re.findall(r"^- \d{4}-\d{2}-\d{2} \|.*$", text, re.M):
            seen |= set(_SOURCE_CITE.findall(bullet))
        cited[slug] = seen
    return owners, cited


_SOURCE_CITE = re.compile(r"\[\[(?:sources/)?(\d{4}-\d{2}-\d{2}_[a-z0-9_]+)\]\]")


def already_routed(slug, lens, owners, cited):
    """True when some page carrying `lens` already cites `slug` in its Evidence.

    This correction roughly halved the measured gap. A Signals
    target is ADVISORY: distill applies Rule 7 per bullet at write time, so it
    routes a people-specific to `confidential/team_changes` even when the Signals
    line points at an open entity page, or at a name that is not a page at all.
    So "no Signals target carries this lens" does not mean the material never
    arrived, and proposing Signals lines for material that already landed
    would produce DUPLICATE Evidence on the next pass.
    """
    return any(slug in cited.get(page, set()) for page in owners.get(lens, ()))


def scan(wiki, start="0000-00-00", end="9999-99-99"):
    """Sources in the date window whose declared lenses no Signals target carries.

    Returns `(declared_count, gaps)`, where a gap is
    `(slug, declared, unrouted, lens_bearing_targets)`.
    """
    page_lens = lens_owners(wiki)
    owners, cited = lens_owners_with_evidence(wiki)
    declared_count = 0
    gaps = []
    for path in sorted(glob.glob(os.path.join(wiki, "sources", "*.md"))):
        slug = os.path.basename(path)[:-3]
        if not (start <= slug[:10] <= end):
            continue
        text = _read(path)
        declared = lenses(text)
        if not declared:
            continue
        declared_count += 1
        targets = signal_targets(text)
        covered = set()
        for name in targets:
            covered |= page_lens.get(name, set())
        unrouted = {ln for ln in declared - covered
                    if not already_routed(slug, ln, owners, cited)}
        if unrouted:
            gaps.append((slug, sorted(declared), sorted(unrouted),
                         sorted(n for n in targets if page_lens.get(n))))
    return declared_count, gaps


def main(argv):
    wiki = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wiki")
    start = argv[1] if len(argv) > 1 else "0000-00-00"
    end = argv[2] if len(argv) > 2 else "9999-99-99"
    declared_count, gaps = scan(os.path.normpath(wiki), start, end)
    print("sources declaring a lens: %d" % declared_count)
    print("whose Signals route no page carrying a declared lens: %d" % len(gaps))
    print()
    for slug, declared, unrouted, bearing in gaps:
        print("- %s" % slug)
        print("    declared: %s | unrouted: %s | lens-bearing targets: %s"
              % (",".join(declared), ",".join(unrouted), ",".join(bearing) or "(none)"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
