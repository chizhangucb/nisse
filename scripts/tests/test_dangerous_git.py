"""Tests for the destructive-git guard.

Seam: the hook (scripts/guards/block-dangerous-git.sh) reads a Bash tool call as
JSON on stdin and exits 2 with a one-line reason for a blocked command, or 0 for
an allowed one. The test drives that real entry point -- it feeds tool-call JSON
and asserts on exit code and stderr, never on internals.

Rule 3 (branch force-delete) consults real git state, so its tests run the hook
with cwd set to a throwaway fixture repo built per case.
"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "guards" / "block-dangerous-git.sh"

# The slow-git fixture's sleep, in seconds. It only has to outlast the shortened
# budget the timeout test sets (2s), not hang forever: a short value keeps the
# base run (whose guard has no scan timeout, so it waits the whole sleep) fast,
# while an odd fractional value is unique enough to pgrep for the leak check.
SLOW_SCAN_SLEEP = "8.76"


def run_hook(command, cwd=None, env=None):
    """Invoke the hook as Claude Code would, with the tool call on stdin."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    return subprocess.run(
        [str(HOOK)], input=payload, capture_output=True, text=True, cwd=cwd,
        env={**os.environ, **env} if env else None,
    )


class Blocked(unittest.TestCase):
    def assert_blocked(self, command, reason_fragment):
        r = run_hook(command)
        self.assertEqual(r.returncode, 2, f"expected block for: {command}\n{r.stderr}")
        self.assertIn("git-guard: blocked", r.stderr)
        self.assertIn(reason_fragment, r.stderr)

    def test_reset_hard(self):
        self.assert_blocked("git reset --hard", "uncommitted work")

    def test_reset_hard_with_ref(self):
        self.assert_blocked("git reset --hard HEAD~3", "uncommitted work")

    def test_clean_force(self):
        self.assert_blocked("git clean -f", "untracked files")

    def test_clean_force_dir(self):
        self.assert_blocked("git clean -fd", "untracked files")

    def test_clean_force_long(self):
        self.assert_blocked("git clean --force", "untracked files")

    def test_force_push_main(self):
        self.assert_blocked("git push --force origin main", "shared history")

    def test_force_push_main_short_flag(self):
        self.assert_blocked("git push -f origin main", "shared history")

    def test_force_with_lease_main(self):
        self.assert_blocked("git push --force-with-lease origin main", "shared history")

    def test_force_push_main_flag_after_refspec(self):
        self.assert_blocked("git push origin main --force", "shared history")

    def test_force_push_plus_refspec_main(self):
        # A "+" refspec force-updates main with no force flag.
        self.assert_blocked("git push origin +main", "shared history")

    def test_force_push_plus_head_main(self):
        self.assert_blocked("git push origin +HEAD:main", "shared history")

    def test_force_push_combined_short_flags_main(self):
        self.assert_blocked("git push -fu origin main", "shared history")

    def test_bare_force_push_blocked(self):
        # No branch named: pushes the current branch, which may be main.
        self.assert_blocked("git push --force", "may hit main")

    def test_bare_force_with_lease_blocked(self):
        self.assert_blocked("git push --force-with-lease", "may hit main")

    def test_force_push_remote_only_blocked(self):
        # A remote but no refspec still pushes the current branch.
        self.assert_blocked("git push -f origin", "may hit main")

    def test_force_push_head_only_blocked(self):
        # HEAD resolves to the current branch, so it is as ambiguous as bare.
        self.assert_blocked("git push --force origin HEAD", "may hit main")

    def test_force_push_remote_only_with_redirect_blocked(self):
        # A shell redirection must not be mistaken for the destination branch,
        # which would re-open the branchless force-push.
        self.assert_blocked("git push --force origin 2>&1", "may hit main")

    def test_force_push_remote_only_with_devnull_redirect_blocked(self):
        self.assert_blocked("git push --force origin 2>/dev/null", "may hit main")

    def test_force_push_main_with_redirect_blocked(self):
        self.assert_blocked("git push --force origin main 2>&1", "shared history")

    def test_dangerous_in_chained_command(self):
        # A destructive command hidden after && is still caught.
        self.assert_blocked("cd /tmp && git reset --hard", "uncommitted work")


class Allowed(unittest.TestCase):
    def assert_allowed(self, command):
        r = run_hook(command)
        self.assertEqual(r.returncode, 0, f"expected allow for: {command}\n{r.stderr}")

    def test_plain_push(self):
        self.assert_allowed("git push")

    def test_plain_push_origin_main(self):
        # Plain (non-force) push to main is fine; only force-push is blocked.
        self.assert_allowed("git push origin main")

    def test_force_push_feature_branch(self):
        self.assert_allowed("git push --force origin feature-x")

    def test_force_with_lease_feature_branch(self):
        self.assert_allowed("git push --force-with-lease origin my-branch")

    def test_force_push_head_to_feature_dest(self):
        # An explicit non-main destination is safe even when the source is HEAD.
        self.assert_allowed("git push --force origin HEAD:topic")

    def test_force_push_plus_feature_branch(self):
        # A "+" force-push to a feature branch (not main) passes.
        self.assert_allowed("git push origin +feature-x")

    def test_force_push_feature_branch_with_redirect(self):
        # A trailing redirection does not change the verdict for a named branch.
        self.assert_allowed("git push --force origin feature-x 2>&1")

    def test_reset_soft(self):
        self.assert_allowed("git reset --soft HEAD~1")

    def test_reset_default(self):
        self.assert_allowed("git reset HEAD~1")

    def test_clean_dry_run(self):
        self.assert_allowed("git clean -n")

    def test_branch_safe_delete(self):
        self.assert_allowed("git branch -d merged-branch")

    def test_branch_name_trailing_capital_d(self):
        # A branch name ending in -D must not read as the -D force flag.
        self.assert_allowed("git branch feature-D")

    def test_branch_name_with_capital_d(self):
        self.assert_allowed("git branch my-Deploy")

    def test_branch_list(self):
        self.assert_allowed("git branch")

    def test_clean_dry_run_with_pathspec(self):
        # A pathspec ending in -f under a dry run must not read as the force flag.
        self.assert_allowed("git clean -n build-f")

    def test_unrelated_command(self):
        self.assert_allowed("ls -la && echo done")

    def test_git_status(self):
        self.assert_allowed("git status")

    def test_maintenance_branch_not_main(self):
        # A branch whose name merely contains "main" must not trip the guard.
        self.assert_allowed("git push --force origin maintenance")

    def test_empty_command(self):
        self.assert_allowed("")


