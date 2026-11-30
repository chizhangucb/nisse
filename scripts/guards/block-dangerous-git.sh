#!/usr/bin/env bash
# managed-by: nisse-git-guard
#
# Destructive-git guard. A PreToolUse hook on the Bash
# tool that refuses four irreversible git commands and passes everything else:
#   1. git reset --hard    -- discards uncommitted work
#   2. git clean -f        -- deletes untracked files
#   3. git branch -D       -- but only of a branch not yet in origin/main
#                            (a stale origin/main is refetched; the squash-merge
#                            proof searches main back to the merge-base under a
#                            wall-clock bound, so a branch merged long ago is
#                            still provable, see scan_for_squash_twin; the refusal
#                            names all three failed proofs, see refuse_branch_delete,
#                            or says the scan ran out of time and containment is
#                            unproven, see refuse_branch_delete_unproven; either
#                            refusal names the containment-preserving delete route,
#                            see safe_delete_route)
#   4. force-push to main  -- rewrites shared history
# Wired machine-wide from ~/.claude/settings.json (PreToolUse, matcher "Bash").
# Reads the tool call as JSON on stdin; exit 2 blocks with a reason, exit 0
# allows. Adapted from Matt Pocock's git-guardrails hook; the matching is ours.
#
# Two guard-wide choices: matching runs against the command with heredoc bodies
# (<<EOF ... EOF), fenced ```...``` blocks, quoted "...", '...' and backtick
# `...` text removed (so a phrase inside an echo, commit message, markdown code
# span/fence, or heredoc body -- e.g. a gh --body passed inline as a heredoc -- is
# not read as the command), and patterns
# avoid \b (unreliable in BSD/macOS grep) and
# stop at && | ; so a flag in one chained command cannot pair with a target in
# another. This is an accident net, not a security boundary.

set -euo pipefail
set -f  # we word-split command tokens on purpose below; no filename globbing

input=$(cat)

# The command, from the tool-call JSON. jq if present, else a sed fallback so a
# missing jq never lets a command through unchecked.
if command -v jq >/dev/null 2>&1; then
  cmd=$(printf '%s' "$input" | jq -r '.tool_input.command // empty')
else
  cmd=$(printf '%s' "$input" \
    | sed -n 's/.*"command"[[:space:]]*:[[:space:]]*"\(.*\)".*/\1/p')
fi
[ -z "$cmd" ] && exit 0

