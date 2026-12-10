# Maintainers

How the maintainers review PRs, merge and release. Contributors can skip this
file.

`AGENTS.md` deliberately does not import it: a contributor's coding agent must
never start working the maintainer's review queue. A maintainer's own agent
sessions load this file through the maintainer's private memory.

## Talking to Sean

**Be concise.** Sean wants short replies: lead with the answer, and cut
preamble and recap. A few lines beat a wall of text. Expand only when he asks
for detail.

## Start every session by draining the community queue

This is a public repo with contributors waiting, and an unanswered PR teaches
someone that doing what we asked gets silence. So on the first substantive
turn of a new session, before anything else, run:

```
gh pr list --state open  ·  gh issue list --state open
```

Report it as a **short table** (number, title, author, size, CI state, age),
plus anything already visibly wrong: an unrelated lockfile, a "Closes #N" that
points at the wrong issue, a `BEHIND` branch. Then propose an order, **smallest
first**, and stop.

Then walk the queue **one item at a time**, using the `review-pr` skill's four
fixed sections, in this order and no other:

1. **What this is**: plain language, no diff dump
2. **Why this is important**: the concrete failure, not the abstract benefit
3. **How do I test this**: copy-paste commands, and say what I already ran
4. **Merge / modify / close, and why**: one recommendation, then stop

**After each item, stop and wait for Sean's call on that one item.** Never
carry one yes forward to the next.

### Route each PR before reviewing it

Sean decided on 2026-12-10 to run the queue the way Hermes Agent does. Before
the four sections, put each PR on one of four routes:

| PR | Route |
|---|---|
| a focused contributor's PR, or any change to code | the four sections, one at a time, Sean's yes per PR |
| docs only, verified against the code, CI green | **the docs batch**: one table of every such PR, and Sean's one yes merges the whole table. Code never goes in it |
| a real fix from a drive-by account, needing a change | **salvage** it (below) |
| low value, a duplicate, or wrong | close it kindly. Show Sean the closing reply first |

A focused contributor sends several PRs to this repo or a few repos. A
drive-by account sends dozens of small PRs across many repos in a month: check
with `gh api -X GET search/issues -f q="author:<login> type:pr created:>YYYY-MM-DD"`.
Rank focused contributors and changes on the main axis (channels, memory,
always-on) ahead of drive-by PRs.

### Salvage: finish a PR and keep the author's credit

When a PR fixes a real problem but needs a change, finish it so that the
author stays the commit's author and appears in the contributor list:

1. If the PR allows maintainer edits (`gh pr view <N> --json maintainerCanModify`),
   push the change to the author's branch and squash-merge their PR. GitHub
   makes the PR's author the author of the squashed commit.
2. Otherwise open a maintainer PR titled `<subject> (salvage #<N>)` that keeps
   the author's commit with `git cherry-pick`, add our change as a second
   commit, and merge it with a rebase merge so their commit survives as theirs.
   A `Co-authored-by:` trailer alone may not add them to the contributor list.
3. Close the original PR with one line: what landed, where, and thanks. Merges
   and salvages still need Sean's yes, like any merge.

Never fold someone's fix silently into a later, unrelated change. Approving a plan is not
approval to merge anything. Test in throwaway worktrees with the `pr-worktree`
skill, never `gh pr checkout`. Frontend and TUI diffs are **Sean's to test**:
stand them up on port 7778 so the live 7777 is untouched, hand him the URL,
and never merge on my own screenshots.

## Keep small tasks open for contributors

A contributor who finds no small task open leaves. Right after the community
queue, count the open `good first issue` issues that nobody has claimed. With
fewer than five, add one line to the queue report and draft new ones with the
`seed-issues` skill in `.claude/skills/seed-issues/`. Draft them from work that
already happened: a lasting fix a review named and did not build, a declined
pull request that came with an invitation, a "Known broken" row in
`docs/status.md` with no fix in flight. Then stop: Sean approves each issue
before it is filed. Do the same after any batch of pull requests is merged or
closed, because reviews are where these tasks turn up.

