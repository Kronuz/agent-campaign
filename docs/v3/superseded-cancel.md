# Superseded jobs: when a queued job is cancelled

A quest's queued job that no quest asking for it can use any more is cancelled, with its reason on
its record (`state.json`'s `note`). Detent's owner, 2026-11-25 (detent msg-110): "superseded jobs
should automatically be canceled; we never want to waste resources". The worker does it, in its
tick, before it starts any job: it is the one process that starts queued jobs, so it is the one
that cancels them, and no other process writes a cancel. The code is `cancel_superseded`,
`superseded`, `done_with` and `watched` in `scripts/campaign_tool/worker.py`; the A4 replay over
the job store of 2026-11-24/25 is `docs/v3/superseded-replay.py`.

## Who asks for a job

An asker is a quest or one of its tasks: (campaign, quest, task), the task "" for the quest's own
line. A job's askers are the one that queued it (its spec's campaign, quest and task), each quest
it is tagged for (`--for`), and each submit `submit` handed it to while it was pending, its own
included (`askers/`, one file per asker holding `[campaign, quest, task, time]` of its latest ask,
written by `reuse.handed`).
Every path that hands a submit an existing job goes through `handed`: `job submit`, `job rerun`,
`verify` and a reviewer's run alike. A submit with no quest is an asker too. Each asker's latest
ask is its time in the table below: its recorded one, else the job's `submitted` (the queuing
asker, a tagged one). A missing `askers/` means none; any other read error, or a record of another
shape, means the tool cannot tell, and the job is kept. Each asker is read in its own campaign's
`state.json` and judged on its own line: the task's branch while the task lives, else the
quest's. One worker serves every campaign on the host.

## What a lookup answers

`done_with(job, asker, at)` is why one asker, whose latest ask was at AT, can no longer use a
queued job, or "" while it may. "The head" is the head of the asker's own line:

| Asker | Answer |
|---|---|
| no quest, or a quest no campaign on the host holds, or one planned or dropped | "" (never done) |
| landed quest | "quest landed" when it last asked before its final landing; "" when after |
| live quest (active, review, blocked) whose journals' Evidence sections name the job | "" |
| live quest, fails-without job cut from another line (`cut_from`: a revert's parent, or a main-code run's refs, not in the head's history: a side branch the head may yet merge) | "" |
| live quest, fails-without job cut from the head's line | evidence's own rule at the quest's head (`mutant_moved`): done once the code its mutation reverts, or its test, changed |
| live quest, other job at the head, off the head's line (a sibling, a side branch, a revert run as a probe; a task's job is judged on its task's line) or at main's code (`main_code`, a reference, the quest's code by ref or not; in a repository other than the quest's own, `in_repo` drops the quest's `base`, so main's code there is what that repository's main and the head share) | "" |
| live quest, other job asked for behind its line's head on purpose (its code did not count at the head the line had at AT, `ran_at`: an A/B side, a bisect step, a reviewer's run at the reviewed commit) | "" |
| live quest, other job on the head's line | "" while its code counts at the head (`placed_at`, the rule `failed_at` places failures by: its key at the head or at an ancestor `carried_ancestors` carries there); else "L's head moved to C", L the line (`fix`, or `fix--lib` for task lib) |

A git error (a head whose tree git cannot read), a missing branch or an unreadable state answers ""
(keep). `superseded(job)` is the reason when every asker is done, else "": "superseded by J" when
a job of its quest replaces it (`replaces`: the same shape or tagged role at newer code; the newest
such job queued, running or done), else its own quest's answer. A job with no quest, a `--long` job
and a deferred landing check (`<quest> deferred check <name> at <commit>`) never are.

## What a tick judges, and what the cache watches

Each tick, `cancel_superseded` looks at every queued job with a quest. `watched(job)` is what can
turn its verdict: its askers with their latest asks and, for each, its quest's record in
`state.json` (status, landings, file set) and the head of the asker's line, as the job's repository
reads it. A pass computes each such part once per key holding all it reads (the line and the job's
repository, "" for a job with no commit), so a job with no commit or in another repository never
lends its part to another. A job whose watched value is the one its last verdict was given at keeps that
verdict; any other is judged (`superseded`). A tick with nothing moved therefore judges nothing and
reads no journal. An Evidence row is not watched: a row added to a kept job changes nothing, and a
row removed keeps it until something watched moves (the safe side). A verdict is dropped once its
job leaves the queue.

| Job \ event | its quest's head moves | its quest lands (`land`, `land --record`) | another quest is handed it (reuse) | an Evidence row names it | a pending job runs after it | nothing watched moved |
|---|---|---|---|---|---|---|
| queued, a quest's | judged: cancelled when `superseded` | judged: cancelled when `superseded` ("quest landed") | its ask recorded: judged again, kept while that asker may use it from that ask | kept, when judged | kept while that job is kept | its last verdict stands |
| queued, no quest | never looked at | never looked at | (a quest job handed to it is kept for good) | - | - | - |
| queued, deferred landing check or `--long` | kept | kept | - | - | - | - |
| running | finishes: its result may serve reuse | finishes | - | - | - | - |
| ended | - | - | - | - | - | - |

`job submit`, `job rerun` and `land` cancel nothing: they record what they did (the job, the head,
the landing), and the worker acts on its next tick. A queued job means a worker lives (it exits only
with nothing queued or running), so no command needs to start one.

## A cancel

A superseded job is cancelled in one step of the worker's tick, never judged while claimed:
1. Its askers are read, then it is judged afresh (its Evidence read now, whatever the cache said),
   so a row written since the tick's first verdict keeps it.
2. It is claimed from the queue (the `claim` mkdir a skip, a runner and `job cancel` take: no other
   process can take it meanwhile) and finished "cancelled" with its reason at once.
3. Its askers are read again. One recorded since step 1 returns it to the queue: the queued state it
   had, the claim removed, a note "kept at T: asked for as it was cancelled". The next tick judges
   it with that asker. So does a pending job queued after it since the tick listed the jobs
   (`waiters`), with the note "kept at T: W, queued since, runs after it"; the next tick judges W first.

The cancels take the jobs newest submission first, so a waiter comes before the jobs it runs
after (`--after`), and a waiter kept at step 1 or 3 keeps them queued. A reuse (`reuse.handed`) writes its asker
first, then reads the job's state: a cancelled job is not handed, and the submit queues its own.
Each side writes before it reads, so one of the two sees the other: a job a submit was handed is
never left cancelled under it. Residuals, each in the microseconds between steps 2 and 3:
1. A reader that lists the store sees the cancel (a `wait` on that job returns it cancelled; the
   job then runs for the submit that asked).
2. A submit that reads the state there gets no job and queues its own, while the worker requeues
   the old one for that same ask: one duplicate run, no job lost, nothing finished twice.

A rewritten line (an amended or rebased quest or task branch) keeps every queued job and mutant
cut from the old line until its quest lands: they are off the new line, so a head move tells
nothing about them. A dropped quest's queued jobs are kept too.

A pass reads each quest's Evidence once, at its first cancel: a row written later in the same pass
does not save a later job of that quest.

The worker holds no claim beyond that step and never signals a process: a running job is never
cancelled, and no command is killed by a cancel. Each cancel is printed to the worker's log
(`superseded J (what): cancelled, REASON`), and the to-do note of a journal that waits on jobs names
the cancelled ones with their reasons (`todo.jobs_note`: "N jobs cancelled: J (REASON)").