# What we match on: heredoc bodies removed first (a trigger phrase in a gh/commit
# body passed inline as --body "$(cat <<'EOF' ... EOF)"), then fenced
# ```code``` blocks, then escaped quotes, quoted regions, and single-
# backtick spans. A heredoc body is neither quoted nor fenced: the
# opening double quote of --body has no partner until end of command, so the
# paired-quote strip never removes it, and the single-quote rule then lifts a
# quoted placeholder out of the prose so a documentation line parses as a real
# command. Heredoc body = data, so we strip it. The one case where a heredoc body
# is really executed is a heredoc fed to a shell (sh <<EOF ... EOF); we still
# strip it, and accept the gap: this guard is an accident net, not a security
# boundary, and someone piping a live guarded command through a heredoc is not the
# accident it exists to catch. Both the heredoc and the fence strips are non-
# greedy and newline-aware, so one body is consumed while an unterminated
# heredoc/fence leaves the rest of the command intact (a real trigger after it is
# still matched -- fail-closed). The heredoc strip only removes a body that has a
# matching closing delimiter line; a lone <<EOF with no close strips nothing.
# Done with perl when present; without it neither is stripped, which only over-
# blocks (fail-safe), never under-blocks.
scan=$cmd
if command -v perl >/dev/null 2>&1; then
  # One perl pass, two substitutions in order: heredoc bodies then fences
  #. Order matters -- a fence inside a heredoc body is already gone.
  scan=$(printf '%s' "$scan" | perl -0777 -pe '
    s/<<[-~]?[ \t]*\\?(["'"'"']?)(\w+)\1.*?\n[ \t]*\2(?![A-Za-z0-9_])/ /gs;
    s/```.*?```//gs;')
fi
scan=$(printf '%s' "$scan" \
  | sed -e 's/\\"//g' -e 's/"[^"]*"//g' -e "s/'[^']*'//g" -e 's/`[^`]*`//g')

block() {
  echo "git-guard: blocked: $1" >&2
  exit 2
}

# How long the guard waits on one bounded step, in seconds. The fetch and the
# squash-twin scan both spend at most this: the hook blocks a tool call
# while it runs, so nothing it does takes longer than an operator will sit for.
# Env-overridable so a test can shorten it; the default is the promise.
GUARD_TIMEOUT_SECONDS="${GUARD_TIMEOUT_SECONDS:-10}"

# The answers a containment check gives, as exit codes. The caller names a
# different refusal for CONTAINED vs NOT_CONTAINED vs OUT_OF_TIME. OUT_OF_TIME is
# "unproven", not "disproven": it is no evidence the branch carries unshipped work.
CONTAINED=0
NOT_CONTAINED=1
OUT_OF_TIME=2

# Run "$@" but give up after $1 wall-clock seconds, so a hung or prompting remote
# cannot stall the tool call this hook blocks on. The child runs in its own
# process group (set -m) and the timeout kills the group, not just the leader:
# git delegates to ssh or git-remote-https, and killing only git would leave the
# child that is actually hanging behind. Returns the child's own exit code, or
# 124 (the timeout convention) when the deadline killed it -- a caller that must
# tell "timed out" from "the command answered non-zero" reads that code.
run_bounded() {
  local limit="$1" pid deadline
  shift
  deadline=$(( $(date +%s) + limit ))
  set -m
  "$@" >/dev/null 2>&1 &
  pid=$!
  set +m
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$(date +%s)" -ge "$deadline" ]; then
      kill -9 -"$pid" 2>/dev/null || kill -9 "$pid" 2>/dev/null || :
      wait "$pid" 2>/dev/null || :
      return 124
    fi
    sleep 0.1
  done
  wait "$pid"
}

# Refresh refs/remotes/origin/main, at most once per hook run. A branch is
# usually deleted right after its PR merged, when the local remote-tracking ref
# is one commit behind the squash that merged it; without this the guard would
# refuse a genuinely merged branch and the caller would have to know to fetch
# first. Best effort: a failed or timed-out fetch just leaves the stale ref, and
# the merge check below still has to pass.
_fetched_origin_main=0
refresh_origin_main() {
  # Non-zero here means "no fresher ref than the caller already saw", whether
  # because the fetch failed or because this run already did it. Either way the
  # caller must fall back to the merge check, so one return code covers both.
  [ "$_fetched_origin_main" = 1 ] && return 1
  _fetched_origin_main=1
  GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=true SSH_ASKPASS=true \
    run_bounded "$GUARD_TIMEOUT_SECONDS" git fetch --quiet --no-tags origin main
}

# Search origin/main back to merge-base $2 for a commit whose patch-id equals $1
# (the branch's combined diff): the squash-merge proof. Bounded by elapsed time,
# not a commit count -- a count silently stops proving containment for a
# branch merged far enough back, since the window, not the branch, moved. The
# walk runs as one bounded job (git log | patch-id | grep -q) so grep exits on
# the first match and the whole pipeline dies with it; run_bounded kills the
# process group on the deadline so git log and git patch-id both go. No pipefail:
# without it the pipeline's status is grep's, so an upstream SIGPIPE on an early
# match does not read as failure. Returns CONTAINED / NOT_CONTAINED / OUT_OF_TIME.
scan_for_squash_twin() {
  # rc=0 then "|| rc=$?" so the non-zero return (the normal not-found/timeout
  # case) is captured without tripping set -e, whatever context the caller is in.
  local mb="$1" want="$2" rc=0
  run_bounded "$GUARD_TIMEOUT_SECONDS" sh -c \
    'git log -p --no-merges "$1..origin/main" 2>/dev/null | git patch-id 2>/dev/null | grep -q "^$2"' \
    sh "$mb" "$want" || rc=$?
  case "$rc" in
    0) return "$CONTAINED" ;;
    124) return "$OUT_OF_TIME" ;;
    *) return "$NOT_CONTAINED" ;;
  esac
}