class QuotedText(unittest.TestCase):
    """A trigger phrase inside a quoted literal (echo, comment, commit/PR body)
    must not be read as the command itself."""

    def assert_allowed(self, command):
        r = run_hook(command)
        self.assertEqual(r.returncode, 0, f"expected allow for: {command}\n{r.stderr}")

    def assert_blocked(self, command, reason_fragment):
        r = run_hook(command)
        self.assertEqual(r.returncode, 2, f"expected block for: {command}\n{r.stderr}")
        self.assertIn(reason_fragment, r.stderr)

    def test_echo_double_quoted_phrase(self):
        self.assert_allowed('echo "do not run git reset --hard here"')

    def test_echo_single_quoted_phrase(self):
        self.assert_allowed("echo 'git clean -fd is dangerous'")

    def test_commit_message_quoting_phrase(self):
        self.assert_allowed('git commit -m "explain git push --force origin main"')

    def test_branch_delete_phrase_in_string(self):
        self.assert_allowed('echo "cleanup uses git branch -D <name>"')

    def test_gh_issue_body_quoting_phrases(self):
        self.assert_allowed(
            'gh issue create --title x --body "the guard blocks git reset --hard"')

    def test_real_command_after_quoted_echo_still_blocked(self):
        # Only the quoted part is exempt; a real command outside quotes is caught.
        self.assert_blocked('echo "safe note" && git reset --hard', "uncommitted work")

    def test_escaped_double_quotes_in_echo(self):
        # An escaped quote inside a double-quoted string must not mis-pair and
        # re-expose the phrase.
        self.assert_allowed('echo "he said \\"run git reset --hard\\" now"')

    def test_escaped_double_quotes_in_commit_message(self):
        self.assert_allowed('git commit -m "fix the \\"git reset --hard\\" guard"')


class BacktickText(unittest.TestCase):
    """A trigger phrase inside a backtick-wrapped span (markdown code span in a
    gh PR/issue body, or a comment) must not be read as the command itself
   . Same family as QuotedText."""

    def assert_allowed(self, command):
        r = run_hook(command)
        self.assertEqual(r.returncode, 0, f"expected allow for: {command}\n{r.stderr}")

    def assert_blocked(self, command, reason_fragment):
        r = run_hook(command)
        self.assertEqual(r.returncode, 2, f"expected block for: {command}\n{r.stderr}")
        self.assertIn(reason_fragment, r.stderr)

    def test_gh_body_backtick_reset_hard(self):
        self.assert_allowed(
            'gh issue create --body-file - <<EOF\nthe guard blocks `git reset --hard`\nEOF')

    def test_gh_body_backtick_force_push(self):
        self.assert_allowed("gh pr create --title x --body 'run `git push --force` never'")

    def test_backtick_clean_force(self):
        self.assert_allowed("echo note about `git clean -fd` in a code span")

    def test_backtick_branch_delete(self):
        self.assert_allowed("echo cleanup uses `git branch -D <name>`")

    def test_real_command_outside_backticks_still_blocked(self):
        # Only the backtick span is exempt; a real command outside it is caught.
        self.assert_blocked("echo `a note` && git reset --hard", "uncommitted work")

    def test_real_force_push_outside_backticks_still_blocked(self):
        self.assert_blocked(
            "echo `see docs` && git push --force origin main", "shared history")


class FencedCodeBlock(unittest.TestCase):
    """A trigger phrase inside a fenced ```code``` block (a gh body quoting the
    guard's own output) must not be read as the command itself. The
    single-backtick rule alone consumes the fence's backticks in pairs and leaves
    the phrase live, so fences are stripped before that rule runs. Same family as
    QuotedText and BacktickText."""

    def assert_allowed(self, command):
        r = run_hook(command)
        self.assertEqual(r.returncode, 0, f"expected allow for: {command}\n{r.stderr}")

    def assert_blocked(self, command, reason_fragment):
        r = run_hook(command)
        self.assertEqual(r.returncode, 2, f"expected block for: {command}\n{r.stderr}")
        self.assertIn(reason_fragment, r.stderr)

    def test_fence_reset_hard(self):
        self.assert_allowed(
            "gh issue create --body-file - <<EOF\n```\ngit reset --hard\n```\nEOF")

    def test_fence_clean_force(self):
        self.assert_allowed("gh issue create --body-file - <<EOF\n```\ngit clean -fd\n```\nEOF")

    def test_fence_branch_delete(self):
        self.assert_allowed(
            "gh issue create --body-file - <<EOF\n```\ngit branch -D feature\n```\nEOF")

    def test_fence_force_push(self):
        self.assert_allowed(
            "gh issue create --body-file - <<EOF\n```\ngit push --force origin main\n```\nEOF")

    def test_fence_with_language_tag(self):
        # A fence carrying an info string (```sh) is stripped the same way.
        self.assert_allowed(
            "gh issue create --body-file - <<EOF\n```sh\ngit reset --hard HEAD~3\n```\nEOF")

    def test_fence_inline_same_line(self):
        self.assert_allowed("echo ```git clean -f``` >> notes.md")

    def test_real_command_after_fence_still_blocked(self):
        # Only the fenced part is exempt; a real command outside it is caught.
        self.assert_blocked(
            "echo '```\ngit branch -D x\n```' > doc.md && git reset --hard",
            "uncommitted work")

    def test_unterminated_fence_does_not_swallow_real_trigger(self):
        # A lone opening fence must not consume the rest of the command and hide a
        # live trigger after it.
        self.assert_blocked("echo ```docs && git reset --hard", "uncommitted work")

    def test_real_force_push_before_unterminated_fence_blocked(self):
        self.assert_blocked(
            "git push --force origin main && echo ```notes", "shared history")

    def test_real_clean_force_after_fence_still_blocked(self):
        self.assert_blocked(
            "echo '```\ngit clean -fd\n```' > doc.md && git clean -fd", "untracked files")

    def test_real_branch_delete_after_fence_still_reaches_guard(self):
        # The phrase in the fence is exempt; the real -D outside it still reaches
        # the merge check (fails here with no origin/main, which is the guard
        # acting, not the fence hiding it).
        self.assert_blocked(
            "echo '```\ngit branch -D x\n```' > doc.md && git branch -D x", "refusing")


