# Review and proof

What proves a claim, what each lens asks, and how a review runs. Builders read the proof
standards; reviewers read all of it.

## Proof standards

A mechanical edit needs the suite and CI; a behavior change needs these.

1. **Values, not counts.** Tests check values, ordering and error paths, not only counts, status
   codes and happy paths.
2. **A failing test per fix,** in the suite, run once: a revert or mutant job tagged `--for A1
   --fails-without` passes when the test fails: it fails without the fix. It holds until the code
   its mutation reverts, or a file its command names (the test), changes, so it never reruns at a
   new head. A mutant commit is the head with the fix reverted; a mutation a script makes that the
   command does not show holds until code of the quest's set changes (its documentation and
   `.scratch/` aside, unless the job reads them (`job_reads`)). Nothing else needs a mutant.
3. **An oracle or property test** where one exists: a reference implementation, a round trip, an
   invariant, an exhaustive small domain, a frozen copy of the old code.
4. **Asserts are live only in Debug.** A claim that an `assert` guards something needs a Debug
   build or the project's asserts-on option.
5. **Sanitizers and platforms are CI's,** each sanitizer in its own build directory and dependency
   tree (a shared FetchContent directory links one flavor's libraries into another's binaries). A
   local result does not stand for another platform.

### When evidence runs

A round is one quest head's evidence: commit the code, commit State `evidence round at <sha>`,
submit the round, then commit State `waiting on jobs <ids>`; what queues when is `references/host.md`, "When
evidence runs".

### Concurrency claims

Deterministic tests that force each interleaving the design names, and stress against a sequential
model with at least two workers contending per object, run under TSan as the quest's one local
sanitizer gate. A timing-dependent coverage check reports what it reached and never fails the run.

### Traps

- clang TSan links its runtime whole, so a test's own `operator new` never runs: observe
  allocations with `__sanitizer_malloc_hook`.
- g++ TSan "unexpected memory mapping" on Linux: run under `setarch -R`, or set
  `vm.mmap_rnd_bits=28`.
- Port-0 fixtures that bind, close and pass the port number race under parallel ctest: pass the
  open socket, or have the child report the port it bound.

## Lenses

The reviewer carries every question the lead names; the lens decides the emphasis.

| Lens | Asks |
|---|---|
| `correctness` | Does the code do what the quest file says on every path? Error paths free what they allocate and leave data consistent; tests fail without what they test; limits are load-bearing; scope stays inside the quest file; no second mechanism where one exists (one shape everywhere). |
| `security` | Who is the attacker (network peer, authenticated client, local user, malicious file, compromised dependency) and what do they gain? Input validated before use; bounds on lengths, depth, connections, memory; integer overflow in sizes and offsets; secrets out of logs and with tight modes; TLS and certificate checks; pinned dependencies. Probes feed truncated, oversized and malformed input to the real decoder. |
| `durability` | What survives a crash at every step? Ordering of writes, flushes and renames; recovery from torn writes and partial files; behavior on full disk and I/O errors; concurrency of readers with writers; for a new on-disk or wire format or a changed durability mechanism, a crash model run as a job. |
| `design` | Before the code: is the shape right, are the decisions that are expensive to reverse (bytes on disk, wire format, public API, ordering protocol) settled and justified, is there a simpler mechanism, does every criterion have a rerunnable check? A fix round's new mechanism or state machine: does its lifecycle table answer every state and event? Rule once, with one text fix round; then probes run as jobs (an executable model, a test) settle disputes. |
| `system` | One question `campaign check` raised: two quests defining one contract differently, a contract changing under its consumers, one file with two writers, sequencing that assumes something unlanded. Name who acts. |

## How a review runs

1. **Start from the evidence,** once it is terminal: the to-do launches a review only when every job
   of the quest has ended ("review waits on N jobs" until then). `campaign status <ID>` lists each
   criterion with its tagged jobs. Do not rebuild what they or CI prove. A job still running is never
   a gap: write `Verdict: APPROVE pending J1 J2`, which the tool settles to APPROVE when they pass and
   to CHANGES naming the job when one does not; the lens reads pending until then. Each id is settled
   through its recorded reruns (`job rerun`): the latest that ran at the quest's code decides, else the
   job itself; no other run of its command counts, and a raced pass settles nothing. The last round's
   "Not run" is this round's required probes; the to-do names them.
   **An acceptance a check-only `--weaken` voided** is kept, and `campaign accept ID LENS` restores it
   as it was, with no re-confirm, while the review file, its verdict, the criteria and the accepted
   paths' content are unchanged, the quest changes no other code, and no risk change came after.
   `accept --commit` never restores, and a later change of risk or weakening of lenses voids the kept
   acceptance for good; otherwise accept it anew.
2. **Probe the rest.** One probe per suspicion, as a job, from a script kept under
   `.scratch/<campaign>/review-<ID>-<lens>/` (a one-line `.purpose`) in the home checkout. Each blocking finding names the test its
   fix must add; the suite passing it confirms the fix, with no second review.
   **A finding the owner moved** to another quest or gate is accepted with `campaign accept ID LENS
   --deferred FINDING=DECISION`, DECISION an id in PLAN.md's Decisions whose text names the carrying
   `quest X` or `gate X`. Only an owner's recorded decision qualifies, never the lead's own call: with
   no such row, the finding is fixed and confirmed. `status` shows the deferral, and the carrier's own
   landing is where the finding is proven.
3. **A failing probe stays blocking** until it is root-caused to a finding whose fix has a
   fails-without test. "Unreachable" is shown by a run, never argued, and the lead never relabels
   a failing probe as non-blocking.
4. **A re-review checks the class's closure and the diff.** A class is an invariant in one line plus
   the sites the contributor's journal lists; the fix closes it with a test per site. Add a site
   only with a probe or a `file:line`, never as a hunch. Once a fix lands in a lifecycle or state
   machine, the re-review checks every state and event of that mechanism, not only the diff. Review
   again only at a head whose evidence and CI are green. A re-check after an APPROVE covers the diff
   since that APPROVE's commit; a new class outside it is a new quest or a hunt row. The budget-th
   round on a lens ending CHANGES or REJECT, or a blocking finding whose `Class` an earlier round on
   the lens had, opens a converge item: the lead rules, splits or extends (`campaign converge`) before
   another round runs; one that opens again first gets an architecture review
   (`templates/architecture.md`). Fill the `Introduced`, `Class` and `Regression` columns of the
   findings table: `this branch` or `main` (required on a blocking row; a `main` row blocks nothing and
   is a hunt candidate, a hunt row for the lead), the invariant the finding belongs to, and the round
   whose fix introduced it ("" when it was always there).
5. **Stop when the named risks are answered.** A consequential question you cannot settle is a
   blocking gap, not a reason to keep digging. List non-blocking notes in a line each.
6. **Write the review file** from `templates/review.md`: `Commit:` (the commit reviewed),
   `Verdict:` (APPROVE, APPROVE pending J1 J2, CHANGES or REJECT), the evidence relied on, what was checked, a findings
   table (ID, Blocking yes or no, Kind defect, gap or nit, Introduced), and "Not run". An APPROVE has no
   blocking row; a CHANGES whose findings are all nits is an APPROVE.
   A re-review is appended below, newest last: a round starts at a `Commit:` line or at a `## `
   heading carrying `(Commit: X)`, and the last round is the one read. `## Round N` headings must
   ascend; a file with them out of order is refused.