# CONTAINED if branch $1 is fully in origin/main as it stands right now: true/ff
# merge (tip is an ancestor), rebase merge (git cherry finds a patch-id twin for
# every commit), or squash merge (the branch's combined diff has a patch-id twin
# somewhere in main since the merge-base). The two cheap proofs run first, so a
# branch either one covers never pays for the scan. Returns OUT_OF_TIME when the
# squash scan could not answer in its budget, so the caller says containment is
# unproven, not disproven. Fail-safe: any error or missing ref returns NOT_CONTAINED.
branch_contained_in_main() {
  local b="$1" mb want cherry
  git merge-base --is-ancestor "$b" origin/main 2>/dev/null && return "$CONTAINED"
  cherry=$(git cherry origin/main "$b" 2>/dev/null) || return "$NOT_CONTAINED"
  printf '%s' "$cherry" | grep -q '^+' || return "$CONTAINED"
  mb=$(git merge-base origin/main "$b" 2>/dev/null) || return "$NOT_CONTAINED"
  want=$(git diff "$mb" "$b" 2>/dev/null | git patch-id 2>/dev/null | cut -d' ' -f1)
  [ -n "$want" ] || return "$NOT_CONTAINED"
  scan_for_squash_twin "$mb" "$want"
}

# CONTAINED if branch $1 is fully in origin/main. On a miss, refresh origin/main
# once and re-check in full, so a stale remote-tracking ref never reads as
# unmerged work. The re-check re-runs the scan too: a squash merge lands as the
# newest commit on main, so once the fetch brings it in, the re-scan matches it
# almost at once (git log emits newest first), which the cheap proofs alone never
# could. The cost is that a stale ref can spend the first scan, the fetch, and the
# re-scan in turn: up to three bounded steps, see GUARD_TIMEOUT_SECONDS.
branch_merged_into_main() {
  # rc=0 then "|| rc=$?" captures a non-zero return without tripping set -e,
  # whatever context the caller is in, so the verdict never leaks out as an exit.
  local rc=0
  branch_contained_in_main "$1" || rc=$?
  [ "$rc" = "$CONTAINED" ] && return "$CONTAINED"
  refresh_origin_main || return "$rc"
  rc=0
  branch_contained_in_main "$1" || rc=$?
  return "$rc"
}

# The containment-preserving way to finish a delete the guard refused (the
# route, extended to two shapes it once dead-ended on): squash the branch down to
# the single net diff it carries, rebase that onto origin/main so a diff already
# in main drops as empty, then let git's own safe delete (git branch -d)
# re-verify. That re-runs the check rather than overriding it -- git refuses if
# the branch still carries real work, so a wrong call is caught instead of
# skipped, and the operator who has confirmed the work shipped never has to reach
# for the force-delete. Three details, each answering a way the route used to
# leave the operator stuck:
#   - Squash to the net diff before rebasing. Replaying the branch's own commits
#     conflicts on the canonical squash shape, a later commit revising an earlier
#     one's lines: the earlier commit re-adds lines main already carries revised,
#     and the operator dead-ends at a conflict with nothing to do but abort
#    . The net diff is what shipped, so the net diff is what gets replayed,
#     and it drops as empty. A conflict then means what the message says it means:
#     the net diff itself is not contained.
#   - Unset the upstream before deleting. git branch -d measures a branch against
#     its upstream (origin/<b>) when one is set, not against HEAD, so a pushed
#     branch was refused although its work is in main -- and a branch that
#     went through a PR is a pushed branch. Unsetting puts the check back on main,
#     the ref containment was proven against. The branch is on its way out anyway,
#     and if the delete does refuse, the setting is one git branch
#     --set-upstream-to away.
#   - Rebase onto origin/main, not local main, so a stale local main cannot make
#     the safe delete refuse a branch that did ship. The first line brings local
#     main up to origin/main too, since that is the branch the delete runs from.
# What the operator is left with if the delete refuses after all: a branch holding
# the same content under one commit instead of its own, its upstream gone, and
# every original tip still in its reflog (and in origin/<b> if it was pushed). The
# route flattens history, never content.
# Why the reset, the commit, the rebase and the delete are one && chain rather
# than a line each: between the reset and the commit the branch sits at the
# merge-base, which is trivially contained in main, so a delete reached from that
# state deletes a branch whose work is in no ref at all -- and deleting the branch
# takes its reflog with it. The commit is the step that can fail in a stock
# checkout (a pre-commit hook, an unset user.email, a signing key that is not
# there), so the delete has to be unreachable when it does. Chained, a failure
# stops the route where it happened and git reset --soft <branch>@{1} puts the
# branch back. The unset is on its own line instead: it errors on a branch that
# was never pushed, and nothing after it depends on it.
# The chain is paid for in width: 188 characters on a short branch name, 298 on
# one of this repo's agent/issue-N-slug branches, so it wraps and the refusal
# renders as 23 or 26 rows of an 80-column terminal though it is 19 lines. Do not
# split it back apart to fix that -- it has been split once already and rejoined
#: the same characters wrap to the same rows however they are broken up,
# so a split buys no rows, takes the refusal to 21 lines and past the 20-line
# bound the tests hold, and leaves a line that hangs the shell if it is copied
# alone. The reason line scrolling on a narrow terminal is the cheaper loss.
# No inline comments on the command lines: zsh does not treat a trailing # as a
# comment when a line is pasted, so it would become arguments.
safe_delete_route() {
  local b="$1"
  printf '%s' "  Once you have confirmed the work shipped, delete it without a force flag:
  unset its upstream so git measures it against main and not its own pushed ref,
  squash the branch to its one net diff, rebase that onto origin/main so shipped
  work drops as empty, then let git's own safe delete re-verify containment (it
  refuses if real work is left, so the check is kept, not bypassed; a conflict
  means the net diff is not contained, so inspect after git rebase --abort). The
  last line is one chain so a step that fails stops before the delete:
    git switch main && git rebase origin/main
    git branch --unset-upstream $b 2>/dev/null
    git switch $b && git reset --soft \$(git merge-base origin/main HEAD) && git commit -qm squashed --allow-empty && git rebase origin/main && git switch main && git branch -d $b"
}

