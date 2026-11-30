#!/usr/bin/env python3
"""The accepted-violation baseline for `wiki_check` over the live wiki.

A live-wiki test that asserts zero violations goes red the first time a real
corpus outgrows a rule (a page over the 2,000-word budget, a thin-Signals
page), and then stays red on every commit. A check that is always red is not a
signal, and it hides real regressions inside the noise.

So the gate is now a ratchet, not a zero:

- a (page, rule) pair NOT in the baseline fails the build. New drift is caught.
- a pair in the baseline that no longer violates ALSO fails, asking you to
  remove the line. The baseline can only shrink, so it cannot quietly rot.

Keyed on (page, rule), never the fix text: a word-budget message carries the
current word count and changes every time evidence lands on the page.

One asymmetry matters. `transcript-truncation` reads each source's mirror under
`wiki/raw/`, which is gitignored, so it finds violations on the owner's machine
and none in CI. Those rules are listed in RAW_DEPENDENT and are dropped from
the expected set when the mirror is absent, so the same baseline file is
correct in both places.

Regenerate after legitimately accepting new violations:
    python3 scripts/wiki_baseline.py --write
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wiki_check as wc

BASELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "tests", "wiki_baseline.txt")

# Rules whose input is the gitignored `wiki/raw/` mirror. Present locally,
# absent in CI, so they are expected only where the mirror actually is.
RAW_DEPENDENT = frozenset({"transcript-truncation"})


def raw_mirror_present(wiki):
    """True when the transcripts mirror holds actual transcripts.

    Checked per entry by `expected()`, not used to decide the whole set: a
    directory-level guess was wrong in exactly the case that matters. A clean
    checkout DOES have `wiki/raw/transcripts/`, because `.gitkeep` is tracked,
    and `os.scandir` counts dotfiles, so "non-empty directory" read as
    "mirror present" in CI and reported all truncation pairs as fixed.
    """
    d = os.path.join(wiki, "raw", "transcripts")
    if not os.path.isdir(d):
        return False
    with os.scandir(d) as it:
        return any(e.is_file() and not e.name.startswith(".") for e in it)


def origin_mirror(wiki, page):
    """The raw file a source page's `origin:` names, or None if it names none."""
    src = os.path.join(wiki, page + ".md")
    if not os.path.exists(src):
        return None
    with open(src, encoding="utf-8", errors="replace") as fh:
        head = fh.read(4096)           # frontmatter only; `fh.tell()` while
                                       # iterating raises OSError
    lines = head.split("\n")
    if lines and lines[0].strip() == "---":
        lines = lines[1:]
    for line in lines:
        if line.strip() == "---":
            break
        if line.startswith("origin:"):
            origin = line[len("origin:"):].strip()
            if not origin:
                return None
            if origin.startswith("wiki/"):
                origin = origin[len("wiki/"):]
            return os.path.join(wiki, origin)
    return None


def load(path=BASELINE):
    """The accepted set as {(page, rule)}; blank lines and `#` comments skipped."""
    out = set()
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            page, _, rule = line.rpartition(" | ")
            out.add((page.strip(), rule.strip()))
    return out


def expected(wiki, path=BASELINE):
    """The baseline, minus rules whose input is not available here."""
    base = load(path)
    out = set()
    for page, rule in base:
        if rule in RAW_DEPENDENT:
            # Per PAGE, not per directory: only expect the violation where that
            # source's own mirror is actually on disk. Exact, and it handles a
            # partial mirror, which a directory-level guess cannot.
            mirror = origin_mirror(wiki, page)
            if mirror is None or not os.path.exists(mirror):
                continue
        out.add((page, rule))
    return out


def actual(wiki):
    violations, _checked, found = wc.run(wiki)
    if not found:
        raise SystemExit("tag registry not found under %s" % wiki)
    return {(v.page, v.rule) for v in violations}


def write(wiki, path=BASELINE, force=False):
    """Regenerate the baseline from the live wiki.

    Refuses without the raw mirror. Regenerating in a bare checkout or in CI
    would drop all `transcript-truncation` pairs, and the result still looks
    like a clean, passing baseline on that machine: the hole only shows up as
    new violations for whoever next runs it where the mirror exists. That is
    silent corruption committed by a single flag, so it takes --force.
    """
    if not raw_mirror_present(wiki) and not force:
        raise SystemExit(
            "refusing to regenerate: no raw mirror under %s.\n"
            "Every %s pair would be dropped and the file would still look clean here.\n"
            "Run this on a machine that has wiki/raw/, or pass --force if you mean it."
            % (os.path.join(wiki, "raw", "transcripts"), "/".join(sorted(RAW_DEPENDENT))))
    pairs = sorted(actual(wiki))
    by_rule = {}
    for p, r in pairs:
        by_rule.setdefault(r, []).append(p)
    lines = [
        "# Accepted `wiki_check` violations over the live wiki.",
        "# Format: <page> | <rule>. See scripts/wiki_baseline.py for why this exists.",
        "#",
        "# This file may only SHRINK. A new pair fails the build; a pair that stops",
        "# violating also fails, so fixing something means deleting its line here.",
        "#",
    ]
    for rule in sorted(by_rule):
        lines.append("# %s: %d" % (rule, len(by_rule[rule])))
    lines.append("")
    lines += ["%s | %s" % (p, r) for p, r in pairs]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return pairs, by_rule


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true",
                    help="regenerate the baseline from the live wiki")
    ap.add_argument("--force", action="store_true",
                    help="allow --write without the raw mirror (drops raw-dependent pairs)")
    args = ap.parse_args(argv[1:])
    wiki = wc.DEFAULT_WIKI
    if args.write:
        pairs, by_rule = write(wiki, force=args.force)
        print("wrote %s with %d pair(s)" % (BASELINE, len(pairs)))
        for rule in sorted(by_rule):
            print("  %-26s %d" % (rule, len(by_rule[rule])))
        if not raw_mirror_present(wiki):
            print("\nFORCED without a raw mirror: %s pairs are NOT in this file."
                  % "/".join(sorted(RAW_DEPENDENT)))
            print("CI and a machine with wiki/raw/ will now disagree. Regenerate there.")
        return 0
    exp, act = expected(wiki), actual(wiki)
    new, fixed = sorted(act - exp), sorted(exp - act)
    print("baseline %d, live %d, new %d, fixed-but-listed %d"
          % (len(exp), len(act), len(new), len(fixed)))
    for p, r in new:
        print("  NEW   %s | %s" % (p, r))
    for p, r in fixed:
        print("  FIXED %s | %s" % (p, r))
    return 1 if (new or fixed) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