class HeredocBody(unittest.TestCase):
    """A trigger phrase inside a heredoc body (a gh/commit body passed inline as
    `--body "$(cat <<'EOF' ... EOF)"`) must not be read as the command itself
   . A heredoc body is neither a quoted region nor a fence: the opening
    double quote of `--body` has no partner until end of command, so the paired-
    quote strip never removes the body, and the single-quote rule then lifts a
    quoted branch placeholder out of the prose so a documentation line parses as a
    real force-delete. Heredoc bodies are stripped before matching. Same family as
    QuotedText, BacktickText, FencedCodeBlock."""

    def assert_allowed(self, command):
        r = run_hook(command)
        self.assertEqual(r.returncode, 0, f"expected allow for: {command}\n{r.stderr}")

    def assert_blocked(self, command, reason_fragment):
        r = run_hook(command)
        self.assertEqual(r.returncode, 2, f"expected block for: {command}\n{r.stderr}")
        self.assertIn(reason_fragment, r.stderr)

    def test_motivating_case_force_delete_prose_inline_heredoc(self):
        # The exact shape that once blocked filing an issue: an issue body documenting the
        # force-branch-delete refusal, passed inline via a quoted heredoc.
        self.assert_allowed(
            'gh issue create --title x --body "$(cat <<\'EOF\'\n'
            "The guard refused git branch -D some-branch here\nEOF\n)\"")

    def test_heredoc_reset_hard(self):
        self.assert_allowed(
            "gh issue create --body \"$(cat <<'EOF'\ntry git reset --hard first\nEOF\n)\"")

    def test_heredoc_clean_force(self):
        self.assert_allowed(
            "gh pr create --body \"$(cat <<'EOF'\nnever git clean -fd here\nEOF\n)\"")

    def test_heredoc_force_push(self):
        self.assert_allowed(
            "git commit -F - <<EOF\nexplain git push --force origin main\nEOF")

    def test_heredoc_unquoted_delimiter(self):
        # An unquoted <<EOF (shell would expand the body) is still data to us.
        self.assert_allowed(
            "gh issue create --body \"$(cat <<EOF\nsee git branch -D <name>\nEOF\n)\"")

    def test_heredoc_dash_indented_close(self):
        # <<- lets the closing delimiter be tab-indented.
        self.assert_allowed(
            "gh issue create --body \"$(cat <<-'EOF'\n\tgit reset --hard note\n\tEOF\n)\"")

    def test_real_command_before_heredoc_still_blocked(self):
        # Only the heredoc body is exempt; a real command before it is caught.
        self.assert_blocked(
            "git reset --hard && cat <<'EOF'\nnote\nEOF", "uncommitted work")

    def test_real_command_after_heredoc_still_blocked(self):
        self.assert_blocked(
            "cat <<'EOF'\nnote about git\nEOF\ngit reset --hard", "uncommitted work")

    def test_unterminated_heredoc_does_not_hide_real_trigger(self):
        # A lone opening heredoc with no closing delimiter must not swallow the
        # rest of the command: the fail-safe stays fail-closed.
        self.assert_blocked(
            "cat <<'EOF'\nnote\ngit reset --hard", "uncommitted work")

    def test_malformed_heredoc_inline_no_body_still_blocked(self):
        # <<EOF with no newline/body is malformed; a real trigger on the same
        # command line must still be matched.
        self.assert_blocked("git reset --hard <<EOF", "uncommitted work")


def _git(repo, *args, **kw):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True, **kw
    ).stdout.strip()