# Block a force branch-delete that failed containment, naming all three proofs
# that failed and how to decide by hand. All three fail together for a branch
# whose work was reimplemented from scratch (a different diff) rather than
# rebased, which is safe to delete but which the guard cannot recognise; the
# git diff --shortstat between the merge-base and the branch shows what the
# branch actually carries so the operator can confirm before deleting, and the
# safe-delete route (see safe_delete_route) then finishes the job with the check
# kept: if the diff really is a different one still absent from main, git's safe
# delete refuses and the operator learns that before force-deleting.
refuse_branch_delete() {
  local b="$1" mb
  mb=$(git merge-base origin/main "$b" 2>/dev/null || true)
  block "git branch -D: '$b' has commits not in origin/main; refusing.
  All three containment proofs failed: no ancestor (its tip is not in main), no
  commit twin (git cherry finds unmatched commits), no squash twin (its combined
  diff has no patch-id match anywhere in main since the merge-base).
  A branch reimplemented from scratch rather than rebased fails all three
  legitimately: its work shipped as a different diff, so this refusal is expected,
  not a bug.
  To see what the branch actually contains:
    git diff --shortstat ${mb:-<merge-base>}..$b
$(safe_delete_route "$b")"
}

# Block a force branch-delete whose squash-twin scan ran out of time.
# Unproven is not disproven: claiming the branch has unshipped commits here would
# be a guess, and the wrong one for a branch that did ship. So this refusal says
# only that containment could not be proven, and hands over the search by hand.
refuse_branch_delete_unproven() {
  local b="$1" mb
  mb=$(git merge-base origin/main "$b" 2>/dev/null || true)
  block "git branch -D: could not prove '$b' is in origin/main; refusing.
  The squash-twin scan ran out of time after ${GUARD_TIMEOUT_SECONDS}s, so
  containment is unproven, not disproven: this says nothing about whether the
  branch shipped. The other two proofs did fail: no ancestor, no commit twin.
  To finish the search by hand:
    git log -p --no-merges ${mb:-<merge-base>}..origin/main | git patch-id
    git diff ${mb:-<merge-base>}..$b | git patch-id
$(safe_delete_route "$b")"
}

# 1) git reset --hard
if printf '%s' "$scan" \
    | grep -qE 'git[[:space:]]+reset[[:space:]][^&|;]*--hard([^[:alnum:]]|$)'; then
  block "git reset --hard destroys uncommitted work"
fi

# 2) git clean with a force flag (-f, -fd, --force, ...) at a token start, so a
# pathspec like "build-f" does not trip it.
if printf '%s' "$scan" \
    | grep -qE 'git[[:space:]]+clean([[:space:]][^&|;]*)?[[:space:]](-[[:alnum:]]*f|--force)'; then
  block "git clean -f deletes untracked files"
