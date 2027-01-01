# Host: jobs, quiet and the tools

How machine work runs. Rules about when to use what are in SKILL.md; this is the mechanics.
`campaign help COMMAND` and `quiet help COMMAND` document each command.

## Install

`install.sh` links the skill into `~/.agents/skills/campaign` (and `~/.claude/skills`), the tools
`campaign`, `quiet`, `pace` and `report` into `~/.local/bin`, the agent types into
`~/.claude/agents` when Claude Code is installed, and generates the Copilot and Codex agent files
for the harnesses installed. It replaces only links into a campaign checkout and dangling ones;
anything else in the way is reported and kept. `--dry-run` prints what it would change, `--check`
reports what is missing, `--uninstall` removes only what it linked and generated. Without it, run `python3 <skill>/scripts/campaign.py` and `python3
<skill>/scripts/quiet.py` directly. `campaign` needs only `python3` (3.9 or newer) and `git` (2.31
or newer).

## Jobs

```sh
campaign job submit [--quest ID [--for A1,A2 [--fails-without]]] [--commit REF] [--ref NAME=[PATH@]REF] \
    [--cwd DIR] --level none|light|strict|exclusive --minutes N [--long REASON] [--priority P] \
    [--after JOBS] [--build CMD] [--cpus N] [--env K=V] [--inputs NAME=GLOBS] [--task T] [--repo PATH] \
    [--slot NAME] [--fresh | --keep] [--retries N] [--what TEXT] [--force] [--sync] -- CMD
campaign verify ID [--for A1] # the quest's gate checks at its branch head (--all: deferred too)
campaign verify ID --deferred # a landed quest's deferred checks, again on main
campaign wait [JOBS | --quest ID | --commits] [--any] [--timeout S]   # exit 0 all done, 1 a failure, 3 timeout
campaign job list | show J | log J | cancel J
campaign job rerun J... [--commit REF] [--minutes N]   # same jobs at the quest's head; a mutant or --fails-without job needs --commit
campaign usage [--json]       # agent runs and jobs per quest, role and assignment
```

- **Identity.** A job runs at the commit resolved when it was submitted, in a fresh detached
  checkout under `$CAMPAIGN_JOBS/<id>/src` (default `~/.scratch/campaign/jobs`), never in the
  agent's worktree. Extra commits, of this or another repository, are checked out at
  `$JOB_REF_<NAME>`. `$JOB_OUT` is the attempt's output directory; `$JOB_SRC` the working directory.
- **Environment.** A job inherits the worker's environment, then the campaign's `campaign config
  env=NAME=VALUE,...` (read when it runs, so queued jobs follow a change; e.g.
  `CMAKE_GENERATOR=Ninja` where a project builds only with Ninja), then its own `--env`. Campaign
  settings stay out of the key.
