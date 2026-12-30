# Runner hygiene

How a job's processes end with it, and how a runner, a slot and a `start` recover from half-made
state. Code: `scripts/campaign_tool/runner.py` (`job_mark`, `marked`, `sweep`, `attend`, `stalled`,
`reap`, `clear_tree`, `no_cwd`), `quests.py` (`half_made`), `jobs.py` (`finish`, `_job_dirs`).

## A job's processes

Every process of job J carries `CAMPAIGN_JOB_<J>=<store>` in its environment, `<store>` being the
job store J lives in (`jobs_dir`): the runner sets it in the environment its build and command start
with. A process that leaves the job's session (setsid, a double fork, a daemon reparented to init)
keeps it. Marks of nested jobs pile up, one variable per job, so an outer job's end also reaches an
inner job's leftovers.

A worker or runner that `spawn` or `detach` starts serves every job of its store, never the job that
started it: both drop the marks whose value is that store (`unmarked_env`). A job whose command
submits to its own store (`campaign job submit`, `campaign wait`, starting the worker when none is
up) so leaves other jobs' runners alive at its end. A suite's private store (its own
`CAMPAIGN_JOBS`) keeps the outer job's mark: that worker dies with the job running the suite.

| Event | Who stops the job's processes | Found by |
|---|---|---|
| Build ends (any exit, cancel, deadline) | runner, `sweep` | session, then mark |
| Command ends (exit, cancel, quiet's or the runner's deadline) | runner, `sweep` | session, then mark |
| Runner dies (stale heartbeat) | `reap` | its session when its leader is gone or still the runner; mark always |
| Runner stalls (`stalled`) | `reap`, which kills the runner too | the same |

A traced job (Linux: `strace -f` records its reads) has one more follower of its processes: the
tracer follows every process the command starts, whatever its session or mark, the store's worker
and other jobs' runners included, and it ends only when they all have. Being traced is no ownership.
The traced shell writes `ended` (its pid, its tracer's, the command's exit) when the command ends;
`attend` then kills a tracer still running (`idle_tracer`, seen on two beats in a row), which
detaches its tracees and leaves them running, and `sweep` stops the job's own as on any platform.
The job's exit is the command's, read from `ended` by the shell that runs the tracer (`TRACED`).
Neither that shell nor the traced script's (`traced_script`) writes its notice of a process dead by
a signal into the log (`unnoticed`), and the command starts on the line it does untraced, so a
traced crash, of the script's shell or of a child it runs, gives the note an untraced one does
("the test crashed: SIGSEGV"): `crash` reads the exit, -N or 128+N alike, not the raw exit. A
trace cut this way is incomplete (`strace_paths`: "the trace ends before every process exits"), so
the job keeps whole-tree identity.

`marked` reads only this user's processes: `/proc/PID/environ` on Linux, and on macOS each
process's KERN_PROCARGS2 block in-process (`darwin_environ`: libproc lists the pids, sysctl copies
each environment), else `ps -U -e`. It skips its own process. On this host, with about 800 processes,
it takes about 40 ms a call, under the 50 to 80 ms of the `ps -A` session scan beside it (`ps -A -ww
-E` took 0.7 to 1.2 s and printed 5 MB). `sweep` scans again only after it signalled something, and
waits for what it signalled to go, up to its grace, rather than the whole grace.

## A stalled runner

A runner is stalled when its job is running and started (`started`: its command's turn, admitted
to its hold when it has one), it is alive on this host and boot, it started more than its minutes
plus `CAMPAIGN_HOLD_WAIT_SECONDS` (two hours) ago, and its session holds nothing but the runner and
`git cat-file --batch` helpers (the tool's own object reader). Quiet runs in the runner's session
while it holds or waits for a hold, and so do the build and the command, so any of them is a sign of
life. Its heartbeat is not: the runner beats while it waits for a slot lock. `reap` treats a stalled
runner as lost: it stops its processes and requeues the attempt, or interrupts it past its retries;
its note says "stalled N minutes past its start".

A job waiting for the worker to admit it to its hold (phase `build` or `built`, no `started` yet) is
never stalled: that wait is the worker's queue, and its one bound is `CAMPAIGN_WAIT_MAX`. A job the
planner starves there is the planner's to fix, not reap's.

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