class Rule3BranchDelete(unittest.TestCase):
    """Rule 3 consults real git state: a force-delete is allowed only when the
    branch is fully contained in origin/main. Each test builds a throwaway
    repo with a bare 'origin' so origin/main resolves."""

    # The refusal has to be readable without scrolling past the reason it
    # appeared: a default terminal is 24 rows, so both refusals fit this
    # with headroom, however much the route they carry grows. Lines, not rendered
    # rows: the route's last step is one long chain, so at 80 columns a refusal
    # of 19 lines renders as 23 rows on a short branch name and 26 on a long one.
    # That trade is deliberate and argued where the chain is built; the
    # bound here is what keeps the prose around it from growing on top of it.
    TERMINAL_BUDGET_LINES = 20

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "work")
        self.origin = os.path.join(self.tmp, "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", self.origin], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        _git(self.repo, "config", "user.email", "t@t.co")
        _git(self.repo, "config", "user.name", "t")
        _git(self.repo, "remote", "add", "origin", self.origin)
        self._commit("base.md", "base\n", "base")
        self._push_main()

    def _commit(self, name, content, msg):
        p = Path(self.repo) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        _git(self.repo, "add", name)
        _git(self.repo, "commit", "-qm", msg)
        return _git(self.repo, "rev-parse", "HEAD")

    def _push_main(self):
        _git(self.repo, "push", "-q", "origin", "main")
        _git(self.repo, "fetch", "-q", "origin")

    def _push_branch(self, branch):
        """Push a feature branch and set its upstream, the ordinary state of a
        branch whose PR has been opened: refs/remotes/origin/<b> exists and the
        branch tracks it."""
        _git(self.repo, "push", "-q", "-u", "origin", branch)

    def _delete(self, branch):
        return run_hook(f"git branch -D {branch}", cwd=self.repo)

    def _pad_main(self, n):
        """Add n ordinary commits to main, to push older history well past any
        commit-count window the scan used to cap itself with."""
        for i in range(n):
            self._commit("pad.md", f"pad {i}\n", f"pad {i}")

    def _slow_scan_env(self, stall_first_only=False):
        """PATH with a git wrapper that stalls the squash scan's 'git log -p'
        past the budget and passes every other git command through: a history
        too slow to search in the budget, without building one. It logs every
        call, so a test can tell 'the scan was skipped' from 'the wrapper was
        never on PATH'. With stall_first_only, it stalls only the first 'log -p'
        and lets the rest run, to model a stale-ref scan that times out while the
        post-fetch re-scan does not."""
        bindir = Path(self.tmp) / "slowbin"
        bindir.mkdir(exist_ok=True)
        calls = bindir / "calls.log"
        counter = bindir / "logp.count"
        gate = "[ \"$n\" -le 1 ] && " if stall_first_only else ""
        shim = bindir / "git"
        shim.write_text(
            "#!/bin/sh\n"
            f'echo "$*" >> {calls}\n'
            'case "$*" in\n'
            '  *"log -p"*)\n'
            f'    n=$(cat {counter} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {counter}\n'
            f'    {gate}sleep {SLOW_SCAN_SLEEP} ;;\n'
            "esac\n"
            f'exec {shutil.which("git")} "$@"\n'
        )
        shim.chmod(0o755)
        return bindir, calls, {"PATH": f"{bindir}:{os.environ['PATH']}"}

    def _squash_on_remote(self, files):
        """Land a commit on origin/main from a separate clone, so self.repo's
        refs/remotes/origin/main is left behind the way it is after a squash
        merge on the host."""
        other = os.path.join(self.tmp, f"other{time.monotonic_ns()}")
        subprocess.run(["git", "clone", "-q", self.origin, other], check=True)
        _git(other, "config", "user.email", "t@t.co")
        _git(other, "config", "user.name", "t")
        # The bare repo's HEAD follows init.defaultBranch, which is master on a
        # stock runner and main here, so the clone can land on an unborn branch.
        # Pin it to the ref this fixture actually pushes.
        _git(other, "checkout", "-q", "-B", "main", "origin/main")
        for name, content in files.items():
            (Path(other) / name).write_text(content)
            _git(other, "add", name)
        _git(other, "commit", "-qm", "squash on the remote")
        _git(other, "push", "-q", "origin", "main")

    ROUTE_HEADER = "delete it without a force flag:"

    def _route_commands(self, stderr):
        """Pull the safe-delete route's shell lines out of a refusal, in order, so
        a test runs the exact route the operator is told to run rather than
        one it retypes. The route is the last thing the refusal prints: every
        command-indented line after its header belongs to it, whatever command it
        starts with, so a step added to the route cannot go untested by slipping
        past a narrower filter. Commands are indented four spaces and the prose two,
        which is what separates them; the inspection commands sit above the header
        and are left alone."""
        lines = stderr.splitlines()
        start = next(i for i, ln in enumerate(lines) if self.ROUTE_HEADER in ln)
        return [ln.strip() for ln in lines[start + 1:]
                if ln.startswith("    ") and ln.strip()]

    def _unproven_route(self, branch):
        """Force the time-budget refusal on `branch` and return the route it
        names. A branch whose work really shipped as a squash is allowed outright
        once the scan proves it, so the way to see the refusal on one is to stall
        the scan: the guard then refuses with containment unproven, which is the
        refusal the operator reads on a shipped branch."""
        _bindir, _calls, env = self._slow_scan_env()
        env["GUARD_TIMEOUT_SECONDS"] = "2"
        r = run_hook(f"git branch -D {branch}", cwd=self.repo, env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("could not prove", r.stderr)
        return r, self._route_commands(r.stderr)

    def _run_route(self, cmds, cwd):
        """Run the named route's lines in order, each as one shell command (they
        contain &&), and return the last command's completed process."""
        last = None
        for c in cmds:
            last = subprocess.run(["sh", "-c", c], cwd=cwd,
                                  capture_output=True, text=True)
        return last

    def test_refusal_message_fits_a_terminal(self):
        # AC: the message stays short enough to read without scrolling past the
        # reason it appeared. The reason is line one; a default terminal is
        # 24 rows, so both refusals must fit inside that with headroom.
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit("f.md", "work\n", "feature work")
        _git(self.repo, "checkout", "-q", "main")
        r = self._delete("feature")
        self.assertLessEqual(len(r.stderr.rstrip("\n").splitlines()),
                             self.TERMINAL_BUDGET_LINES, r.stderr)

    def test_both_refusals_name_the_safe_route(self):
        # AC: every refusal names a route that keeps a containment check rather
        # than bypassing one, and the route ends at git's own safe delete
        # (git branch -d), not a force-delete. Both the all-three-failed
        # case and the time-budget case must carry it.
        # Case 1: all three proofs fail (a genuinely uncontained branch).
        _git(self.repo, "checkout", "-q", "-b", "reimpl")
        self._commit("r.md", "r\n", "reimplemented work")
        _git(self.repo, "checkout", "-q", "main")
        r1 = self._delete("reimpl")
        # Case 2: the squash scan runs out of time (unproven, not disproven).
        _git(self.repo, "checkout", "-q", "-b", "slow")
        self._commit("sl.md", "sl\n", "add sl")
        _git(self.repo, "checkout", "-q", "main")
        _bindir, _calls, env = self._slow_scan_env()
        env["GUARD_TIMEOUT_SECONDS"] = "2"
        r2 = run_hook("git branch -D slow", cwd=self.repo, env=env)
        for r, b in ((r1, "reimpl"), (r2, "slow")):
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("without a force flag", r.stderr, r.stderr)
            # A branch whose diff differs from what shipped conflicts on the
            # rebase; the route must say so and not leave the operator mid-rebase.
            self.assertIn("git rebase --abort", r.stderr, r.stderr)
            cmds = self._route_commands(r.stderr)
            # The route's last step is git's safe delete of this branch, and no
            # step is a force-delete (git branch -D / --delete --force).
            self.assertTrue(cmds, r.stderr)
            self.assertIn(f"git branch -d {b}", cmds[-1], r.stderr)
            for c in cmds:
                self.assertNotIn("branch -D", c, r.stderr)
                self.assertNotIn("--force", c, r.stderr)

    def test_named_route_finishes_a_squash_shipped_delete(self):
        # AC: the route the refusal names actually works on a branch whose work
        # shipped as a squash -- the case the guard cannot prove and the operator
        # most often hits. Force the unproven refusal on a real squash-
        # shipped branch (scan timed out), then run the exact route it names and
        # assert git's own safe delete removes the branch.
        _git(self.repo, "checkout", "-q", "-b", "remote-squashed")
        self._commit("s1.md", "s1\n", "add s1")
        self._commit("s2.md", "s2\n", "add s2")
        _git(self.repo, "checkout", "-q", "main")
        self._squash_on_remote({"s1.md": "s1\n", "s2.md": "s2\n"})
        # Both scans time out so the branch, though shipped, comes back unproven.
        _r, cmds = self._unproven_route("remote-squashed")
        # Run the route it named, with ordinary git (no slow wrapper): the shipped
        # commits drop as empty on the rebase and git's safe delete then succeeds.
        last = self._run_route(cmds, self.repo)
        self.assertEqual(last.returncode, 0, f"route failed: {last.stderr}")
        branches = _git(self.repo, "branch", "--list", "remote-squashed")
        self.assertEqual(branches, "", f"branch survived: {branches!r}")

    def test_named_route_finishes_a_multi_commit_squash_delete(self):
        # AC: the canonical squash shape is a branch whose later commit
        # revises an earlier one's lines. Replaying the branch's own commits one
        # by one onto main conflicts on that revision -- the first commit re-adds
        # lines main already carries in their revised form -- and the operator
        # dead-ends at abort. The route must judge the branch's net diff, which
        # is what shipped, not its intermediate commits.
        _git(self.repo, "checkout", "-q", "-b", "revised")
        self._commit("r.md", "alpha\nbeta\n", "add r")
        self._commit("r.md", "alpha\nbeta revised\n", "revise r")
        _git(self.repo, "checkout", "-q", "main")
        self._squash_on_remote({"r.md": "alpha\nbeta revised\n"})
        _r, cmds = self._unproven_route("revised")
        last = self._run_route(cmds, self.repo)
        self.assertEqual(last.returncode, 0, f"route failed: {last.stderr}")
        # Nothing is left mid-rebase for the operator to clean up.
        self.assertFalse((Path(self.repo) / ".git" / "rebase-merge").exists(),
                         "the route left a rebase in progress")
        branches = _git(self.repo, "branch", "--list", "revised")
        self.assertEqual(branches, "", f"branch survived: {branches!r}")

    def test_named_route_finishes_a_pushed_branch_delete(self):
        # AC: git branch -d measures a branch against its upstream
        # (origin/<b>) when one is set, not against HEAD, so a pushed branch was
        # refused at the last step although its work is in main -- and every
        # branch that went through a PR is a pushed branch. The route must finish
        # on one.
        _git(self.repo, "checkout", "-q", "-b", "pushed")
        self._commit("p1.md", "p1\n", "add p1")
        self._commit("p2.md", "p2\n", "add p2")
        self._push_branch("pushed")
        _git(self.repo, "checkout", "-q", "main")
        self.assertEqual(_git(self.repo, "rev-parse", "--abbrev-ref",
                              "pushed@{upstream}"), "origin/pushed")
        self._squash_on_remote({"p1.md": "p1\n", "p2.md": "p2\n"})
        _r, cmds = self._unproven_route("pushed")
        last = self._run_route(cmds, self.repo)
        self.assertEqual(last.returncode, 0, f"route failed: {last.stderr}")
        branches = _git(self.repo, "branch", "--list", "pushed")
        self.assertEqual(branches, "", f"branch survived: {branches!r}")

    def test_named_route_still_refuses_an_unshipped_pushed_branch(self):
        # AC: the pushed-branch fix must not become a rubber stamp. Taking
        # the upstream out of the delete's way puts the check on main, so a pushed
        # branch whose work never landed is still refused, and its work survives
        # in the branch.
        _git(self.repo, "checkout", "-q", "-b", "pushed-unshipped")
        self._commit("pu.md", "pushed but never merged\n", "unshipped work")
        self._push_branch("pushed-unshipped")
        _git(self.repo, "checkout", "-q", "main")
        r = self._delete("pushed-unshipped")
        self.assertEqual(r.returncode, 2, r.stderr)
        cmds = self._route_commands(r.stderr)
        last = self._run_route(cmds, self.repo)
        self.assertNotEqual(last.returncode, 0,
                            "the safe delete should refuse unshipped work")
        self.assertEqual(_git(self.repo, "branch", "--list", "pushed-unshipped"),
                         "pushed-unshipped",
                         "the branch must survive a refused safe delete")
        self.assertIn("pu.md", _git(self.repo, "diff", "--name-only",
                                    "origin/main..pushed-unshipped"),
                      "the refused branch must still carry its work")

    def test_named_route_never_deletes_when_the_squash_step_fails(self):
        # AC: between the reset and the commit the branch sits at its
        # merge-base, which is trivially contained in main -- a delete reached
        # from there removes a branch whose work is in no ref, and takes its
        # reflog with it. The commit is the step that fails in a stock checkout
        # (a pre-commit hook, an unset user.email, a missing signing key), so the
        # route must stop at it rather than run on to the delete.
        _git(self.repo, "checkout", "-q", "-b", "hook-blocked")
        self._commit("hb.md", "unshipped\n", "unshipped work")
        tip = _git(self.repo, "rev-parse", "hook-blocked")
        _git(self.repo, "checkout", "-q", "main")
        hook = Path(self.repo) / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        r = self._delete("hook-blocked")
        self.assertEqual(r.returncode, 2, r.stderr)
        self._run_route(self._route_commands(r.stderr), self.repo)
        self.assertIn("hook-blocked",
                      _git(self.repo, "branch", "--list", "hook-blocked"),
                      "the route deleted the branch anyway")
        # And the stop is recoverable: the work is one reflog step back.
        _git(self.repo, "checkout", "-q", "hook-blocked")
        _git(self.repo, "reset", "--soft", "hook-blocked@{1}")
        self.assertEqual(_git(self.repo, "rev-parse", "hook-blocked"), tip)

    def test_named_route_survives_a_stale_local_main(self):
        # AC: the squash landed on the host, so this checkout's local main
        # is behind and only origin/main -- the ref the guard proved containment
        # against -- carries the shipped work. The route must rebase onto
        # origin/main and take local main up to it, so the operator never has to
        # remember to pull before deleting.
        _git(self.repo, "checkout", "-q", "-b", "stale-main-case")
        self._commit("sm.md", "one\ntwo\n", "add sm")
        self._commit("sm.md", "one\ntwo revised\n", "revise sm")
        _git(self.repo, "checkout", "-q", "main")
        self._squash_on_remote({"sm.md": "one\ntwo revised\n"})
        _r, cmds = self._unproven_route("stale-main-case")
        # The hook's own fetch refreshed origin/main; local main is still behind.
        behind = _git(self.repo, "rev-list", "--count", "main..origin/main")
        self.assertNotEqual(behind, "0", "local main was not stale for this case")
        last = self._run_route(cmds, self.repo)
        self.assertEqual(last.returncode, 0, f"route failed: {last.stderr}")
        self.assertEqual(_git(self.repo, "branch", "--list", "stale-main-case"), "")
        self.assertEqual(_git(self.repo, "rev-parse", "main"),
                         _git(self.repo, "rev-parse", "origin/main"),
                         "the route left local main behind origin/main")

    def test_unproven_refusal_fits_a_terminal_too(self):
        # AC: the route grew, and the earlier budget still holds for the
        # longer of the two refusals as well -- the time-budget one carries the
        # route plus its own search-by-hand commands.
        _git(self.repo, "checkout", "-q", "-b", "slow-budget")
        self._commit("sb.md", "sb\n", "add sb")
        _git(self.repo, "checkout", "-q", "main")
        r, _cmds = self._unproven_route("slow-budget")
        self.assertLessEqual(len(r.stderr.rstrip("\n").splitlines()),
                             self.TERMINAL_BUDGET_LINES, r.stderr)

    def test_named_route_still_refuses_unshipped_work(self):
        # AC: the route keeps a containment check rather than bypassing one.
        # On a branch that genuinely did not ship, running the named route ends at
        # git's safe delete, which refuses -- so the check is kept, and the branch
        # is still there afterward.
        _git(self.repo, "checkout", "-q", "-b", "never-shipped")
        self._commit("ns.md", "never shipped\n", "unshipped work")
        _git(self.repo, "checkout", "-q", "main")
        r = self._delete("never-shipped")
        self.assertEqual(r.returncode, 2, r.stderr)
        cmds = self._route_commands(r.stderr)
        last = self._run_route(cmds, self.repo)
        self.assertNotEqual(last.returncode, 0,
                            "the safe delete should refuse unshipped work")
        branches = _git(self.repo, "branch", "--list", "never-shipped")
        self.assertEqual(branches, "never-shipped",
                         "the branch must survive a refused safe delete")

    def test_named_route_deletes_a_multicommit_overlapping_squash(self):
        # Regression for the audit miss. The canonical squash shape is
        # several commits where a later one revises an earlier one's lines.
        # Replaying those commits onto a main that already holds their combined
        # result conflicts, so a plain rebase of the branch dead-ends; the route
        # must collapse the branch to its one combined diff first. Land that diff
        # on the remote (local origin/main left stale), force the unproven
        # refusal, run the exact route it names, and assert the branch is gone.
        self._commit("doc.md", "l1\nl2\n", "seed doc")
        self._push_main()
        _git(self.repo, "checkout", "-q", "-b", "overlap")
        self._commit("doc.md", "l1\nl2\nA\n", "add A")
        self._commit("doc.md", "l1\nl2\nB\n", "revise A to B")
        _git(self.repo, "checkout", "-q", "main")
        self._squash_on_remote({"doc.md": "l1\nl2\nB\n"})
        _bindir, _calls, env = self._slow_scan_env()
        env["GUARD_TIMEOUT_SECONDS"] = "2"
        r = run_hook("git branch -D overlap", cwd=self.repo, env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        cmds = self._route_commands(r.stderr)
        last = self._run_route(cmds, self.repo)
        self.assertEqual(last.returncode, 0,
                         f"route failed on an overlapping squash: {last.stderr}")
        branches = _git(self.repo, "branch", "--list", "overlap")
        self.assertEqual(branches, "", f"branch survived: {branches!r}")

    def test_named_route_deletes_a_branch_that_has_an_upstream(self):
        # Regression: git branch -d checks the branch's upstream when one is set,
        # not HEAD, so a pushed branch (upstream origin/<b>) whose collapsed tip
        # is no longer an ancestor of that tracking ref would be refused even
        # though its work shipped. The route must clear the upstream first so the
        # safe delete checks main. Push the branch (setting its upstream), land
        # its diff as a squash on the remote, force the refusal, run the route.
        _git(self.repo, "checkout", "-q", "-b", "pushed")
        self._commit("p1.md", "p1\n", "add p1")
        self._commit("p2.md", "p2\n", "add p2")
        _git(self.repo, "push", "-q", "-u", "origin", "pushed")
        _git(self.repo, "checkout", "-q", "main")
        self._squash_on_remote({"p1.md": "p1\n", "p2.md": "p2\n"})
        _bindir, _calls, env = self._slow_scan_env()
        env["GUARD_TIMEOUT_SECONDS"] = "2"
        r = run_hook("git branch -D pushed", cwd=self.repo, env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        cmds = self._route_commands(r.stderr)
        last = self._run_route(cmds, self.repo)
        self.assertEqual(last.returncode, 0,
                         f"route failed on a branch with an upstream: {last.stderr}")
        branches = _git(self.repo, "branch", "--list", "pushed")
        self.assertEqual(branches, "", f"branch survived: {branches!r}")

    def test_unmerged_branch_blocked(self):
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit("f.md", "work\n", "feature work")
        _git(self.repo, "checkout", "-q", "main")
        r = self._delete("feature")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)

    def test_refusal_names_the_three_failed_proofs(self):
        # The refusal must diagnose, not just deny: name all three
        # containment proofs, flag the reimplemented-branch case as legitimate,
        # and give the diff command with the real merge-base to decide by hand.
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit("f.md", "work\n", "feature work")
        _git(self.repo, "checkout", "-q", "main")
        r = self._delete("feature")
        self.assertEqual(r.returncode, 2)
        flat = " ".join(r.stderr.split())  # collapse the message's line wraps
        for phrase in ("no ancestor", "no commit twin", "no squash twin",
                       "reimplemented", "git diff --shortstat"):
            self.assertIn(phrase, flat, r.stderr)
        # The command carries a resolved merge-base, not the placeholder.
        self.assertNotIn("<merge-base>", r.stderr)
        # It must no longer end by pointing the operator at a force-delete with
        # nothing else to reach for: the old "delete it yourself" line is
        # gone, and the containment-preserving route is named instead.
        self.assertNotIn("delete it yourself", r.stderr)

    def test_squash_merged_branch_allowed(self):
        # Two commits on feature; main gets one commit with the same net diff
        # (a squash merge). git cherry alone would miss this; the patch-id path
        # must recognize it.
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit("a.md", "aaa\n", "add a")
        self._commit("b.md", "bbb\n", "add b")
        _git(self.repo, "checkout", "-q", "main")
        (Path(self.repo) / "a.md").write_text("aaa\n")
        (Path(self.repo) / "b.md").write_text("bbb\n")
        _git(self.repo, "add", "a.md", "b.md")
        _git(self.repo, "commit", "-qm", "squash of feature")
        self._push_main()
        r = self._delete("feature")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_rebase_merged_branch_allowed(self):
        # Feature's single commit is cherry-picked onto main (same patch-id).
        _git(self.repo, "checkout", "-q", "-b", "feature")
        tip = self._commit("c.md", "ccc\n", "add c")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "cherry-pick", tip)
        self._push_main()
        r = self._delete("feature")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_true_merged_branch_allowed(self):
        # A real merge: feature tip becomes an ancestor of origin/main.
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit("d.md", "ddd\n", "add d")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "merge", "--no-ff", "-q", "-m", "merge feature", "feature")
        self._push_main()
        r = self._delete("feature")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_squash_merged_long_ago_allowed(self):
        # The same squash merge as above, but main has since gained far more
        # commits than the old fixed 200-commit window held. The branch
        # did not change; only its distance from the tip did, so it stays allowed.
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit("a.md", "aaa\n", "add a")
        self._commit("b.md", "bbb\n", "add b")
        _git(self.repo, "checkout", "-q", "main")
        (Path(self.repo) / "a.md").write_text("aaa\n")
        (Path(self.repo) / "b.md").write_text("bbb\n")
        _git(self.repo, "add", "a.md", "b.md")
        _git(self.repo, "commit", "-qm", "squash of feature")
        self._pad_main(210)
        self._push_main()
        r = self._delete("feature")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_unshipped_branch_still_blocked_however_old(self):
        # The scan's new reach must not become a rubber stamp: a branch whose
        # work never landed is refused however far main has moved on.
        _git(self.repo, "checkout", "-q", "-b", "never-shipped")
        self._commit("ns.md", "never shipped\n", "unshipped work")
        _git(self.repo, "checkout", "-q", "main")
        self._pad_main(210)
        self._push_main()
        r = self._delete("never-shipped")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)

    def test_scan_out_of_time_refuses_without_claiming_unshipped(self):
        # A history the scan cannot finish refuses on time, and the refusal
        # must say containment is unproven, not that the branch carries unshipped
        # work. The budget is shortened here so the test does not sit for the full
        # ten seconds; the guard reads it from the same env either way.
        _git(self.repo, "checkout", "-q", "-b", "slow")
        self._commit("sl.md", "sl\n", "add sl")
        _git(self.repo, "checkout", "-q", "main")
        bindir, _calls, env = self._slow_scan_env()
        env["GUARD_TIMEOUT_SECONDS"] = "2"
        start = time.monotonic()
        r = run_hook("git branch -D slow", cwd=self.repo, env=env)
        elapsed = time.monotonic() - start
        self.assertEqual(r.returncode, 2, r.stderr)
        # It spent roughly the budget on the first scan and again on the
        # post-fetch re-scan (this fixture stalls every scan), not the full
        # default ten seconds.
        self.assertGreaterEqual(elapsed, 1.5, "the scan did not spend its budget")
        self.assertLess(elapsed, 8, "the scan ignored the shortened budget")
        flat = " ".join(r.stderr.split())
        self.assertIn("could not prove", flat)
        self.assertIn("ran out of time", flat)
        self.assertNotIn("has commits not in origin/main", flat)
        # It still names the two proofs that genuinely did fail, so the operator
        # knows only the squash scan was inconclusive.
        self.assertIn("no ancestor", flat)
        self.assertIn("no commit twin", flat)
        # The killed scan and the sleep it spawned must both be gone: the process
        # group kill exists so git log's grandchild (the fixture's sleep) dies too.
        for pattern in (str(bindir), f"sleep {SLOW_SCAN_SLEEP}"):
            left = subprocess.run(
                ["pgrep", "-f", pattern], capture_output=True, text=True
            )
            self.assertNotEqual(
                left.returncode, 0, f"leaked {pattern}: {left.stdout}"
            )

    def test_stale_ref_squash_allowed_even_when_first_scan_times_out(self):
        # The squash landed on the remote; the local origin/main is stale and
        # lacks it. The first scan (stale ref) times out, but the post-fetch
        # re-scan must still find the freshly-fetched squash and allow the delete
        #: a timeout on the first scan must not short-circuit the re-scan,
        # which is the "delete right after a squash merge" case the guard exists
        # to let through.
        _git(self.repo, "checkout", "-q", "-b", "remote-squashed")
        self._commit("s1.md", "s1\n", "add s1")
        self._commit("s2.md", "s2\n", "add s2")
        _git(self.repo, "checkout", "-q", "main")
        self._squash_on_remote({"s1.md": "s1\n", "s2.md": "s2\n"})
        # Local origin/main is deliberately left stale; the fetch inside the hook
        # is what brings the squash into reach of the re-scan.
        _bindir, _calls, env = self._slow_scan_env(stall_first_only=True)
        env["GUARD_TIMEOUT_SECONDS"] = "2"
        r = run_hook("git branch -D remote-squashed", cwd=self.repo, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_cheap_proofs_never_pay_for_the_scan(self):
        # The two cheap proofs come first: a branch either one covers is allowed
        # without the squash scan running at all. With the scan wired to hang, a
        # fast allow is the proof it was never reached.
        _git(self.repo, "checkout", "-q", "-b", "truly-merged")
        self._commit("tm.md", "tm\n", "add tm")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "merge", "--no-ff", "-q", "-m", "merge tm", "truly-merged")
        _git(self.repo, "checkout", "-q", "-b", "picked")
        tip = self._commit("pk.md", "pk\n", "add pk")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "cherry-pick", tip)
        self._push_main()
        _bindir, calls, env = self._slow_scan_env()
        for branch in ("truly-merged", "picked"):
            start = time.monotonic()
            r = run_hook(f"git branch -D {branch}", cwd=self.repo, env=env)
            elapsed = time.monotonic() - start
            self.assertEqual(r.returncode, 0, f"{branch}: {r.stderr}")
            self.assertLess(elapsed, 5, f"{branch} paid for the squash scan")
            # The hook really ran its git through the hanging wrapper, so the fast
            # allow means the scan was skipped, not that the wrapper missed.
            logged = calls.read_text()
            self.assertIn("merge-base", logged, logged)
            self.assertNotIn("log -p", logged, logged)

    def test_unknown_branch_blocked(self):
        r = self._delete("no-such-branch")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown branch", r.stderr)

    def test_no_origin_main_blocked(self):
        # A repo with no origin remote cannot verify merge status: fail-safe block.
        solo = os.path.join(self.tmp, "solo")
        subprocess.run(["git", "init", "-q", "-b", "main", solo], check=True)
        _git(solo, "config", "user.email", "t@t.co")
        _git(solo, "config", "user.name", "t")
        (Path(solo) / "x.md").write_text("x\n")
        _git(solo, "add", "x.md")
        _git(solo, "commit", "-qm", "x")
        _git(solo, "branch", "feature")
        r = run_hook("git branch -D feature", cwd=solo)
        self.assertEqual(r.returncode, 2)
        self.assertIn("origin/main", r.stderr)

    def test_merged_delete_force_long_form_allowed(self):
        # The --delete --force spelling gets the same merge check.
        _git(self.repo, "checkout", "-q", "-b", "feature")
        tip = self._commit("e.md", "eee\n", "add e")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "cherry-pick", tip)
        self._push_main()
        r = run_hook("git branch --delete --force feature", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_multiple_branches_one_unmerged_blocked(self):
        # Deleting several at once: any unmerged branch blocks the whole command.
        _git(self.repo, "checkout", "-q", "-b", "merged")
        tip = self._commit("m.md", "mmm\n", "add m")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "cherry-pick", tip)
        self._push_main()
        _git(self.repo, "checkout", "-q", "-b", "unmerged")
        self._commit("u.md", "uuu\n", "add u")
        _git(self.repo, "checkout", "-q", "main")
        r = self._delete("merged unmerged")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)

    def _make_merged(self, name, fname):
        _git(self.repo, "checkout", "-q", "-b", name)
        tip = self._commit(fname, fname + "\n", "add " + fname)
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "cherry-pick", tip)
        self._push_main()

    def test_chained_delete_second_unmerged_blocked(self):
        # Two separate delete commands: the merged one must not let an unmerged
        # one in the same line slip through (the head -n1 regression).
        self._make_merged("merged", "cm.md")
        _git(self.repo, "checkout", "-q", "-b", "unmerged")
        self._commit("cu.md", "uuu\n", "add cu")
        _git(self.repo, "checkout", "-q", "main")
        r = run_hook("git branch -D merged && git branch -D unmerged", cwd=self.repo)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)

    def test_chained_delete_both_merged_allowed(self):
        self._make_merged("m1", "m1.md")
        self._make_merged("m2", "m2.md")
        r = run_hook("git branch -D m1 && git branch -D m2", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_create_then_delete_unmerged_blocked(self):
        # A create segment (git branch <name>) is not a delete and is skipped,
        # but a chained force-delete of an unmerged branch is still checked.
        _git(self.repo, "checkout", "-q", "-b", "unmerged")
        self._commit("x.md", "x\n", "add x")
        _git(self.repo, "checkout", "-q", "main")
        r = run_hook("git branch newfeature && git branch -D unmerged", cwd=self.repo)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)

    def test_merged_delete_with_redirect_allowed(self):
        # A trailing redirection must not read as a second branch and block a
        # legitimate post-merge cleanup.
        self._make_merged("mr", "mr.md")
        r = run_hook("git branch -D mr 2>&1", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_stale_origin_main_refreshed_before_blocking(self):
        # The merge landed on the remote from somewhere else (another clone, a
        # squash merge on the host), so this repo's origin/main is behind and
        # the branch looks unmerged locally. The guard must fetch and re-check
        # rather than block, so post-merge cleanup never depends on the caller
        # remembering to pull first.
        _git(self.repo, "checkout", "-q", "-b", "remote-squashed")
        self._commit("s1.md", "s1\n", "add s1")
        self._commit("s2.md", "s2\n", "add s2")
        _git(self.repo, "checkout", "-q", "main")
        self._squash_on_remote({"s1.md": "s1\n", "s2.md": "s2\n"})
        # Local origin/main is deliberately NOT refreshed here.
        self.assertNotEqual(
            _git(self.repo, "rev-parse", "origin/main"),
            _git(self.repo, "ls-remote", "origin", "main").split()[0],
        )
        r = self._delete("remote-squashed")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_stale_origin_main_still_blocks_a_truly_unmerged_branch(self):
        # The refresh must not turn into a rubber stamp: after fetching, a
        # branch the remote has never seen is still refused.
        self._squash_on_remote({"other.md": "other\n"})
        _git(self.repo, "checkout", "-q", "-b", "never-pushed")
        self._commit("np.md", "np\n", "add np")
        _git(self.repo, "checkout", "-q", "main")
        r = self._delete("never-pushed")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)

    def test_unreachable_remote_blocks(self):
        # A remote that cannot be contacted must fail closed.
        _git(self.repo, "checkout", "-q", "-b", "orphan")
        self._commit("o.md", "o\n", "add o")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "remote", "set-url", "origin",
             os.path.join(self.tmp, "does-not-exist.git"))
        r = self._delete("orphan")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)

    def test_hanging_remote_times_out_and_blocks(self):
        # The timeout branch proper: a remote helper that sleeps forever stands
        # in for a remote that accepts the connection and never answers. Without
        # the bound the hook would hang as long as the helper does, so this test
        # both proves the block and would time out the suite on a regression.
        _git(self.repo, "checkout", "-q", "-b", "hangs")
        self._commit("h.md", "h\n", "add h")
        _git(self.repo, "checkout", "-q", "main")
        bindir = Path(self.tmp) / "bin"
        bindir.mkdir()
        helper = bindir / "git-remote-hang"
        helper.write_text("#!/bin/sh\nsleep 300\n")
        helper.chmod(0o755)
        _git(self.repo, "remote", "set-url", "origin", "hang::stalled")
        start = time.monotonic()
        r = run_hook("git branch -D hangs", cwd=self.repo,
                     env={"PATH": f"{bindir}:{os.environ['PATH']}"})
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 9, "the fetch did not actually hang")
        self.assertLess(elapsed, 40, "the timeout did not fire")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)
        # The helper and anything it spawned must be gone, not orphaned.
        left = subprocess.run(
            ["pgrep", "-f", "git-remote-hang"], capture_output=True, text=True
        )
        self.assertNotEqual(left.returncode, 0, f"leaked: {left.stdout}")

    def test_unmerged_delete_with_redirect_blocked_for_right_reason(self):
        # Still blocked, but because it is unmerged -- not because "2>" looked
        # like an unknown branch.
        _git(self.repo, "checkout", "-q", "-b", "unmergedr")
        self._commit("ur.md", "uuu\n", "add ur")
        _git(self.repo, "checkout", "-q", "main")
        r = run_hook("git branch -D unmergedr 2>/dev/null", cwd=self.repo)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in origin/main", r.stderr)


if __name__ == "__main__":
    unittest.main()