- **Reuse.** A job's key is the host, the toolchain fingerprint (`uname`, compiler and interpreter
  versions on the submitter's PATH, plus the output of `$CAMPAIGN_FINGERPRINT`), the repository, the
  code (each commit's tree without `.campaign/`), refs, command, directory, level and `--env`. An
  identical job that is pending or succeeded is returned (`--force` reruns), to every submitter:
  each submit a pending job is handed to is recorded (its quest and task), with when it asked. A
  quest's queued job nobody can use any more is cancelled by the worker within a tick of the move
  that makes it so (its quest's head moves, or it lands), its reason on its record ("superseded by
  J", "Q's head moved to C", "quest landed"): every quest that asked for it is done with it (its
  code no longer counts at that quest's head by evidence's rules, or the quest landed after its
  latest ask), no Evidence row cites it and no kept pending job runs after it. Each asker is judged
  by its own campaign's record, on its own line (its task's while the task lives). A running job, a
  job with no quest, a `--long` job, a deferred landing check and one whose askers cannot be read
  never are; a job cut from another line than its quest's head (a side branch, a sibling, a mutant
  whose parent is off the line) only once the head takes that line or the quest lands; a run at
  main's code (a reference), or one asked for behind its quest's head on purpose at its latest ask
  (an A/B side, a bisect step, a reviewer's run), only when its quest lands. A submit that reads a
  cancel in the instant before the worker rereads the askers queues its own job while the worker
  requeues the old one: one duplicate run (docs/v3/superseded-cancel.md). A passed job also
  counts wherever every tracked file in its read set holds what it held, and across up to 40
  first-parent commits, whatever jobs it ran after, each changing only documentation (prose:
  `*.md`, `*.mdx` and `*.rst` in any folder, `*.txt` under `docs/`, `site/` or `website/`; outside
  `tests/` and `bench/`, never a build file or `requirements*.txt`) the job does not read
  (`job_reads`: its command and its `--build` neither name it nor name or enter a folder above it
  (`cd`, `pushd`, a tool's `-C`, `--cwd`), and its `--inputs` do not match it; the files beside a
  script they name or a folder they enter are read, not the `*.md`, `*.mdx` or `*.rst` write-ups
  there; declared `--inputs` replace both the entered folders and those files) and no `tested_docs`
  glob matches (`job_code`); scripts, data and site source under `docs/` are code, or, for a quest,
  a merge from main whose changes touch none of the quest's files or own changes nor a file the job
  reads (`job_reads`: what its command and `--build` name and what lies under it; the folders they
  enter and the files beside them or beside a script they name, unless the job declares `--inputs`,
  which replace both; its `--inputs`; the build files), with or without `--inputs`, at any level. A
  strict or exclusive job with `--build` and no `--inputs` reads every path but documentation:
  nothing at the landed commit backs a measurement, as CI backs a test, and any compiled change can
  move it. The build-test, a gate check without `--inputs`, counts by neither read set nor merges
  unless `ci=github`, whose run at the exact head tests the merge. Upgrading `campaign` can change
  keys: run `campaign verify` again. What the key does not see is the submitter's to name:

  | Input | How it enters the identity |
  |---|---|
  | code, command, toolchain, host | the key |
  | a dataset version, a download, a feature flag | `--env NAME=VERSION` |
  | installed libraries, a service, the network | `$CAMPAIGN_FINGERPRINT` (e.g. `brew list --versions`), or `--force` |
  | a measurement | the key; a strict or exclusive job holds A and B (`--ref base=`), so its result stands for that code, host and toolchain |
  | files outside the checkout | a `--quest` job's key holds the bytes of files its command names in jobs, worktrees or `~`; `submit` warns: build them in the job |
- **Tags** (`for.json`). `--for A1` records that the job proves criterion A1 of its quest by
  passing; a later run of the same job (same command, level, directory, environment) carries the
  tag, and `land` reads the newest that counts at the head. When a merge from main voids them,
  `land` reruns those the criterion's journal row cites (or a run of a cited job's command), every
  stale one when the rows cite none of them. `--fails-without` marks a test run where the fix is
  missing (a mutant, one commit on the head, or the base): the flag owns the inversion, so give the
  plain test, not `! test`. The job counts only when its `--build` built and its log shows a test
  that ran and failed (a line starting `FAIL` or `FAILED`, a runner's failed test, a failed
  `CHECK(`, an assert, a sanitizer report, a crash); anything else, a timeout alone included, reads
  "its log shows no failed test", so a harness prints `FAIL <what>` first on its line for a check
  that fails. Jobs recorded before the flag inverted keep their rule (command exits 0). Submit
  refuses both tags for one criterion. Otherwise a criterion counts the gate check its text names,
  or the journal's Evidence rows.
- **Read sets** (`reads.json`). A `none` or `light` job on Linux runs under `strace -f`
  (`$CAMPAIGN_STRACE` names another, `""` none); if it passes and the trace ends cleanly, its read
  set is every tracked file its processes touched, with its mode, and every path name. Any other
  job keeps whole-tree identity.
- **Input-scoped checks.** `campaign new|set ID --inputs NAME=GLOBS` scopes the quest check NAME (an
  empty GLOBS clears it): its jobs' code is then the blobs matching GLOBS, the build files
  (`BUILD_FILES`) and every path or folder its command names. One resolver names them (`jobs.walk`),
  and it simulates no shell: each word resolves against the root and every folder the command enters
  (the spellings above), wherever the word stands, and nothing leaves a folder (`popd`, a subshell's
  end), so `cd harness && (cd sub && make) && sh run.sh` names harness/run.sh: the set over-reads,
  never under-reads. Under it lies a floor: a path whose text the command holds, whole or as written
  from a folder it enters, is named wherever it stands in a word (`${RUN:-harness/run.sh}`, a path
  in a quoted list, a URL), that file alone, while `walk` alone says which folders are read whole
  and which files beside them. A `cd` that starts its command enters its folder without naming it;
  any other (`make -C x`, `echo cd x`) names it too, so it is read whole. A module the command runs
  by id is named too (`run.py test_x`), not the rest of those folders or its script's. A path with a
  variable or a glob in it names the folder before that part (`cd harness/$X` reads harness/ whole),
  and nothing when its first part holds one (`cd harness$S`, `cd harn*`). A path from outside
  (`$JOB_SRC/tests/x.py`, `/abs/repo/tests/x.py`, `~/x`) names each of its tails (tests/x.py, x.py),
  and a `cd` to one enters each. `.` names the folder entered, and at the root nothing: `ruff check
  .` reads what `ruff check` does. A command that may be in more than 64 folders (seven `cd`s) names
  the root, so everything is read. A job at an older commit with the same inputs is then the same
  job (`verify`: "its inputs are unchanged since ..."). Adding or narrowing inputs needs `--weaken`,
  and a quest keeps the build-test, a gate check without them. GLOBS name everything the command
  executes: a binary the job builds, by its sources, and the helpers beside its script it sources or
  imports, since `--inputs` replace the script's siblings.
- **Slots.** `--slot NAME` reuses one checkout per name for incremental builds; its tracked files
  are verified clean at the job's commit before every run (build outputs stay), and one job uses it
  at a time: a job starts, from the worker or `--sync`, only while no running job names its slot
  (a built drain keeps its slot while it waits for its hold), in any campaign; the runner holds the
  slot's lock (`NAME.lock`, an `flock` the kernel drops when the runner dies). A runner that finds
  the lock held by something outside the job records waits for it until the job's cancel or
  `CAMPAIGN_WAIT_MAX` (24 h), then ends `cancelled` or `timeout`, exit -1, holding nothing. `campaign verify` and every
  `job submit --quest` job use the quest's slot (`<campaign>-<quest>`, `@<repo>` in another
  repository) but for critical quests, `--slot`, `--fresh` and `--keep`: a job waits for it, so it
  finds the quest's build, and a drain waiting for it blocks no one. Landing removes the quest's slots. A slot
  that is not a work tree git knows (its `.git` names an admin dir that is gone, as a killed `git worktree
  add` leaves it, or that names another tree), or whose reset fails (what a killed add left), is made
  again under its lock, its stamp with it, and the job's log says why; a registration a killed add left locked at a slot's path is replaced. A slot's `--ref NAME` checkouts live at `slot/ref-NAME`, one path for every job
  there and reset to the ref per job (a build dir configured from `$JOB_REF_NAME` stays valid);
  without a slot they live under the job's own directory. A slot job builds against the FetchContent
  pins its commit names: before it runs, the runner removes each FetchContent override an earlier
  configure left in the slot's build caches (`FETCHCONTENT_SOURCE_DIR_<NAME>`, `_TRY_FIND_PACKAGE_MODE`,
  `_FULLY_DISCONNECTED`, `_UPDATES_DISCONNECTED[_<NAME>]`), so the configure sees a fresh tree's
  defaults and a job that wants one sets it again (a removal that fails ends the job unprepared, 125,
  its command not run); a job that sets other cache values sets them on
  every run, or uses `--fresh`. `job submit` prints the parsed command
  and options to stderr, and warns when a submit flag such as `--ref` follows `--`.
