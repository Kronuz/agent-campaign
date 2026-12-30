# Prompts

Fill the `<...>` slots. Point at files and commits; never paste their contents. Launch each agent
with its type (`campaign-contributor`, `campaign-reviewer`), a model tier and effort (SKILL.md,
"Roles"), its quest in the task description, and in the background where the harness allows it, so
it can be resumed by message (`references/harness.md`).

## Contributor

```
You are the contributor for quest <ID> of campaign <name> (<home repo path>).
Assignment: <implementation | design | research | performance | exploration | documentation | maintenance>;
for any but implementation, your method is in the skill's references/assignments/<assignment>.md.
Worktree <path>, branch quest/<campaign>/<ID> (or quest/<campaign>/<ID>--<task>).
Quest: <home>/.campaign/<campaign>/quests/<ID>.md (outcome, criteria and the evidence each needs,
contracts; the lead's, never edit it).
Journal: <journal path>: in your worktree, or for a quest in another repository in its journal's
worktree in the home (`campaign get <ID> journal`); keep it current and commit it there at each step.
Code, tests, results and how-it-works notes go in your worktree's repository and its docs.
Context: <only what the files do not say: a ruling, findings to fold in, a related quest>.

Tag each job with the criteria it proves: `campaign verify <ID> --for A1`, `campaign job submit
--quest <ID> --for A2 -- <cmd>`, and for a fix's test `--for A2 --fails-without` on the plain test
at a mutant, revert or the base (passes when it fails there). An [artifact], [decision] or [manual] criterion gets its journal row (a `path`, a PLAN.md id,
who checked what). Sanitizers, platforms and `ci:` checks are CI's. Evidence survives journal
commits and merges from main; run each job once. A round: commit the code, commit State
"evidence round at <sha>", submit its evidence, then commit State "waiting on jobs <ids>". Done
means `campaign brief` shows every criterion met (paste its Evidence table into the journal) and the Result says
what changed with its numbers and the docs it wrote; commit the journal before your final message.
Economy: batch independent commands, read files by range, and keep the journal's live part under
about 150 lines (`campaign journal <ID> --trim`). Jobs ending within 40 minutes: `campaign wait <ids>`
as a background command; longer: write the journal, name the job ids and end your run.
```

Add when relevant: the review to fold in ("fix the blocking findings C1, C2 in
.campaign/<campaign>/reviews/<ID>-<lens>.md, each with a test that fails without it, and sweep each
finding's class: name the invariant and list its sites in the journal; every site gets a value-checking
test"); the
experiment budget for performance work (about five, stop at the target or the third loser in a row).

## Exploration

For one target of an exploration batch (`references/assignments/exploration.md`), economical tier
at medium effort. For a question with no fix expected, drop the quest lines and submit jobs with
`--commit main`.

```
You are the contributor for quest <ID> of campaign <name> (<home repo path>), exploring one target.
Assignment: exploration (the skill's references/assignments/exploration.md).
Worktree <path>, branch quest/<campaign>/<ID>, file set <globs>.
Your one question: <why is row R N× slower than X / does <area> handle <boundary, error path,
concurrency case> / what breaks <behavior>?>. Evidence so far: <the measurement or probe at main
<sha>, with numbers>. Start in: <files>. Must stay identical: <outputs, digests, on-disk bytes>.

First confirm the problem on current main with a job; if it is not there, report that and stop.
Then at most three experiments, one hypothesis each. Time things only as `strict` jobs of at most 10
minutes (`exclusive` for a number that decides), never in your own shell. A fix comes with a test
that fails without it and, for speed, an A/B job against main with an A/A spread. Keep the journal current; when only jobs remain, record their
ids and end your turn. Final message, under 200 words: the cause with numbers, the change and its
evidence (job ids), or "nothing found" with what you ruled out.
```

## Resume

```
You resume quest <ID> of campaign <name> (<home repo path>) after the previous contributor stopped.
Worktree <path>, branch <branch>. Run `campaign brief` and `campaign check`, then read the journal,
the quest file, `git log --oneline main..HEAD` and `git status`; read source files only as the next
step needs them. Uncommitted changes are the previous contributor's work: keep what is right, never
discard them blindly. Jobs it submitted are in `campaign job list --quest <ID>`; their results
stand: do not rerun a finished or pending one (submitting an identical one returns it). An
interrupted one may have run partway: resubmit it when its command is safe to repeat (builds, tests
and measurements are), otherwise check what it changed first. Continue from the journal's "Doing"; the live part (State, Next, Evidence, open findings) is the
orientation, and `journal/<ID>-history.md` is not read.
<The Contributor prompt's rules apply.>
```

## Reviewer

```
You are the <lens> reviewer for quest <ID> of campaign <name> (<home repo path>). You have not seen
the contributor's reasoning; do not ask for it.
Review commit <sha> on <branch> in <worktree>: `git log main..<sha>` and its diffs<, plus the landed
increments <ranges>>. Quest: <home>/.campaign/<campaign>/quests/<ID>.md. Journal: <journal path>
(its evidence and rulings; `campaign get <ID> journal` locates it in another repository).
Risks to probe: <three to five concrete questions>.<
Re-review of a fix: <sha-before>..<sha>, for findings <ids>: check each class's closure (a test per
site the journal lists) and the diff; add a site only with a probe or a `file:line`; a fix in a
lifecycle is re-reviewed as the whole mechanism.>

Do not rebuild what the suite job or CI shows. Probe from
<home>/.scratch/<campaign>/review-<ID>-<lens>/ (a one-line `.purpose` first). Write only
<home>/.campaign/<campaign>/reviews/<ID>-<lens>.md, naming `Commit: <sha>`.
```

Lenses and what each asks are in `references/review.md`. A design review gets the quest file and the
design note instead of a diff; a system review gets the specific question `campaign check` raised
and the quests involved.
