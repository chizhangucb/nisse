# Git guards

Two local git guards, both fail-closed, no daemon and no approval step.

1. **Push guard** -- a per-repo pre-push hook, installed only into repos whose
   origin is a public (or internal) GitHub remote. A push carrying a secret or a
   `CONFIDENTIAL` marker file is rejected.
2. **Destructive-git guard** -- a machine-wide PreToolUse hook that refuses four
   irreversible git commands before an agent runs them.

## Files

- `pre-push-secret-scan` -- the git pre-push hook, installed into a repo's own
  `.git/hooks/pre-push`. Over the pushed commit range it (1) runs `gitleaks` and
  rejects any secret, and (2) rejects any file named `CONFIDENTIAL` in the range,
  the marker `docs/confidentiality.md` puts on a folder that never leaves the
  machine. Both checks always enforce -- the hook lives only in repos others can
  read, so there is no per-push visibility probe and no network call on push.
  Fails closed: if `gitleaks` is not on PATH, the push is refused.
- `install_push_guard.py` -- reads each candidate repo's origin visibility via
  `gh` and installs the hook into that repo's own `.git/hooks/pre-push` when the
  remote is PUBLIC or INTERNAL, removing our managed copy when it is PRIVATE. Only
  ever touches hooks carrying the `managed-by: nisse-push-guard` marker;
  idempotent; a hand-written foreign hook is left untouched and reported. Re-run
  after cloning a repo or when a repo's visibility flips (a public->private flip
  removes the hook).
- `block-dangerous-git.sh` -- the destructive-git PreToolUse hook. Reads the Bash
  tool call as JSON on stdin and exits 2 (blocking) for `git reset --hard`,
  `git clean -f`, a `git branch -D` of a branch **not** yet in `origin/main`, or a
  force-push that could hit `main`. Plain push and every other command pass.
  Notes:
  - A force-push must name a concrete feature branch (`git push --force origin
    <branch>`); a bare or branchless force-push (`git push --force`, `git push -f
    origin`, `git push --force origin HEAD`) is refused, since it pushes the
    current branch and the command string cannot tell whether that is main.
  - A `git branch -D` is allowed once the branch is fully contained in
    `origin/main` (true, rebase, or squash merge, detected via ancestry, `git
    cherry`, and a combined patch-id match), so post-merge cleanup works; it stays
    blocked while the branch has commits absent from `origin/main`. The squash
    proof searches `origin/main` back to the branch's merge-base, bounded by
    wall-clock time rather than a commit count, so how long ago the branch
    merged does not decide whether its work can be proven shipped. That scan and
    the fetch below share one bound, ten seconds each, and a delete off a stale
    ref can spend the scan, the fetch, then a re-scan in turn, so the hook can
    hold a tool call up to about half a minute before it answers. A stale
    `origin/main` is not your problem to remember: on a miss the guard fetches
    `origin main` once (no credential prompts) and re-checks in full (a squash
    merge is the newest commit, so the re-scan finds it at once), so deleting a
    branch straight after its PR squash-merged works without a pull first. Fail-safe: if merge status cannot
    be proven (not a repo, no `origin/main`, unknown branch, fetch failed, scan
    out of time), it blocks. The verdict always comes from the merge check, never
    from the fetch succeeding, so a branch the remote never saw stays blocked. On
    refusal the message names all three containment proofs that failed (no
    ancestor, no commit twin, no squash twin), notes that a branch reimplemented
    from scratch rather than rebased fails all three legitimately, and gives the
    `git diff --shortstat <merge-base>..<branch>` to see what it carries. A scan
    that ran out of time refuses in its own words instead: containment is unproven,
    not disproven, so it never claims the branch has unshipped work. Either refusal
    ends with the safe-delete route: squash the branch to its one net
    diff, rebase that onto `origin/main` so shipped work drops as empty, unset its
    upstream so the delete is measured against main and not against the branch's
    own pushed ref, then let `git branch -d` re-verify. The route keeps the
    containment check instead of bypassing it -- git refuses while real work is
    left -- so the operator never needs the force flag the guard just refused.
    The squash, the rebase and the delete are one `&&` chain: between the reset
    and the commit the branch sits at its merge-base, trivially contained, so a
    failed step has to stop the route before the delete can read that state as
    proof.
  - Before matching, the command has these removed so a trigger phrase written
    *about* a guarded command is not read *as* one: heredoc bodies (`<<EOF ...
    EOF`, e.g. a `gh --body "$(cat <<'EOF' ... EOF)"` passed inline), fenced
    ```` ```...``` ```` blocks, quoted `"..."`/`'...'` text, and single-backtick
    `` `...` `` spans. Shell redirections (`2>&1`, `>log`) are ignored when
    reading branch/refspec names, so a redirection is not mistaken for a branch.
    What is **not** stripped: a guarded command typed plainly on the command line
    (matched). A heredoc body piped to a shell (`sh <<EOF ... EOF`) *is* stripped
    and so **not** matched -- a deliberate gap, since the guard is an accident
    net, not a security boundary. A heredoc with no closing delimiter, or a fence
    with no closing ```` ``` ````, strips nothing, so a real trigger after it is
    still matched (fail-closed).

  Wire it machine-wide from `~/.claude/settings.json` (`PreToolUse`, matcher
  `Bash`), pointing at this file (directly, or via a symlink under
  `~/.claude/hooks/`) so there is one tracked source of truth. Keep the primary
  checkout on `main` (sessions use their own worktrees) so the symlink resolves
  to the merged version.

## Install / refresh

    brew install gitleaks                                  # one-time; the hook needs it
    python3 scripts/guards/install_push_guard.py            # install into this repo
    python3 scripts/guards/install_push_guard.py --dry-run  # show, do nothing
    python3 scripts/guards/install_push_guard.py <path> ... # target other repos

With no path, this repo is used. Re-run after cloning (the hook is per-repo, not
inherited) or when a repo's visibility flips: a public->private flip removes the
hook, a private->public flip installs it.

## Bypass

Push guard: git's own escape hatch, `git push --no-verify`, skips all pre-push
hooks. For a single false positive prefer gitleaks' own `.gitleaksignore` or an
inline `gitleaks:allow` comment.

Destructive-git guard: remove or edit the `PreToolUse` block in
`~/.claude/settings.json`, or run the intended command outside an agent session.

## Tests

    python3 -m pytest scripts/tests/test_push_guard.py scripts/tests/test_dangerous_git.py
