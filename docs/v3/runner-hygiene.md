# Runner hygiene

How a job's processes end with it, and how a runner, a slot and a `start` recover from half-made
state. Code: `scripts/campaign_tool/runner.py` (`job_mark`, `marked`, `sweep`, `stalled`, `reap`,
`clear_tree`, `no_cwd`), `quests.py` (`half_made`), `jobs.py` (`finish`, `_job_dirs`).

## A job's processes

Every process of job J carries `CAMPAIGN_JOB_<J>=1` in its environment: the runner sets it in the
environment its build and command start with. A process that leaves the job's session (setsid, a
double fork, a daemon reparented to init) keeps it. Marks of nested jobs pile up, one variable per
job, so an outer job's end also reaches an inner job's leftovers.

| Event | Who stops the job's processes | Found by |
|---|---|---|
| Build ends (any exit, cancel, deadline) | runner, `sweep` | session, then mark |
| Command ends (exit, cancel, quiet's or the runner's deadline) | runner, `sweep` | session, then mark |
| Runner dies (stale heartbeat) | `reap` | its session when its leader is gone or still the runner; mark always |
| Runner stalls (`stalled`) | `reap`, which kills the runner too | the same |

`marked` reads `/proc/PID/environ` on Linux, `ps -E` on macOS (`-e` on the BSDs); it skips its own
process. It runs once per step's end, not per tick.

## A stalled runner

A runner is stalled when its job is running, it is alive on this host and boot, it was claimed more
than its minutes plus `CAMPAIGN_HOLD_WAIT_SECONDS` (two hours) ago, and its session holds nothing but
the runner and `git cat-file --batch` helpers (the tool's own object reader). Quiet runs in the
runner's session while it holds or waits for a hold, and so do the build and the command, so any of
them is a sign of life. Its heartbeat is not: the runner beats while it waits for admission or a slot
lock. `reap` treats a stalled runner as lost: it stops its processes and requeues the attempt, or
interrupts it past its retries; its note says "stalled N minutes past its claim".

## Requeues keep voids

`voids` counts the attempts quiet voided. A requeue by `--retries` (`finish`) or by `reap` carries
it, so `CAMPAIGN_VOID_RETRIES` bounds the job's voids in all. A `job rerun` is a new run and starts
at none.

## Slots and starts

A slot that is no work tree git knows is removed whole before `git worktree add` makes it again:
`clear_tree` clears ACLs (`chmod -N`, `setfacl -b`), the user-immutable flag and missing owner
permissions on directories when a plain removal fails, and the job fails with the reason when even
that cannot remove it. A job's own checkout (`d/src`) is removed the same way.

`campaign start` finding the quest's worktree (or its journal worktree in the home) already there
removes it and its branch when an interrupted start left them: the worktree registered on the
quest's branch, no change but files its checkout never wrote, and the branch with no commit off
main. Anything else stays, and `start` names why.

## --build and --cwd

A `--build` runs at the checkout's (or slot's) root; the command runs in `--cwd`. So a `--cwd`
inside a directory the build makes works, and the directories a build names are read from the root
(`_job_dirs`). A `--cwd` that is still no directory when the command would start fails the job,
exit 125, its note naming the directory.
