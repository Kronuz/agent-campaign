# Superseded jobs: when a queued job is cancelled

A quest's queued job that no quest asking for it can use any more is cancelled, with its reason on
its record (`state.json`'s `note`). Detent's owner, 2026-11-25 (detent msg-110): "superseded jobs
should automatically be canceled; we never want to waste resources". The code is `retire`,
`superseded` and `done_with` in `scripts/campaign_tool/jobcmds.py`; the A4 replay over the job
store of 2026-11-24/25 is `docs/v3/superseded-replay.py`.

## Who asks for a job

A job's askers are the quest that queued it (its spec's campaign and quest), each quest it is
tagged for (`--for`), and each submit `submit` handed it to while it was pending (`askers/`, one
file per asker, written by `reuse.handed`). A submit with no quest is an asker too. A missing
`askers/` means none; any other read error, or a record that is not a `[campaign, quest]` pair,
means the tool cannot tell, and the job is kept.

## What a lookup answers

`done_with(job, asker)` is why one asker can no longer use a queued job, or "" while it may:

| Asker | Answer |
|---|---|
| no quest, or a quest no campaign on the host holds, or one planned or dropped | "" (never done) |
| landed quest | "quest landed" for a job queued before its final landing; "" for one queued after |
| live quest (active, review, blocked) whose journals' Evidence sections name the job | "" |
| live quest, fails-without job | evidence's own rule at the quest's head (`mutant_moved`): done once the code its mutation reverts, or its test, changed |
| live quest, other job at the head, off the head's line (a sibling, a mutant probe) or at main's code (`main_code`, a reference) | "" |
| live quest, other job queued behind its line's head on purpose (its code did not count at the head when it was queued, `ran_at` the job's `submitted`: an A/B side, a bisect step, a reviewer's run at the reviewed commit) | "" |
| live quest, other job on the head's line | "" while its code counts at the head (`placed_at`, the rule `failed_at` places failures by: its key at the head or at an ancestor `carried_ancestors` carries there); else "Q's head moved to C" |

A git error (a head whose tree git cannot read), a missing branch or an unreadable state answers ""
(keep). `superseded(job)` is the
reason when every asker is done, else "": "superseded by J" when a job just queued replaces it
(`replaces`: the same shape or tagged role at newer code), else its own quest's answer. A job with
no quest, a `--long` job and a deferred landing check (`<quest> deferred check <name> at <commit>`)
never are. `retire` looks only at the calling campaign's own jobs: another campaign's job is never
one home's to cancel.

## States and events

A job's states as this mechanism sees them, and what each event does. The head's moving is seen
only when the quest queues a job or lands: a commit alone cancels nothing.

| State \ event | its quest queues a job (`job submit`, `job rerun`) | its quest lands (`land`, `land --record`) | another quest is handed it (reuse) | an Evidence row names it | a pending job runs after it |
|---|---|---|---|---|---|
| queued, a quest's | cancelled when `superseded` (the jobs just queued aside) | cancelled when `superseded` ("quest landed") | records the asker: kept while that quest may use it | kept while named | kept while that job is kept |
| queued, no quest | never looked at | never looked at | (a quest job handed to it is kept for good) | - | - |
| queued, deferred landing check or `--long` | kept | kept | - | - | - |
| queued, another campaign's | never looked at | never looked at | - | - | - |
| retiring (claimed to cancel) | - | - | the submit waits for the verdict: handed the kept job, else queues its own | kept when named by the re-judge | - |
| running | finishes: its result may serve reuse | finishes | - | - | - |
| ended | - | - | - | - | - |

Each cancel claims the job with a `retiring` mark holding the retiring process's identity (its
pid, `boot` and start time, `pstart`, as `job cancel` claims, so a worker cannot start it in
between), then judges it again, askers and Evidence read afresh: an asker or a row recorded since
its first verdict returns it to the queue (`unclaim`), and the jobs it runs after stay. Both writes,
the cancel and the `unclaim`, happen only while `state.json` still holds that claim (`claim_holds`:
the same claimed stamp and attempt), checked and written under the job's `reaping` lock, the one
`reap` takes (`fenced`): no reaper takes the claim between the check and the write, and while
another holds the lock retire writes nothing. The claim is a claim like a runner's: retire beats its
heartbeat while it judges (`runner.beating`); the reaper takes back a claim whose heartbeat is
stale, and a lock older than the same stale limit, whoever holds them, as one unstarted attempt, and
first kills the holder when it still runs (`stop_retire`, as it sweeps a live stale runner's
session), so a stopped or hung retire never writes after it:

| Holder of a claim to cancel \ the reaper's pass | its beat is fresh | its beat is stale, lock free | it holds the lock, under the stale limit | it holds the lock, past the stale limit |
|---|---|---|---|---|
| judging, running | left alone | - (it beats) | left alone (check and write are one step) | - |
| stopped or hung, verified (pid, boot and start match) | - | killed, then the claim is requeued | left alone | killed, then the lock and the claim are taken |
| dead, or its pid reused (the start differs) | - | the claim is requeued, nothing killed | - | the lock and the claim are taken, nothing killed |

A holder the reaper cannot verify (no start recorded, another boot) reads as gone; its late write,
if it ever runs, is still fenced by `claim_holds`. A reuse
writes its asker first, then reads the job's state once any claim to cancel it with a fresh
heartbeat settles (`settled`, at most 30 s): it is handed the job retire kept, and queues its own
when retire cancelled it. Each side writes before it reads, so one of the two always sees the
other: a job a submit was handed is never cancelled under it. `land --record` retires after the landing is saved; a failure there is a warning. Each
cancel prints `superseded J (what): cancelled, REASON` and the count to the submitter's stderr;
stdout keeps only the submitted id.