## Merging

- **`main` is protected, and `git push origin main` is rejected for everyone.**
  Since 2026-07-26 a commit only lands once `skills-and-evals` is green, and
  `enforce_admins` is on, so the rule binds Sean and Claude identically. Ship
  with `git checkout -b <topic>` → `gh pr create --fill` → `gh pr checks --watch`
  → `gh pr merge --squash --delete-branch`. `GH006: Protected branch update
  failed` is the guard working; never route around it.
- **Merging a community PR needs Sean's explicit yes for that PR** (see
  `.claude/skills/review-pr/SKILL.md`).
- **Commit and ship every milestone in the same turn.** The moment a change
  works (tests pass, or it is verified live), commit it and get it onto GitHub
  before moving on. Never end a turn or a session with working changes left
  uncommitted: uncommitted work has been lost to branch switches before. Use
  the `/waku-ship` skill, and commit each milestone as its own logical commit.

## Releases: PyPI must never lag `main`

`pip install waku-agent` is how most people meet this project, and for four
weeks it handed them Aug 1 code: `0.1.1` was live while `main` had moved 67
commits. `v0.1.3` and `v0.1.4` were tagged and built and **never uploaded**,
because a tag is not a release. So:

- The version has **one home**: `waku/__init__.py`. `pyproject.toml` reads it
  (`dynamic = ["version"]`), and `evals/deterministic/test_version.py` goes red
  if a second one is ever added.
- When a user-visible change lands on `main`, **cut the release in the same
  session**. Don't let releasable work sit behind an unpublished tag.
- **Check the gap at the start of every session**, right after the community
  queue. If the last release is 14 or more days old and a user-visible change
  has landed since, or 10 or more commits have landed regardless of age, add one
  line to the queue report and propose the next version with the `release`
  skill in `.claude/skills/release/`. Then stop: Sean says go before anything is
  bumped or tagged. A rule nobody checks failed twice, once at `v0.1.3` and
  `v0.1.4` and again when `main` ran 115 commits past `v0.1.8` in 25 days.
- **A schedule backs the session check.** `.github/workflows/release-due.yml`
  runs Tuesday and Friday and opens a `release/vX.Y.Z` PR that changes only
  `__version__` when a release is due (14 or more days and 3 or more commits
  past the last tag, or 10 or more commits). Open the PR and press "Approve and
  run workflows": GitHub holds a bot PR's checks until a person does. Merging
  that PR is the approval:
  `release-tag.yml` then tags the merge commit and starts `release.yml`. If the
  tag step fails, push the tag by hand as above. To test the schedule, run
  `release-due` from the Actions tab with `force` set, then close the PR.
- **A star is not a subscription.** GitHub notifies only people who watch the
  repo with Releases selected, so each release also gets an X post and a
  Discussions announcement, drafted by the agent and posted by Sean.
- **The release step is `git tag vX.Y.Z && git push origin vX.Y.Z`.**
  `.github/workflows/release.yml` then runs the gate, builds, publishes to PyPI
  over Trusted Publishing (no stored token), and creates the GitHub Release for
  the tag with the same files and generated notes, so the repo page's "Latest"
  always matches PyPI. It refuses if the tag and `__version__` disagree.
- **Sean's PyPI token is never handled by an agent.**
- **Confirm by installing, not by reading the index page**: in a fresh venv,
  `pip install waku-agent` from PyPI, and check that `waku.__version__` matches
  and that a file new in this release is present.

## Syncing the design system

To change a token, change it in Waku Memory's frontend, commit it there, then
run `python scripts/sync_design.py <path to waku-memory-frontend>`. The script
copies `tokens.css` and `controls.css` and records their hashes in
`waku/ops/static/design/SOURCE.md`.