- **A job runs on its own code's build.** Before a job builds or runs in a slot, the runner adds a
  line to the slot's stamp (`NAME.commit`), CODE being the code tree reuse keys, of its commit and
  `--ref` commits, so a `.campaign/`-only commit is the same code, and logs the last line it found, so
  every result traces to the outputs it ran on. The stamp is kept per build directory (`build`,
  `build-*`, `build_*`; a name with a file's extension, `build-asan.log`, is a file). What a job reads
  and builds comes from its `--build` and command (`jobs.job_dirs`); what it writes is observed. A line
  is one of three kinds:
  - `JOB CODE`: a job that may write every directory. The runner writes it before the job runs; at the
    job's end it is replaced, so one left is a running job, a runner that died, or a slot stamped
    before directories. It leaves no directory complete, so it moves every named directory D at any
    code (and the whole slot of a job naming none, at other code): every reader of D refuses it, and a
    complete build of D by the reader's chain (at its code, when it has none for D) clears it.
  - `JOB CODE<TAB>writes=D,... reads=D,...`: a finished job. At its end (any exit, still under the
    slot's lock) the runner walks each build directory at the slot's root, digesting every entry's
    path, size, mtime, ctime and inode (ctime catches `cp -p` and `touch -r`, which keep mtime), and
    writes the directories whose digest changed since the job's start plus those its `--build`
    vouches for (a vouched build that changes nothing still writes D); a build its command names that
    changes nothing (`ninja -C D` beside a reader) moves no chain. The walk reads D whole when it lists
    every directory under D and every entry is a regular file, a directory, a FIFO or socket, or a
    symlink resolving inside D but not under `D/Testing/` (seen through its target); anything else, a
    symlink at the slot's top included, leaves D to the text's prediction, and a slot whose root cannot
    be listed keeps the ALL line. A digest misses a rewrite that keeps size and inode and lands in the
    same timestamp tick as the file's previous change (ticks of 1-2 s on HFS+ and FAT). The walk sees
    no file outside the build directories, so a job whose text may write every directory keeps `.` (the
    rest of the slot): it moves the chains naming no directory, and no other. A reader that leaves
    files in D writes D; one named exclusion,
    `D/Testing/` (ctest's own logs), is left out of the digest, as no output a reader runs lives there.
  - `outside-JOB none`: writes no job made. The digests at a job's end are kept beside the stamp
    (`NAME.digests`); at the next job's start, each directory whose digest moved since, removed ones
    included, gets this line, as does a directory changed by a job without a line of its own (refused,
    or its prepare failed). Every reader of it, at any code, refuses (a named reader of a removed one
    as gone) and prints the remedy: a complete build of D by the reader's chain (at its code, when it
    has none for D), which clears it. A chain naming no directory refuses it too ("slot moved"); a new
    run of the build that chain follows clears it.
    A write between jobs behind what the walk cannot read gets no line: no job, so no prediction.
  - The text's prediction of what a job writes still orders the worker's queue and picks the builds a
    job runs on (`guards`); the stamp holds what the job wrote where the walk sees.
  - The threat model: stamps guard honest mistakes (a stale tree, a forgotten build, a job at other
    code moving the slot), not shell written to defeat them. The recogniser is no sandbox; the first
    three forms under "Forms it accepts but does not constrain" below pass it and break a stamp.
  - The recogniser fails closed: what it does not fully understand vouches for nothing in a `--build`
    and may write every directory in a command. It takes operators only from unquoted text, and does
    not understand a word holding `#`, a backslash, an expansion other than a double-quoted `$PWD`, or
    an unquoted glob or brace; a comment, a backtick or a nested substitution leaves the text unparsed.
  - Only a `--build` vouches for D as built at its code, and only when its whole text is simple
    commands joined by `&&` (one outer `sh -c` unwrapped, a redirection to a file allowed) in which
    `cmake --build D`, `ninja -C D` or `make -C D` is followed only by the words below, and is
    preceded only by configures, mkdir and build verbs; any other program stops the grammar there,
    any other operator vouches for none, and submit says so. A build verb anywhere else (the
    command, a `--build` outside that grammar, after a `cd`) writes D, vouching for none, and is no
    read of D; a configure (`cmake -B D`) writes D too.
  - The vouching shape: `--build 'cmake -S . -B build -G Ninja && cmake --build build'` (or ending
    `ninja -C build`, `make -C build`). D is a top-level directory of the slot named `build`,
    `build-*` or `build_*` (`./build/` too, not a file name such as `build-asan.log`); `.scratch/build`
    and `build/sub` vouch for nothing. The words after D are each optional: `-jN`, `-kN`,
    `--parallel N`, `--config C` and the target `all` or `--target all`. `cmake --build build -j8`
    vouches; `cmake --build build -- -k 0` and `--target foo` do not.
  - A job is silent about a directory it does not name only when every program it runs is one the
    tool knows (the build verbs, a configure, ctest with only its options that run tests, mkdir, the
    coreutils that write no file, a binary run from a build directory by a path without `..`); any
    other program, a build verb naming no directory, and a job naming none may write every directory,
    so it moves every chain at other code.
  - A job that creates D (`mkdir D`, or a configure of D) in a slot that does not hold D builds D at
    its code; in a slot that holds D, a mkdir into D reads it.
  - A recognised mention of D makes the job a reader of D, checked before it runs: `cd D`, an
    option's argument (`--test-dir D`, another tool's `tar -C D`), a redirection into D, `mkdir`, a
    path (`D/...`, `./D`, `$PWD/D`, `../D`), `=D`. A bare positional argument of another program
    (`./ab.sh build`, `npm run build`) is opaque. A text the tool cannot parse reads every directory it
    mentions and may write every one.
  - The limits: a reader reached through a script or variable (`./test.sh`, `B=build; ctest
    --test-dir $B`) is unchecked; a path through a symlink is read as written; a program under a
    `build*` directory that is no build tree (`build-aux/`) is read as a binary of it; a `build*` name
    that is not a build tree (a corpus directory) has no build-verb remedy, so its reader runs
    `--after` a job that makes it at its code. On a case-insensitive volume a build directory spelled
    in another case (`build-Debug` for `build-debug`) is another name to the stamp: a job writing one
    does not move a chain naming the other.
  - Forms it accepts but does not constrain: the first three break a stamp; the last four mislead
    only the prediction, as the end walk records what they wrote:
    - `sh -c` and `dash -c` text is read by bash's rules: under dash, `ninja -C D &>f` runs the build in
      the background, so the job passes at once and vouches D whatever the build does.
    - A program before the build verb is checked by name only: `make -C D -t && make -C D` touches every
      target and vouches stale objects, and `tools/ninja` or `./scripts/cmake` passes as the real one.
    - A redirection's file is unchecked: `ninja -C D 2>D/build.ninja` empties the manifest, ninja finds
      no work, and D is vouched with stale objects.
    - A program is known by its basename: `./test`, `scripts/ctest` or `tools/echo` counts as known, so a
      repository script may write any directory while the job stays silent.
    - Assignments, `env` and `export`, `local`, `read`, `set`, `unset` pass as understood: `PATH=scripts
      ctest ...` runs a repository script as ctest, and the job stays silent.
    - A binary of D after `cd X` or `PWD=X` runs from `X/D`, yet counts as D's own, so the job stays
      silent about what it writes.
    - A heredoc body is lexed as shell text: a quote in one body pairs with one in a later body, so the
      command between them reads as a quoted argument of a known program.
  - A slot's stamp has a line per job that ran there: the job, the code of the slot's sources at its
    end (its commits; with a digest of the uncommitted changes to tracked files when the tree is
    patched, which is no job's code), the build directories it wrote, as observed, and those it left
    complete. A directory's stamp is its last writer's line.
  - A directory is complete when its build tool reports nothing left to do on the slot's sources:
    `ninja -C D -n` prints "no work to do", or `make -q -C D` exits 0. A directory with neither a
    build.ninja nor a Makefile is never complete, nor is a CMake Makefiles tree (`make -q` exits 1
    right after `cmake --build`). A one-target build (`ninja -C D xapiand`), a configure alone or a
    script that left work leaves D incomplete.
  - Who may run on D: a job runs on a build directory it names, or that a build it runs `--after`
    built, only when D's stamp, its last writer's line, left D complete at the job's code (or at code
    differing only in docs and `.campaign/` files), that writer is in the store and passed its
    `--build`, and D exists. When the job runs `--after` a build that may write D (at its code, in
    its slot), the writer must be such a build: equal code is not enough, since a configuration
    (flags, environment, untracked inputs) is not code, so a job outside the chain that wrote D
    moves it, at the job's code and complete too. The chain is closed over `--after`: a build that a
    build of the chain ran `--after`, writing a directory the job names at its code, is of it too, so
    a job `--after` a suite that ran `--after` the build of D runs on that build's D. A job that runs
    after no build of D names no configuration and takes any complete build at its code. A job that
    builds D whole itself (its `--build`, or the build its command begins with) asks no stamp of D. A
    job that names no directory and runs after no build runs unchecked; one that names none after a
    build that left none complete runs while no job at other code wrote in the slot since.
  - A job at its code, queued or running ahead in its slot, that it runs `--after` or that may
    build D answers `job submit`'s check for D, D made yet or not: claim reads the stamp when the
    job runs.
  - A refused job is not queued by `job submit` ("Claim would refuse it, so it is not queued"),
    ends 125 without running its command at claim ("The command did not run", in its log and in
    `status`), and is refused by `job rerun` while it would end 125 again. Each says, from one
    table, every refused directory, its stamp ("build directory D in slot S is stamped at X by J,
    complete" or "incomplete (`ninja -C D -n` reports work left)") and only the remedies after
    which the job runs:

    | Cause | Remedies |
    |---|---|
    | "slot moved: built at X by B; K at Y ran since": a build it runs `--after` held D, and a later job wrote it | `campaign job rerun JOB`, which builds B again; or the two below |
    | "slot moved: ... the slot holds no stamp of it" | `campaign job rerun JOB` |
    | complete at its code by J, "which is none of the builds this job runs --after, directly or through them, and none of those left it complete" | submit it `--after J`; or the two below |
    | never built, incomplete, at other code, its writer failed or gone from the store, or D is gone | submit it with a `--build` that builds D whole, ending `&& cmake --build D` (or `ninja -C D`, `make -C D`), or begin its command with that build; or submit it `--after` a new build of D at its code that leaves it complete |
    | any of these on a Makefiles tree | the job's own `--build` or leading build alone: no other build leaves the tree complete |

    Nothing reruns on its own. A job naming no directory whose slot moved has the rerun alone. A
    mutant building only its own `build-mutant-*` directory moves no chain.
  - A slot build's first submission may reuse a copy built in another checkout or slot (one no job
    there runs after), which holds nothing in this slot and guards nothing: `job submit --force`
    builds it in the slot. A job at other code `--after` a build (a mutant after its gate), or after a
    build of directories it does not name, is ordered, not guarded. `job rerun` of a job moved to new
    code reruns its passed slot builds there; it drops a build that failed and keeps one still running
    at its old code, so after a failed or running build use `job rerun B S`. A job with other
    `--ref`s than its build is other code.
  - A passed job that ran `--after` a job B in its slot (B at any code) is a result only if nothing
    moved a directory it runs on between B and its start, its own prerequisites aside (`raced`). While
    the stamp holds both lines, the movers are the stamp's, by "Who may run on D": a writer at other
    code, one that left D incomplete, or one outside the job's chain for D. Else the start and end
    times answer, of the jobs that may write such a directory: a writer at other code moves it (code
    differing only in docs is the job's own). B pruned from the store leaves it unknown. A raced job
    is never reused, never evidence, and stays in the store. Within one
    priority, the worker tries first the same-code dependents of the latest build of each directory
    in a slot; priority and aging come before that.
- **Builds for measurements.** `--after` orders jobs (in one slot it also guards a same-code build, above). `--build CMD` runs CMD as a light job (30
  minutes, outside `--minutes`) in the job's checkout; a passed build's command then queues for its
  heavy hold, keeping the slot.
- **Scheduling.** The worker starts with the first submit or wait and exits when idle while cmux lists no recorded lead, whose to-do it mails. It runs one strict or exclusive job at a time and up to half the CPUs' worth of light
  jobs (a quarter beside it; `CAMPAIGN_LIGHT_JOBS`), in priority order,
  campaigns splitting the light slots, rounded up; within each, the shortest job runs first, and
  one queued over an hour (`CAMPAIGN_AGE`) rises to priority 1.5, below gate checks and landings,
  in submit order, so a batch of hour-long jobs still delays everyone: plan it; `quiet` arbitrates
  across sessions. An exclusive job, or a strict one where quiet can't split cores, drains the machine, blocking new light holds from its request to its end. The worker claims
  one at a time in a lull (no runnable light work, the running light jobs ending within 10 minutes);
  once drains are due, 20 minutes after the last drain (`CAMPAIGN_DRAIN_WAIT`), every due one is
  claimed, so they run back to back, taking turns by campaign (the one with fewer drains admitted in
  the turn goes next; within one, submit order). A drain once overdue stays due through the light
  stretch that ends a turn early. A claimed drain builds, then waits outside quiet (phase `built`)
  and is admitted to its hold once no light job runs, so light work keeps its slots until then (a
  build starts beside a built, due drain only when expected to end before the work it waits for); from
  its admission to its end no new light job starts. Until it is due it holds no one up; light work ending over 4
  hours after it falls due waits (`CAMPAIGN_DRAIN_HOLD`). A deferred drain (priority below 0) waits
  while work of higher priority is queued, and falls due 20 minutes after such work last waited, or
  once it has been ready longer than 2 hours (`CAMPAIGN_DEFER_MAX`, in seconds) whatever waits: then
  it is claimed and served as any due drain of its priority. The 2 hours come from replaying a day's
  store at 2, 3 and 4 hours (`tests/store_replay.py`; the table is in drain-starvation's journal).
  Ready heavy jobs run back to back, up to 6 jobs or 30 minutes (`CAMPAIGN_BATCH_JOBS`,
  `CAMPAIGN_BATCH_MINUTES`), then light work goes first once. An overdue drain opens an hour's turn
  (`CAMPAIGN_DRAIN_TURN`) in which queued drains are due and only light work ending before the
  running work starts; a priority-1 light job that waited a whole turn ends it after the running
  drain. `campaign window --minutes N --for TEXT` opens a turn by hand;
  `--close` ends it.
  `campaign worker --restart` (after updating the tool) re-executes the worker on the current code
  after its tick; jobs keep
  running. Priorities: gate checks run at 2; light `--quest` jobs of an active or in-review quest
  (the direct path) at 1; other jobs and measurements at 0; deferred checks and `--long` jobs at -1, using at most half the light slots;
  `--priority` overrides.
- **Queue health.** `campaign status` prints the last hour's light slot-minutes used (by
  charged slots) against the slots, minutes drains held the host, minutes runnable work waited
  beside free slots, and the jobs that ended without a result. `check` warns when a
  queued job waited over 30 minutes beside idle slots.
- **Build and test defaults.** Several light jobs run at once, so each keeps to 4 jobs
  (`CAMPAIGN_LIGHT_BUILD_JOBS`): it gets `CMAKE_BUILD_PARALLEL_LEVEL` and `CTEST_PARALLEL_LEVEL`
  unless its `--env` names them; strict and exclusive jobs get none. Every job gets
  `CTEST_OUTPUT_ON_FAILURE=1`. ctest has no variable for `--stop-on-failure`, so `job submit` and
  `check` warn of a ctest run without it; `check` also flags a light check asking for more, and a
  `--minutes` over six times its passed runs' median.
- **Git mirrors.** Jobs reach `https://github.com/O/R.git` through a bare mirror in the job store
  (`git-mirrors/github.com/O/R.git`), fetched under its lock only for a missing commit (the CMake
  pins, before the command), so clones hardlink it and work while GitHub is down. A `git` shim on
  `PATH` fills mirrors; `GIT_CONFIG_COUNT` rewrites their URLs for a cached git.
- **Supervision.** Each attempt has a runner: the leader of its own process session, writing a
  heartbeat every 15 s, through a slow checkout too (up to 30 minutes of its prepare, from the
  slot's lock on). The command runs under `quiet` at the job's level, which stops it at its
  deadline; when the command ends, the runner kills every process left in its session, so helpers
  never outlive their job.

| Event | What happens |
|---|---|
| Timeout (`--minutes` after the hold is granted) | TERM, then KILL after 10 s; state `timeout`, exit 124; never valid evidence |
| Runner or worker killed, host suspended past a minute | The next reader (worker, `status`, `wait`, `check`) sees the stale heartbeat, kills what is left of the attempt's session (only if its leader is gone or is that runner: a reused pid is spared), and requeues it if `--retries` allows or its command never started (up to three attempts; nothing ran), else marks it `interrupted`. Runners start in the job store, never in the submitter's directory |
| Host rebooted | The same, without killing anything (the boot id changed, so old pids mean nothing) |
| Command finished but the runner died before recording | The exit code was written first; the reaper records it |
| An old runner wakes after its attempt was replaced | It no longer owns the attempt and writes nothing |
| Dependency (`--after`) failed | `skipped` |
| Disk below 5 GiB | `quiet` admits nothing until space is freed |
| No worker can run | `--sync` runs the job in the foreground through the same runner and records the same result; a job whose slot another running job holds stays queued for the worker, and `--sync` waits for it |
| A runner waits for its slot's lock | It ends at the job's cancel (`cancelled`) or `CAMPAIGN_WAIT_MAX` (`timeout`), exit -1, its command not run and the holder's lock and slot untouched |
| A running job is past its `--minutes` and its runner has no child process | `status` and `brief` print a line naming the job and its runner's pid: it waits on nothing it started (`campaign job cancel JOB`) |
| A job's state file is corrupt | it counts as finished (`corrupt`), never as evidence |

Retries are off by default (a command may not be safe twice); `campaign verify`'s checks retry once.

`campaign job prune [--days N] [--build-days N] [--dry-run]` acts on finished jobs that ended more
than N days ago (14). It keeps whole every job of a quest not landed or dropped and every job such a
quest's journals, reviews, gates or confirmations name, in any campaign, and every job of a campaign
the machine does not know (a home moved by hand). It slims a job only landed or dropped quests name
(a landing, acceptance, deferred check, journal or review): its kept checkouts and output files over
1 MiB go, its spec, state, log and smaller outputs stay, and it is never reused by identity again.
It deletes the rest, with their checkouts and identity links, and removes build slots no open quest,
pending job or quest job of the last 7 days uses. Every deletion and slimming is logged in the job
store's `prune.log`. The worker runs it with these defaults once a day, whatever its queue holds; it
keeps every pending job and the jobs it runs `--after`. `CAMPAIGN_AUTO_PRUNE=0` turns that off.

### When evidence runs

A round is one quest head's evidence: commit the code, commit State `evidence round at <sha>`,
submit the round, then commit State `waiting on jobs <ids>`. The State is the journal's first
`State:` line; only these three, at its start and with any detail after them, queue a round:
`evidence round` opens it, `waiting on jobs` follows its submit, and `ready for review` releases
too, so a journal mid-round keeps its round. Nothing asks for `ready for review`: it names the
review, once the round's evidence passed. It is set at the head
when a commit at or after the head's code changed it, so a code commit holds again until a later
commit changes the State. The hold reads it in every status but landed (active, review, blocked,
planned, dropped); a landed quest holds nothing, and `land` queues what its merge from main voided.

One State decision (`iterating`) reads the committed State at the head and answers the hold, the
to-do and the hints of `status` and `land` alike: where it holds, the to-do says resume with its
reason, never finish, and a hint names the hold, not a command it refuses. A job answers to the
quest whose gate check it is and to every quest it is tagged for (a job two quests share, to both);
a live task's job to its task's journal, a merged or dropped task's to the quest's. A hint and its
command ask as the quest the job runs for, the quest whose line `--commit` names, else the job's own
(`held_by`): its round first, any other holder named, with its campaign when that is another. A quest's gaps rerun
its own jobs with `campaign job rerun J`, any other quest's or campaign's with `--commit` the
quest's branch, so the rerun runs at its head; a live task's job is named on the task's line only,
until the task merges. Each hint is what its command answers (`rerun_hold`, `verify_hold`), so a
rerun an earlier job answers is named, not held. A `ci:` check's gap names no `verify`: CI runs it.

Every command that queues evidence asks one hold decision (`evidence_hold`). What queues nothing
passes first, at any State: a result an earlier job answers is handed back, and a passed mutant that
still holds is still valid. Then the table:

| Journal State | Event | Result |
|---|---|---|
| evidence round, waiting on jobs, or ready for review, set at the head | `job submit --for`, `job rerun` (plain, mutant or gate check, any `--commit`), `verify` | queues |
| evidence round, waiting on jobs, or ready for review, set before the head | the same | held: "set State at <head>" |
| any other State | the same | held: "set State evidence round at <head>" |
| any, in a tasked quest whose tasks all merged or were dropped | `verify`, `job rerun` of a gate check | queues |
| any | `land` queueing what its merge from main voided | queues, named once as queued |
| any | a probe or measurement without `--for` | queues |
| any | `--force`, on a command that has it | queues |
| any | `job rerun` of a mutant that still holds, at any `--commit` | queues nothing, says it is still valid |

`CAMPAIGN_EVIDENCE_HOLD=0` turns the hold off; the test harness sets it, and the hold's own tests
and `test_scenarios` run with the hold on.

## Retries and the wind-down backlog

`job submit --retries N` (default 0) runs the job again at the same commit, up to N more times, after
a failure, a timeout or a lost runner (an interruption, a reboot included). The count is the attempt
in the job's `state.json` and `retries` in its `spec.json`, so a worker restart or a reboot loses
nothing: a requeued job waits in the queue as `queued`, attempt N+1, its logs in `aN/`. A cancelled
job is never retried and a passing one runs once. A job that used its tries stays `failed`,
`timeout` or `interrupted`; `job list --failed` lists each (this campaign's, `--all` every one's) with
its tries and the `campaign job log ID` command that shows why.

`.campaign/<name>/backlog.sh` holds the lead's standing list of machine work that costs no quota
(exclusive jobs, long benchmarks, experiments), one `campaign job submit --retries 2 --priority -1
--what "what it decides" ...` line each, kept all week. A wind-down runs it once; an identical job
that is queued or passed is reused, so running it again queues nothing twice. The lead notes the run
in PLAN and, at the restart, reads `job list --failed`.

## Disk

Every disk rule acts on the repositories the machine's campaigns use (their homes and quest
repositories) and on their linked worktrees outside the job store and outside any `.scratch` (a
review's probe). A worktree an unfinished quest of any campaign owns, by branch or path, is open;
main checkouts are never touched.

- **Build directories.** `campaign job prune` also deletes the regenerable build directories
  (`BUILD_DIRS`: `build`, `build-*`, `.deps`, `_deps`) at the top of every worktree that is not
  open, when git ignores the directory whole (no tracked or unignored file inside) and nothing in
  it changed for `--build-days` (3). It never touches source files, tracked or untracked, or a
  worktree's `.scratch`. Each deletion is logged with its size in `prune.log`; `--dry-run` lists
  them with sizes.
- **Worktrees.** `campaign sweep [--dry-run] [--force]` removes, with `git worktree remove` (never
  `--force`), each worktree that is not open and whose branch is merged into main or whose quest
  landed or was dropped, and deletes its branch with `git branch -d` when merged. It keeps a
  worktree with uncommitted or untracked files, one a process runs in (a process's working
  directory, from `/proc` or `lsof`), and one a job's command, directory or environment names. A
  worktree whose `.scratch` holds files is listed with them and kept unless `--force`: commit the
  reusable ones first. Removals are logged in `prune.log`; detached worktrees are left alone.
- **Free disk.** `campaign check` warns when the home's disk has less than `disk_warn` GiB free
  (`campaign config disk_warn=N`, default 100; `CAMPAIGN_DISK_WARN_GB` overrides it), naming the
  five largest consumers (jobs, build slots, worktrees' build directories, the ccache) and what
  reclaims each. The worker's daily prune gives the same warning, at the
  largest `disk_warn` of the machine's campaigns, in its log, `prune.log` and the cmux feed.

## quiet: host holds

```sh
quiet light NAME MIN "what" -- cmd       # builds, tests, fuzz: a few at once, nice 19
quiet strict NAME MIN "what" -- cmd      # timing on own cores (Linux, FreeBSD), else drains light work
quiet exclusive NAME MIN "what" -- cmd   # timing with the machine to itself
quiet list | check                       # check: 0 free, 2 light work only, 1 nothing
```

- A hold ends with its process or at its deadline, so a crashed holder blocks no one for long. A
  name is one hold: a second request under a held name is refused. Inside a hold, `quiet` runs a
  request at that level or lower at once and refuses a stronger one, which would wait for its own
  parent.
- Strict and exclusive holds last at most 30 minutes (`QUIET_MAX_MIN`) and their command is
  stopped at the deadline: a measurement never runs unheld. The hold outlives the stop by 15 s
  (TERM, then KILL 10 s later), so the next measurement starts only after the last one is gone; a
  hold still listed just past its deadline is that grace, not a hang. A light command keeps running
  past its deadline unless `QUIET_KILL=1` (the job runner sets it).
- **A throttled CPU measures slow:** a strict or exclusive hold waits up to 15 minutes
  (`QUIET_THERMAL_WAIT`) for the CPU speed limit to read 100 (macOS `pmset -g therm`, Linux's
  throttle counters), samples it every 10 s (`QUIET_THERMAL_SAMPLE`), and ends 124 when the run
  starts throttled or meets a lower limit. Light holds never read it; `quiet check` prints it.
- **A behavioral run is no measurement:** `quiet strict --behavioral` is
  for a correctness run that brings its own load, such as a stress test with its own burners. It
  holds cores and drains as any strict run, never waits for the CPU speed limit, prints the one it
  met, and keeps its command's exit. `quiet exclusive` refuses it. As a job, `campaign job submit
  --level strict --behavioral`: the flag is part of its key, so no measurement of the same command
  (a gate check's, a reuse) ever takes its result, and its record's note says so.
- Strict and exclusive requests are served in arrival order; an exclusive one, or a strict one
  where cores can't split, blocks new light holds, and a light request waiting 10 minutes (`QUIET_STARVE_MIN`) goes before it.
- Light holds run half the CPUs at once at nice 19 and let the scheduler share the machine: a busy
  host makes builds slower, not wrong. None starts below 4 GiB of free memory (`QUIET_MIN_MEM_GB`),
  or above a load of twice the CPUs; a `none` job takes no slot.
- **A light job takes the slots it uses:** one whose process tree averages over a slot's cores
  (CPUs over slots) for 2 minutes is charged the nearest whole number of slots, recorded in its
  `charge`; `--cpus N` declares them. `job submit` warns of undeclared copies (`-j`, `&` loops, `parallel`); `campaign
  status` names who is over.
- **Heavy disk work is load:** bulk deletes and large copies take a hold or wait.
- **macOS has no CPU partitioning:** strict drains as exclusive does (it waits for every light
  hold and the load to settle, keeps new ones out, and its log says "strict drains: no core split
  here"); `QUIET_PAUSE=1` stops light holds (SIGSTOP) instead. Only QUIET_STRICT_CPUS changes the
  host kind, and `campaign config env=` refuses QUIET_* keys. On Linux a strict hold prints the
  light holds beside it; its job records them (`beside`).
- **Local VMs** share the host's CPUs: wrap the command that drives one in a hold. On Linux,
  `QUIET_VM=<pid or pattern> quiet strict ...` pins the VM's threads to the strict cores; on macOS
  use `exclusive`.
- **Remote hosts** run their own `quiet` and their own job queue; a remote job takes no local hold.

## Where the records live

A campaign's records (state.json, PLAN, quests, journals, reviews, hunt list) live in their own
repository beside the code, `<Repo>-campaign`, never on the code's main. Its `origin` is a private
GitHub repository of its own (`git -C ../<Repo>-campaign remote add origin URL`); a home without one
lands without pushing its records and says so. `campaign config code=../<Repo>` names the code
repository: it is `new`'s default `--repo`, and every write keeps a `campaign-home` pointer in its
common git directory (a home line and a campaign line per campaign), through which the code's
checkouts find the records. Commands write from the records home's main checkout or the code's.

`campaign migrate [--to DIR] [--dry-run] [--undo]`, in the code's main checkout under the locks
below, moves a campaign whose records are on the code's main: the history of
`.campaign/NAME/` on main and on each in-flight branch, the campaign's mail, ledgers and outbox in
`.git`, and each in-flight journal, whose quest keeps working. It never pushes. A second campaign of
the same code repository moves with `--campaign NAME --to DIR`.

The marker, `migrated` in DIR's state.json, is the one record of how far a run went: its `step`, the
journals still to move (`moving`) and, in an undo, still to put back (`back`). The registry, the
code's pointer and each worktree's pin are written again on every pass, never read for progress.

| State | Marker | A lookup finds | `migrate` | After a crash |
|---|---|---|---|---|
| M0 on main | no DIR | the code checkout | preflight, copy, verify, marker: M1 | `DIR.migrating` is discarded |
| M1 copied | `copied` | the code checkout | preflight, then the switch: M2 | the rerun continues |
| M2 switched | `switched`, names in `moving` | DIR | preflight, then the switch's steps left: M3 | the rerun continues |
| M3 done | `switched`, `moving` empty | DIR | the flip and the sweep, which find nothing to write | - |

The switch, in this order; each step writes nothing once it is done:

1. The flip: the code's pointer and the registry name DIR, the marker says `switched`, and each
   in-flight quest worktree's pin names DIR. From here every lookup finds DIR.
2. The sweep: the mail, ledgers and outbox still in the code's `.git` move to DIR's. DIR's are never
   replaced: a message whose id DIR gave out since gets the next.
3. Each journal in `moving` gets its worktree in `DIR-wt`, and what its branch in the code holds
   since the copy is committed there. A quest of the code resets its branch's records to its base
   (one commit); another repository's quest loses its journal worktree in the code, its branch kept
   under `refs/campaign/migrated/heads/`. Then its name leaves `moving` (one commit in DIR). A quest
   gone since the copy is not recreated.
4. One commit on main deletes `.campaign/NAME/`, and the sweep runs once more.

Rules every run keeps:

- Preflight, while work is left: the code's main checkout is on main with no uncommitted change
  and no untracked record, and no in-flight journal is uncommitted where the code holds it. A
  deletion of the records that a run that died left staged is the run's own, and is committed.
- At M1, when main or an in-flight branch changed the records since the copy, the copy is made
  again.
- DIR is removed (that copy again, `--undo` at M1) only while it is the copy and nothing more: main
  at the marker's commit, nothing uncommitted, no worktree, no mail. Otherwise the run goes on, or
  refuses naming both sides when main changed the records too.
- A command locates its records again once it holds the lock of the place it found, and goes where
  they went: a write that waited on a move runs in DIR, and a send (a message, one queued for a
  peer, a peer's import, the to-do mail) is written there, or back in the code after `--undo`. None
  writes in the place the records leave after the last sweep.

Two locks in a repository's `.git` order this. `campaign.lock` is its one writer's; only a move
holds `campaign-move.lock`, the move gate, alone. A command takes its home's `campaign.lock`, then
the code repository's, then a gate, and a send holds one gate and nothing else.

| Command | `campaign.lock` | `campaign-move.lock` |
|---|---|---|
| A write (`set`, `start`, `land`, `config`) | its home's, alone | none |
| A landing into another repository | that one's too: busy after `CAMPAIGN_LOCK_WAIT` | none |
| `migrate`, `--undo` | the home's, then the code's, alone | then both places', alone, for the run |
| A send | none: it waits for no writer | the place's, shared: it waits a move out |
| A loop's send: the worker's to-do, a wait's peers, the skill's news | none | shared, never waited for: the next tick's |

Every caller of the gate keeps three rules. It takes the gate before it records its effect: a
`start` tells the overlapping campaigns before it makes anything, and every send names its campaign
by home and name to `sending`, which yields it loaded under that campaign's gate, so no sender reads
its target before the gate. A send waits only on a move, as long as the move lasts. A loop that
finds a campaign moving passes over it for its next one in the same pass: the worker's scan looks at
the next campaign due, and the skill's news goes to the next lead and the next sender's peers.

A free lock is taken at the first ask, with nothing started beside it. A held one is asked again
until it is free, and a wait that lasts 5 seconds says once, on stderr, what is held: "a command is
writing its records or its main" for `campaign.lock`, "`campaign migrate` is moving its records"
for the gate.

A copy's locks are taken while it is still `DIR.migrating`, and a lock waited for is the file at
its path when it is given: a home removed and made again is held by the run that made it.

`--undo` at M1 removes DIR. Later it runs these steps, and a rerun continues from the marker:

1. Preflight: both main checkouts are clean, the code's is on main, no journal in `DIR-wt` and no
   record in a quest's worktree is uncommitted, and no quest started since the move (its journal
   lives only in DIR: land or drop it first).
2. `undoing`: DIR is a copy from here, and no command opens it. One commit on main holds DIR's
   `.campaign/NAME/` as it is now, with `code`, `migrated`, `"../<Repo>"` and the moved `ident` undone.
3. `returned`: the pointer and the registry name the code, and the mail, ledgers and outbox move
   back. Each journal in `back` still in flight gets its place in the code again with DIR's latest
   text, its quest worktree's pin, and loses its worktree in `DIR-wt`; a quest landed since stays as
   it landed.
4. `undone`: DIR keeps its history. A later `migrate` refuses DIR until it is moved away.

`campaign migrate` in a home whose quests are all elsewhere, or whose `code` names another
repository, answers "records already apart". `CAMPAIGN_MIGRATE_STOP=copy|sweep|switch` ends a run
after that step (tests).

## Several campaigns

Each campaign registers its name and home in `~/.scratch/campaign/campaigns/` on every write; names
are unique on the machine (they name build slots). Campaigns share the job queue, the worker,
`quiet` and `pace`, and reuse each other's identical evidence. A landing into a repository other
than the home also takes that repository's lock; a busy lock fails after `CAMPAIGN_LOCK_WAIT`
seconds (120) and the landing is retried. From
outside a home, name it: `campaign -C HOME ...`, `--campaign NAME`, or `$CAMPAIGN_HOME`.

## Pull requests

With `campaign config prs=github` (off by default; off, no command calls gh), a quest in a repository
whose origin is on GitHub has one draft PR, a view of its records: `set ID status=review` (from the
home) pushes its branch and opens it, or adopts the branch's PR (its newest open one, else its newest
closed one, reopened; never a fork's), and records `{number, url, repo}` under state.json's `pull_requests`. After `set`, `accept`, `verify`, `start` and
`task merge` of the quest, and on `campaign pr [ID]`, the tool rewrites its title and body when they
changed: the quest file's Outcome; 📊 Results (the result, magnitude and findings sections of each
result document the change adds, then the journal's Result); what changed; reviews; 🧪 Evidence
(each criterion in words with each job as what it ran and how it ended, the gate checks, and what
still keeps it from landing). Job ids appear only in the collapsed list at the end. `campaign pr ID
--show` prints the body and sends nothing. A failed PR write warns; the command keeps its exit code.

A whole `land` checks the merge without moving main (`git merge-tree`), pushes the branch and main,
and merges the PR on GitHub with a merge commit (`--match-head-commit` the tested head); only then
does main take origin's: main's first-parent history is one merge per quest, each naming its PR. A
refused push or merge, or origin's main moving after the push, stops with "nothing landed" and main
where it was. Origin's main moving inside GitHub's merge lands with a warning and `merge_differs`
(the main GitHub merged onto) in the record. When GitHub merged but main could not follow (origin
unreachable, or the command died), the next `land`, or the next writer's recovery of the
interrupted landing, finds the PR merged and origin's main holding the head, brings origin's main
into main (fast-forward, or a merge when main's own commits change only campaign files) and records
the final landing with its PR; the recovery never records a PR's landing from local main alone. A
PR merged on GitHub past an unmet gate is recorded only by `land ID --reason WHY`, with what it
lacks as `unverified`. `--upto` increments
merge locally, and without gh a landing merges locally with a warning. gh runs as the repository
owner's account when gh holds it and `GH_TOKEN` is unset.

## Messages

`campaign message NAME:ID "text" --from WHO` leaves a message for a quest of any campaign on the
machine (`ID` alone from the quest's own home or worktree); `NAME:` (`:` for your own campaign)
leaves one for that campaign's lead. A quest's message blocks its landing until a journal names its
id or the lead closes it (`campaign message ID --close msg-N --reason R`); a lead's message never
blocks a landing and stays in `campaign brief` until closed (`campaign message : --close msg-N
--reason R`). The tool sends one itself when another campaign starts a quest on your files or
contracts; it closes once that quest lands or drops, or yours order `--after NAME:ID`.

Messages wait in the home's `.git` (`campaign-mail/<campaign>/`), so any agent can leave one
without being the campaign's one writer: a send waits for no writer, only for a `campaign migrate`
of that home (its move gate, "Where the records live"). A new one notifies the owner and wakes the lead's
`campaign wait`; `campaign brief` lists it for the quest's contributor and the lead. Landing
moves a quest's answered and closed messages into its state. In cmux, a `campaign` command (but
`job`) records its surface as the lead's when none is recorded or cmux no longer lists the recorded
one, and only that surface names its workspace `<campaign> · lead`. Messages reach the lead
through `cmux agent message`, but for one the lead's own command printed or sent; a new lead is
sent every open message; `check` and `wait` notify the owner of one undelivered over 15 minutes.
The worker mails each campaign's to-do to its lead when cmux lists the lead's surface, looking at
one campaign at most every 5 minutes (`CAMPAIGN_TODO_MAIL`): one message, critical path first,
when an item is new or was last sent `CAMPAIGN_TODO_REPEAT` seconds ago, which replaces the one
before; the "slots" item is never mailed. What was sent and when is in the home's `.git`
(`campaign-todo-mail.json`). An item undone 2 hours after its first send
(`CAMPAIGN_TODO_ESCALATE`) notifies the owner once and shows a pill in the lead's workspace until
no item is that old.

A campaign on another machine is reached as a peer: `campaign config peers=NAME=URL,...`, where
URL is a repository both machines can push to and fetch from. A message to `NAME:ID` or `NAME:`
for a peer goes into this campaign's outbox, a ref only it writes (`refs/campaign/outbox/<name>`),
pushed to `outbox=REMOTE` (default `origin`). Each campaign's `campaign wait` fetches its peers'
outboxes every minute and imports each message once; one for a quest the peer has landed or does
not know goes to its lead. No receipt comes back: the sender learns the answer from the
landed journal.

## Other tools

- **Compiler caches** (ccache, sccache) are optional and work across job checkouts when configured
  to share entries; jobs inherit the submitter's PATH, so a launcher found there is used.
- **`pace [claude|copilot|codex]`** prints each quota window's use, its recent burn and whether
  it runs out before its reset, read from each harness's own records (`references/harness.md`).
  It is information, never a reason to launch work or to lower a tier, effort, review or check (SKILL.md, "Quota never decides quality"). It does not see credits bought for Claude Code, so it can report a
  window as spent while those credits still cover it: ask the owner before stopping work for it.
- **`report`** draws the owner's sidebar progress and notifications (cmux; elsewhere the terminal
  or desktop). `campaign` and `quiet` keep it current by themselves: every state change and
  `campaign status` update the bar (the current milestone's quests), a `campaign-<name>`
  pill (the whole campaign) and a pill per quest in flight, with 🔥 and a count when jobs failed at
  its current code and no journal names them, sending only what changed. Only the recorded lead's
  session draws them, in its workspace, and its draw clears them from any other (where cmux's one
  bar per workspace is then redrawn by its own campaign); landings, blocked quests and new messages
  notify. `quiet` adds a pill per hold, in the workspace that submitted
  the job, and notifies when a hold ran 5 minutes or more.