fi

# 3) git branch force-delete (-D, or --delete --force). Allowed once every named
# branch is fully in origin/main (post-merge cleanup); blocked otherwise. Each
# "git branch ..." segment is checked, so a chained "a && b" cannot slip an
# unmerged delete past the first. The -D must be at a token start ("feature-D" is
# a name, not the flag). Fail-safe: unknown branch or no origin/main blocks.
branch_segs=$(printf '%s' "$scan" | grep -oE 'git[[:space:]]+branch[^&|;]*' || true)
if [ -n "$branch_segs" ]; then
  while IFS= read -r seg; do
    [ -n "$seg" ] || continue
    printf '%s' "$seg" \
      | grep -qE '([[:space:]]|^)-[[:alnum:]]*D([^[:alnum:]]|$)|--delete[^&|;]*--force|--force[^&|;]*--delete' \
      || continue  # not a force-delete (create/list/rename) -> skip
    branches=""
    for tok in $seg; do
      # skip the git/branch words, flags, and shell redirections (2>&1, >log)
      case "$tok" in git|branch) continue ;; -*) continue ;; *'>'*|*'<'*) continue ;; esac
      branches="$branches $tok"
    done
    [ -n "${branches// /}" ] \
      || block "git branch -D: no branch named to verify; refusing"
    git rev-parse --verify --quiet origin/main >/dev/null 2>&1 \
      || refresh_origin_main || :
    git rev-parse --verify --quiet origin/main >/dev/null 2>&1 \
      || block "git branch -D: cannot reach origin/main to verify merge; refusing"
    for b in $branches; do
      git rev-parse --verify --quiet "refs/heads/$b" >/dev/null 2>&1 \
        || block "git branch -D: unknown branch '$b'; refusing"
      merged_rc=$CONTAINED
      branch_merged_into_main "$b" || merged_rc=$?
      case "$merged_rc" in
        "$CONTAINED") ;;
        "$OUT_OF_TIME") refuse_branch_delete_unproven "$b" ;;
        *) refuse_branch_delete "$b" ;;
      esac
    done
  done <<EOF
$branch_segs
EOF
fi

# 4) force-push that could hit main. Within the "git push ..." segment, a force
# flag (--force, --force-with-lease, -f, -fu) or a "+main" refspec makes it
# force-active; that is refused when it targets main or names no explicit branch
# (a bare force-push pushes the current branch, which may be main). A force-push
# naming a feature branch passes.
push_seg=$(printf '%s' "$scan" | grep -oE 'git[[:space:]]+push[^&|;]*' || true)
if [ -n "$push_seg" ]; then
  targets_main=$(printf '%s' "$push_seg" \
    | grep -qE '([^[:alnum:]/]|^)main([^[:alnum:]-]|$)' && echo yes || true)
  force_flag=$(printf '%s' "$push_seg" \
    | grep -qE '(--force|([[:space:]]|^)-[[:alnum:]]*f[[:alnum:]]*([^[:alnum:]]|$))' && echo yes || true)
  plus_main=$(printf '%s' "$push_seg" \
    | grep -qE '[[:space:]]\+[^[:space:]]*main([^[:alnum:]-]|$)' && echo yes || true)

  if [ -n "$force_flag" ] || [ -n "$plus_main" ]; then
    if [ -n "$targets_main" ] || [ -n "$plus_main" ]; then
      block "force-push to main rewrites shared history"
    fi
    # Allow only when a concrete non-main, non-HEAD destination is named. The
    # first positional after push is the remote; the rest are refspecs.
    safe_refspec=""
    n=0
    for tok in $push_seg; do
      # skip the git/push words, flags, and shell redirections (2>&1, >log): a
      # redirection token must not be mistaken for the destination branch.
      case "$tok" in git|push) continue ;; -*) continue ;; *'>'*|*'<'*) continue ;; esac
      n=$((n + 1))
      [ "$n" -eq 1 ] && continue
      dest=${tok#+}
      case "$dest" in *:*) dest=${dest##*:} ;; esac
      if [ -n "$dest" ] && [ "$dest" != "main" ] && [ "$dest" != "HEAD" ]; then
        safe_refspec=yes
      fi
    done
    [ -z "$safe_refspec" ] \
      && block "force-push without a named branch may hit main; pass origin <branch>"
  fi
fi

exit 0
