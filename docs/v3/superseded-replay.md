# superseded-cancel A4: replay of the job store, 2026-11-24/25

`docs/v3/superseded-replay.py` replays the host's job store's submits (2,144), quest head moves
(2,070 first-parent commits) and final landings (43) of 2026-11-24 and 2026-11-25 through
`worker.superseded`, as the worker's tick judges, each quest's head, journal and status as they
were at the event (heads by commit time on each quest's first-parent line). Job
261208-080615-8f912d at agent-campaign:6ff59d4 printed the tables below.

Detent's lead cancelled 38 jobs by hand at 05:48-05:49 on 11-25 (33 on relay-mirror-idle-wake, 5
on pin-wave). The replay cancels 27 of them, hours earlier (relay from 03:39, as each head moved;
pin-wave at its landing, 04:57). The other 11 it keeps, as evidence's own rules do:
- 9 relay fails-without mutants (A3: f30bfe54, 18ddb924, 0b52a83c, fec99079, 12dcdb61, ccad8b87,
  1188e862, and round 5's 4ac53591 and 59f7958e) whose mutated lines no later head changed: each
  would still have counted (`mutant_moved` finds nothing);
- relay's suite check at f550d3a2 (A5), whose code still counted at the head (`placed_at`);
- pin-wave's strict `layouts x8 at main (3)`, which the worker had claimed at 04:55 (a strict job
  waiting for its hold): a running job finishes.

Nothing the replay cancels counts as evidence at its quest's landing by today's rules (last
column: 0 of 251). Judging at every head move, not only at a submit, cancels 251 jobs where the
submit-time replay (round 1, job 261207-130555-cff073) cancelled 175: jobs a head move had already
made useless, that the quest's next submit came too late for. 59 of them were cited later by
landing records or Evidence sections; each is a fails-without job whose mutated lines, or a run
whose code, had changed by that landing, cited under the rules of its time, which today's gate
rejects. Across every quest, 87 of the replay's cancels were jobs that in fact ran afterwards, for
nothing.

The replay departs from the worker only toward cancelling more (it records no asks a reuse handed,
reads each journal at its quest's head commit where the worker also reads uncommitted rows and task
journals, takes every unlanded quest as active, and judges a task's jobs at its quest's head), so
251 is an upper bound and "0 count at landing" holds a fortiori. The worker, unlike the replay, has
one window the other way: it reads a quest's Evidence once a pass, so a row written mid-pass saves
only the jobs whose quest's rows the pass reads after it.

"By hand" in the table is every cancel with no note on 11-25 or 11-26 (it also counts
campaign-v3's 72 evidence-once cancels and pin-wave's check at 00:43, outside the 38).

| Campaign | Quest | Replay cancels | By hand | Both | Hand only | Replay only | Replay only, ran | Replay, cited later | Replay, counts at its landing |
|---|---|---|---|---|---|---|---|---|---|
| campaign-v3 | drain-yields | 5 | 0 | 0 | 0 | 5 | 1 | 0 | 0 |
| campaign-v3 | evidence-once | 73 | 72 | 44 | 28 | 29 | 24 | 18 | 0 |
| campaign-v3 | steady-tests | 2 | 0 | 0 | 0 | 2 | 2 | 2 | 0 |
| detent | authority-pages-design | 11 | 0 | 0 | 0 | 11 | 1 | 0 | 0 |
| detent | consensus-driver-pipelined-sim | 6 | 0 | 0 | 0 | 6 | 0 | 1 | 0 |
| detent | consensus-fetch-alongside-loop-stall | 8 | 0 | 0 | 0 | 8 | 3 | 7 | 0 |
| detent | consensus-fetch-oversize-abort | 2 | 0 | 0 | 0 | 2 | 2 | 2 | 0 |
| detent | consensus-follower-read | 2 | 0 | 0 | 0 | 2 | 1 | 2 | 0 |
| detent | consensus-inline-sync-loop | 5 | 0 | 0 | 0 | 5 | 5 | 5 | 0 |
| detent | consensus-liveness-asan-timeout | 7 | 0 | 0 | 0 | 7 | 1 | 1 | 0 |
| detent | consensus-next-deadline-removal | 6 | 0 | 0 | 0 | 6 | 4 | 3 | 0 |
| detent | consensus-rpc-host-stream-gap | 1 | 0 | 0 | 0 | 1 | 1 | 0 | 0 |
| detent | first-read-1ms | 16 | 4 | 3 | 1 | 13 | 2 | 0 | 0 |
| detent | journal-recovery-refill | 1 | 0 | 0 | 0 | 1 | 1 | 1 | 0 |
| detent | persistent-map-adoption | 2 | 1 | 0 | 1 | 2 | 2 | 2 | 0 |
| detent | pin-wave | 6 | 6 | 4 | 2 | 2 | 1 | 0 | 0 |
| detent | relay-mirror-idle-wake | 52 | 33 | 23 | 10 | 29 | 8 | 7 | 0 |
| detent | resource-adoption | 1 | 1 | 0 | 1 | 1 | 1 | 0 | 0 |
| detent | split-detent | 1 | 0 | 0 | 0 | 1 | 1 | 0 | 0 |
| xapiand | catalog-restructure | 2 | 0 | 0 | 0 | 2 | 1 | 0 | 0 |
| xapiand | completion-flush-mode | 2 | 0 | 0 | 0 | 2 | 2 | 0 | 0 |
| xapiand | consensus-group-last | 1 | 0 | 0 | 0 | 1 | 1 | 1 | 0 |
| xapiand | consensus-join-v2 | 3 | 0 | 0 | 0 | 3 | 3 | 1 | 0 |
| xapiand | field-check-at-map | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 |
| xapiand | file-set-seal-streaming | 1 | 0 | 0 | 0 | 1 | 1 | 1 | 0 |
| xapiand | journal-replaces-wal | 19 | 0 | 0 | 0 | 19 | 7 | 1 | 0 |
| xapiand | rocksdb-parity | 7 | 4 | 2 | 2 | 5 | 4 | 0 | 0 |
| xapiand | strata-journal-behind | 7 | 0 | 0 | 0 | 7 | 7 | 4 | 0 |

Why, replayed cancels: {'the code its mutation reverts, or its test, changed by X X': 106, "consensus-join-v2's head moved to X": 2, "journal-replaces-wal's head moved to X": 17, "consensus-follower-read's head moved to X": 2, "relay-mirror-idle-wake's head moved to X": 26, "consensus-rpc-host-stream-gap's head moved to X": 1, "consensus-driver-pipelined-sim's head moved to X": 4, "consensus-liveness-asan-timeout's head moved to X": 6, "drain-yields's head moved to X": 3, "evidence-once's head moved to X": 18, "completion-flush-mode's head moved to X": 2, "authority-pages-design's head moved to X": 10, "catalog-restructure's head moved to X": 2, "split-detent's head moved to X": 1, "consensus-next-deadline-removal's head moved to X": 3, "first-read-1ms's head moved to X": 16, "pin-wave's head moved to X": 2, "field-check-at-map's head moved to X": 2, "consensus-fetch-alongside-loop-stall's head moved to X": 6, "rocksdb-parity's head moved to X": 7, 'superseded by X': 1, "strata-journal-behind's head moved to X": 3, 'quest landed': 4, "resource-adoption's head moved to X": 1, "persistent-map-adoption's head moved to X": 2, "consensus-inline-sync-loop's head moved to X": 4}

| Job | Quest | State | Hand | Cited later | Counts at its landing | Replayed at | Reason | What |
|---|---|---|---|---|---|---|---|---|
| 261124-004325-148d8f | file-set-seal-streaming | done |  | yes |  | 11-24 00:43 | the code its mutation reverts, or its test, changed by 7a4284c4cdb2 (include/strata/group/file_set.hh) | file_set test at the test-only commit (whole-read seal) |
| 261124-011858-ff586e | consensus-join-v2 | done |  | yes |  | 11-24 01:19 | the code its mutation reverts, or its test, changed by 963fd9a43a7b (CMakeLists.txt) | A1 fails-without: transport groups cases at 45bca9f (DER pin |
| 261124-013130-531f9c | consensus-join-v2 | done |  |  |  | 11-24 01:36 | consensus-join-v2's head moved to 81ada17c072c | A6 fuzz: consensus_fuzz_hello (ASan+UBSan) 2 workers x 16 mi |
| 261124-020243-935591 | journal-replaces-wal | cancelled |  |  |  | 11-24 02:06 | journal-replaces-wal's head moved to 015dd1385c68 | R2: test_shard_group at the strata:7a4284c4 pin (a seal read |
| 261124-020304-7a1f2a | journal-replaces-wal | cancelled |  |  |  | 11-24 02:06 | the code its mutation reverts, or its test, changed by 015dd1385c68 (src/manager.cc, tests/test_node.cc) | R2 mutant: strata at the old pin 00eb018 (seal reads the who |
| 261124-020327-b7ccba | journal-replaces-wal | cancelled |  |  |  | 11-24 02:06 | journal-replaces-wal's head moved to 015dd1385c68 | A1: the shutdown drain case 30 times (it aborted once at 26f |
| 261124-020331-a86354 | journal-replaces-wal | cancelled |  |  |  | 11-24 02:06 | journal-replaces-wal's head moved to 015dd1385c68 | A5: journal_replay_check.sh on the group build (RESTORE, kil |
| 261124-020335-3d676f | journal-replaces-wal | cancelled |  |  |  | 11-24 02:06 | journal-replaces-wal's head moved to 015dd1385c68 | probe: the batch-pins case's sync calls per file (fsync, F_F |
| 261124-020817-d6cced | consensus-follower-read | cancelled |  | yes |  | 11-24 02:23 | consensus-follower-read's head moved to 49deff5cd6b8 | follower_read_test, every case, 2000 randomized seeds |
| 261124-020820-b56679 | consensus-follower-read | done |  | yes |  | 11-24 02:23 | consensus-follower-read's head moved to 49deff5cd6b8 | A4 fuzz: fuzz_decoders' control-frame decoder (FUZZ_DECODER= |
| 261124-021321-9231e2 | journal-replaces-wal | done |  | yes |  | 11-24 03:28 | the code its mutation reverts, or its test, changed by b2be5cac802e (tests/test_node.cc) | R2 mutant: strata at the old pin 00eb018 (seal reads the who |
| 261124-032038-b4e332 | consensus-join-v2 | done |  |  |  | 11-24 03:26 | consensus-join-v2's head moved to b92b6c8ab445 | soak: consensus_fuzz_hello 2 workers x 25 min at 81ada17 (id |
| 261124-033019-2a8cd9 | journal-replaces-wal | cancelled |  |  |  | 11-24 03:31 | journal-replaces-wal's head moved to bb8036409d88 | drain case 30x at the deterministic hold |
| 261124-033415-7ce077 | journal-replaces-wal | cancelled |  |  |  | 11-24 03:43 | journal-replaces-wal's head moved to 2305b1335cd0 | A5: journal_replay_check.sh; the failure case requires the r |
| 261124-034435-22beb7 | journal-replaces-wal | done |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | drain case 30x: the HTTP stop keeps its graces |
| 261124-034500-c0335d | relay-mirror-idle-wake | cancelled |  | yes |  | 11-24 03:45 | relay-mirror-idle-wake's head moved to 93f52e7d4903 | A/A idle at 250 ms: main's binaries twice (b06a8102 vs main) |
| 261124-034503-387342 | relay-mirror-idle-wake | done |  |  |  | 11-24 03:45 | relay-mirror-idle-wake's head moved to 93f52e7d4903 | A/A latency at 250 ms: main's binaries twice (b06a8102 vs ma |
| 261124-034542-4d9ef7 | journal-replaces-wal | cancelled |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | A2: blob_crash_check.sh, kill -9 at every crash point of sto |
| 261124-034543-81cf26 | journal-replaces-wal | done |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | A4: test_pool's read-your-writes case on a lone voter at 113 |
| 261124-034543-e5cec7 | journal-replaces-wal | cancelled |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | A3: chunk, chunk group, shard group and codec tests at 11372 |
| 261124-034544-791b13 | journal-replaces-wal | done |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | restore batcher, journal replay, shard group and codec tests |
| 261124-034545-69f858 | journal-replaces-wal | cancelled |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | A5: the level tests (ack, read, refresh, ?commit, RESTORE at |
| 261124-034545-a40dc4 | journal-replaces-wal | cancelled |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | A1: the abandon case 30 times at the head (6 of 30 hung at c |
| 261124-034546-c3d005 | journal-replaces-wal | cancelled |  |  |  | 11-24 04:35 | journal-replaces-wal's head moved to b380c36da578 | A5: journal_replay_check.sh; the failure case requires the r |
| 261124-040934-6f74ca | consensus-liveness-asan-timeout | done |  | yes |  | 11-24 04:09 | the code its mutation reverts, or its test, changed by 1bbef40e6b0a (test/liveness_test.cc) | A2 slow phase at main: a profile above 3x the default's even |
| 261124-041209-359b5d | consensus-rpc-host-stream-gap | done |  |  |  | 11-24 04:20 | consensus-rpc-host-stream-gap's head moved to e416bb002c0b | probe: fetch case with heartbeat stages, 16 runs 8 at once b |
| 261124-051453-300809 | consensus-driver-pipelined-sim | cancelled |  |  |  | 11-24 05:17 | consensus-driver-pipelined-sim's head moved to 8500a7b0f309 | sh -c 'o=$(SIM_DRIVER_SEEDS=60 SIM_DRIVER_PIPELINE=1 build/c |
| 261124-051459-46bbc1 | consensus-driver-pipelined-sim | cancelled |  |  |  | 11-24 05:17 | the code its mutation reverts, or its test, changed by 8500a7b0f309 (test/driver_simulation.cc) | /Users/kronuz/code/Kronuz/consensus-wt/detent/consensus-driv |
| 261124-051502-f9339b | consensus-driver-pipelined-sim | cancelled |  |  |  | 11-24 05:17 | consensus-driver-pipelined-sim's head moved to 8500a7b0f309 | /Users/kronuz/code/Kronuz/consensus-wt/detent/consensus-driv |
| 261124-051723-737f3b | consensus-driver-pipelined-sim | cancelled |  |  |  | 11-24 05:23 | consensus-driver-pipelined-sim's head moved to 19c0727cf5aa | sh -c 'o=$(SIM_DRIVER_SEEDS=60 SIM_DRIVER_PIPELINE=1 build/c |
| 261124-051728-97bb63 | consensus-driver-pipelined-sim | cancelled |  | yes |  | 11-24 05:23 | the code its mutation reverts, or its test, changed by 19c0727cf5aa (test/driver_simulation.cc) | /Users/kronuz/code/Kronuz/consensus-wt/detent/consensus-driv |
| 261124-051730-68fdcb | consensus-driver-pipelined-sim | cancelled |  |  |  | 11-24 05:23 | consensus-driver-pipelined-sim's head moved to 19c0727cf5aa | /Users/kronuz/code/Kronuz/consensus-wt/detent/consensus-driv |
| 261124-060107-81fe3f | journal-replaces-wal | failed |  |  |  | 11-24 06:01 | journal-replaces-wal's head moved to 6535096f592e | test_loop_yield whole at the group-commit fix (log entries p |
| 261124-060707-907c80 | consensus-liveness-asan-timeout | cancelled |  |  |  | 11-24 06:17 | consensus-liveness-asan-timeout's head moved to e71996d94656 | A3 new harness drives cores as main's: trace hash, LIVENESS_ |
| 261124-060708-478fe7 | consensus-liveness-asan-timeout | cancelled |  |  |  | 11-24 06:17 | consensus-liveness-asan-timeout's head moved to e71996d94656 | A3 core mutants 0-9 old vs new |
| 261124-060709-6fad07 | consensus-liveness-asan-timeout | cancelled |  |  |  | 11-24 06:17 | consensus-liveness-asan-timeout's head moved to e71996d94656 | A3 core mutants 9- old vs new |
| 261124-060711-d7e273 | consensus-liveness-asan-timeout | cancelled |  |  |  | 11-24 06:17 | consensus-liveness-asan-timeout's head moved to e71996d94656 | A3 custom mutants old vs new |
| 261124-060728-146185 | consensus-liveness-asan-timeout | cancelled |  |  |  | 11-24 06:17 | consensus-liveness-asan-timeout's head moved to e71996d94656 | A1 per-phase ASan time and events of main's harness (old), a |
| 261124-070250-1fa08a | drain-yields | cancelled |  |  |  | 11-24 07:17 | drain-yields's head moved to 2350013993b4 | drain-yields targeted: drain_yields, job_scheduling, campaig |
| 261124-070728-3cfde4 | consensus-liveness-asan-timeout | cancelled |  |  |  | 11-24 07:26 | consensus-liveness-asan-timeout's head moved to c4c70f8dc215 | A2 ASan plain old vs new, same host alone, new within 90 s |
| 261124-070734-812467 | drain-yields | cancelled |  |  |  | 11-24 07:17 | the code its mutation reverts, or its test, changed by 2350013993b4 (scripts/campaign_tool/worker.py, tests/test_drain_yields.py) | A1 without the fix: test_drain_yields.Yielding at main |
| 261124-070741-dcd9fc | drain-yields | cancelled |  |  |  | 11-24 07:17 | the code its mutation reverts, or its test, changed by 2350013993b4 (scripts/campaign_tool/worker.py, tests/test_drain_yields.py) | A2 without the fix: test_drain_yields.Plan.test_a_deferred_d |
| 261124-070811-1e9e2b | drain-yields | cancelled |  |  |  | 11-24 07:17 | drain-yields's head moved to 2350013993b4 | A4 replay of 2026-11-23 06:00 to 11-24 06:00, main against h |
| 261124-091232-d34539 | drain-yields | done |  |  |  | 11-24 09:17 | drain-yields's head moved to 2d013b8a2c7a | A5 rerun at head: test_job_store.CiCache.test_a_ci_answer_la |
| 261124-093257-01f8b0 | evidence-once | failed |  |  |  | 11-24 10:32 | evidence-once's head moved to 9ed476c5437b | A6 suite shard 1 of 2 |
| 261124-093258-fb0f95 | evidence-once | failed |  |  |  | 11-24 10:32 | evidence-once's head moved to 9ed476c5437b | A6 suite shard 2 of 2 |
| 261124-093300-ee7743 | evidence-once | done |  |  |  | 11-24 10:32 | evidence-once's head moved to 9ed476c5437b | A5 replay of journal-replaces-wal under the holds |
| 261124-093309-389085 | evidence-once | done |  | yes |  | 11-24 10:32 | the code its mutation reverts, or its test, changed by 9ed476c5437b (tests/test_evidence_once.py) | A1 fails without the fix |
| 261124-093311-3eb36d | evidence-once | done |  | yes |  | 11-24 10:32 | the code its mutation reverts, or its test, changed by 9ed476c5437b (tests/test_evidence_once.py) | A2 fails without the fix |
| 261124-093313-5ce747 | evidence-once | done |  | yes |  | 11-24 10:32 | the code its mutation reverts, or its test, changed by 9ed476c5437b (tests/test_evidence_once.py) | A3 fails without the fix |
| 261124-093315-f9b121 | evidence-once | done |  | yes |  | 11-24 11:04 | the code its mutation reverts, or its test, changed by 957337a25f19 (scripts/campaign_tool/ci.py, tests/test_ci_reuse.py) | A8 fails without the fix |
| 261124-093317-9bfeed | evidence-once | done |  | yes |  | 11-24 10:32 | the code its mutation reverts, or its test, changed by 9ed476c5437b (tests/test_evidence_once.py) | A9 fails without the fix |
| 261124-093319-4f1aee | evidence-once | done |  | yes |  | 11-24 10:32 | the code its mutation reverts, or its test, changed by 9ed476c5437b (tests/test_evidence_once.py) | A10 fails without the fix |
| 261124-110339-12e18b | completion-flush-mode | done |  |  |  | 11-24 11:11 | completion-flush-mode's head moved to b4600a82a8d3 | durability review probes P1-P5, P7 (adapted to F3/F7 interna |
| 261124-110342-c05f38 | completion-flush-mode | done |  |  |  | 11-24 11:11 | completion-flush-mode's head moved to b4600a82a8d3 | durability review P6 mutants g1-g6 (g5 anchor adapted to F7) |
| 261124-111619-8a04c5 | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | authority pages: per-seal build at 5M, 2048-change seals, wr |
| 261124-111620-0bbbdb | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | authority pages: commit path at 100K, rotation 1 (none threa |
| 261124-111620-a9701c | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | authority pages: commit path at 100K, rotation 2 (thread inl |
| 261124-111621-1c41a2 | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | authority pages: commit path at 100K, rotation 3 (inline wri |
| 261124-111622-6718ae | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | authority pages: per-seal build at 100K, 2048-change seals,  |
| 261124-111623-31f7f5 | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | bash bench/authority_pages/run.sh smoke at 67b76b6c7fa8 |
| 261124-111623-b18370 | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | bash bench/authority_pages/run.sh paced 10 500000 0.98 4 40  |
| 261124-111624-56374f | authority-pages-design | skipped |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | bash bench/authority_pages/run.sh lag '10 500000 1 warm 1000 |
| 261124-111629-fea86a | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | authority-pages-design check suite at 67b76b6c7fa8 |
| 261124-111638-e08fc4 | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | authority-pages-design's head moved to ebc5b49abd85 | check.py t interval and root model tests |
| 261124-111650-5bc59c | authority-pages-design | cancelled |  |  |  | 11-24 11:45 | the code its mutation reverts, or its test, changed by ebc5b49abd85 (bench/authority_pages/test_root_model.py) | R1 mutant: relay strips roots, agent publishes rootless; tes |
| 261124-120331-87d38d | catalog-restructure | done |  |  |  | 11-24 12:13 | catalog-restructure's head moved to a4223957575a | step 1 fnsizes: catalog test binaries Release+LTO, main vs s |
| 261124-120349-3bdf6e | catalog-restructure | cancelled |  |  |  | 11-24 12:13 | catalog-restructure's head moved to a4223957575a | step 1 selfcontained: each catalog header compiles alone |
| 261124-120946-4419ea | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a2-c3 fails without its fix |
| 261124-120948-87bbe6 | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a2-c4 fails without its fix |
| 261124-120950-91b402 | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a2-c5 fails without its fix |
| 261124-120952-edac2c | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a2-r2 fails without its fix |
| 261124-120954-363de5 | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a3 fails without its fix |
| 261124-120956-98eae9 | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a3-c8 fails without its fix |
| 261124-121000-e69d59 | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a9 fails without its fix |
| 261124-121002-22fe66 | evidence-once | done |  | yes |  | 11-24 13:25 | the code its mutation reverts, or its test, changed by 8dd499dca5f0 (tests/test_evidence_once.py) | a10 fails without its fix |
| 261124-121003-194206 | evidence-once | cancelled |  |  |  | 11-24 13:25 | evidence-once's head moved to 8dd499dca5f0 | A6 suite shard 1 of 2 |
| 261124-121005-deb892 | evidence-once | cancelled |  |  |  | 11-24 13:25 | evidence-once's head moved to 8dd499dca5f0 | A6 suite shard 2 of 2 |
| 261124-123054-1bea5f | consensus-fetch-oversize-abort | done |  | yes |  | 11-24 12:30 | the code its mutation reverts, or its test, changed by ea48bc8bd90f (test/transport/rpc_host_test.cc) | A1 fetch-dead fails without asking again (mutant fetch-not-a |
| 261124-125737-1d97f0 | split-detent | failed |  |  |  | 11-24 13:01 | split-detent's head moved to 0793c89405eb | restart_wake x20 at split head |
| 261124-132220-4ce8df | consensus-next-deadline-removal | done |  |  |  | 11-24 13:31 | consensus-next-deadline-removal's head moved to d9c774713f90 | A1/A2 core_deadline_test ASan at the fix |
| 261124-132225-bcb45d | consensus-next-deadline-removal | done |  | yes |  | 11-24 13:22 | the code its mutation reverts, or its test, changed by e42c01ce8dd6 (include/consensus/core.h) | A1/A2 core_deadline_test fails at main's core.h (d31b547) |
| 261124-132230-a79939 | consensus-next-deadline-removal | cancelled |  |  |  | 11-24 13:31 | consensus-next-deadline-removal's head moved to d9c774713f90 | A3 held Ticks (all holdable) == stepped, 4 profiles, 20 seed |
| 261124-132235-b8ca66 | consensus-next-deadline-removal | done |  | yes |  | 11-24 13:22 | the code its mutation reverts, or its test, changed by e42c01ce8dd6 (include/consensus/core.h) | A3 probe fails at main's core.h (d31b547) |
| 261124-133203-d41f93 | consensus-next-deadline-removal | cancelled |  |  |  | 11-24 14:06 | consensus-next-deadline-removal's head moved to 47ea920911a7 | A3 held Ticks (unguarded harness) == stepped, 4 profiles, 20 |
| 261124-133815-4fe342 | first-read-1ms | cancelled |  |  |  | 11-24 13:42 | first-read-1ms's head moved to 3f0d12cb6b00 | A1 profile: first-read marks, four cells |
| 261124-141933-6502f0 | consensus-next-deadline-removal | done |  | yes |  | 11-24 14:19 | the code its mutation reverts, or its test, changed by fcf7f66ef064 (docs/mechanisms/deadlines.md, include/consensus/core.h) | R1 plan-vs-Tick: core_deadline_test fails at d9c7747's core  |
| 261124-144143-080cef | first-read-1ms | cancelled |  |  |  | 11-24 14:50 | first-read-1ms's head moved to dee581729631 | first-read screen at head vs main, stopped (strict, not A2) |
| 261124-144154-201723 | first-read-1ms | done |  |  |  | 11-24 14:50 | first-read-1ms's head moved to dee581729631 | reader_bench hot/scattered 1 and 8 threads, head vs main (st |
| 261124-144440-4f5fff | steady-tests | done |  | yes |  | 11-24 14:44 | the code its mutation reverts, or its test, changed by 2365afc14827 (tests/test_quests.py) | A2: T1 x10 without the working-journal fix (race b) |
| 261124-155012-ce63fe | first-read-1ms | cancelled |  |  |  | 11-24 15:51 | first-read-1ms's head moved to bfad77333586 | A1 profile: first-read marks, four cells at a34834dbd778 |
| 261124-155456-b57f68 | first-read-1ms | cancelled |  |  |  | 11-24 18:00 | first-read-1ms's head moved to f35ad03a667f | A2 gate exclusive stopped:1000, interleaved vs main |
| 261124-155500-f39f9c | first-read-1ms | cancelled |  |  |  | 11-24 18:00 | first-read-1ms's head moved to f35ad03a667f | A2 gate exclusive running:1, interleaved vs main |
| 261124-155507-a4b568 | first-read-1ms | cancelled |  |  |  | 11-24 18:00 | first-read-1ms's head moved to f35ad03a667f | A2 gate exclusive running:1000, interleaved vs main |
| 261124-155516-489edc | first-read-1ms | cancelled |  |  |  | 11-24 18:00 | first-read-1ms's head moved to f35ad03a667f | A1 profile: first-read marks, four cells at e52669a79d29 |
| 261124-164825-698b39 | steady-tests | done |  | yes |  | 11-24 16:50 | the code its mutation reverts, or its test, changed by 6d1d7a6a439f (tests/test_quiet.py) | lock test with main's core.py (mutant) |
| 261124-173759-8e96a2 | evidence-once | cancelled |  |  |  | 11-24 17:41 | evidence-once's head moved to 2db62f2f0d40 | A5 replay of journal-replaces-wal under the lifecycle table  |
| 261124-174925-772f59 | first-read-1ms | done |  |  |  | 11-24 18:16 | first-read-1ms's head moved to ebb4c103dbc3 | review correctness: table probes and mutants (r2) |
| 261124-175145-91f3ce | evidence-once | cancelled |  |  |  | 11-24 18:54 | evidence-once's head moved to 6bf23e942ae4 | A5 replay of journal-replaces-wal under the lifecycle table |
| 261124-175434-9c056a | relay-mirror-idle-wake | cancelled |  |  |  | 11-24 19:12 | relay-mirror-idle-wake's head moved to 29c321695119 | A2: publish-to-relay latency at 250 ms, fix 80393d76 vs main |
| 261124-175435-2b809c | relay-mirror-idle-wake | cancelled |  |  |  | 11-24 19:12 | relay-mirror-idle-wake's head moved to 29c321695119 | A2: publish-to-relay latency at 10 ms, fix 80393d76 vs main  |
| 261124-181616-ba7156 | pin-wave | cancelled |  |  |  | 11-24 18:19 | pin-wave's head moved to 7f5fa78bbb7b | sh -c 'sed -i '"'"''"'"' '"'"'s/FetchContent_MakeAvailable(c |
| 261124-182423-a52d56 | first-read-1ms | cancelled |  |  |  | 11-24 19:05 | first-read-1ms's head moved to 08cca4694663 | A2 gate exclusive stopped:1000, interleaved vs main 34fe15ad |
| 261124-182424-19a38a | first-read-1ms | cancelled |  |  |  | 11-24 19:05 | first-read-1ms's head moved to 08cca4694663 | A2 gate exclusive running:1, interleaved vs main 34fe15adf00 |
| 261124-182426-4f29fe | first-read-1ms | cancelled |  |  |  | 11-24 19:05 | first-read-1ms's head moved to 08cca4694663 | A2 gate exclusive running:1000, interleaved vs main 34fe15ad |
| 261124-182428-337614 | first-read-1ms | cancelled |  |  |  | 11-24 19:05 | first-read-1ms's head moved to 08cca4694663 | A1 profile: first-read marks, four cells at 244990b903c3 |
| 261124-182953-399223 | pin-wave | failed |  |  |  | 11-24 18:33 | pin-wave's head moved to 8ffe684d1757 | sh -c 'cmake -S . -B .scratch/build -DCMAKE_BUILD_TYPE=Relea |
| 261124-185647-29ad76 | field-check-at-map | cancelled |  |  |  | 11-24 19:00 | field-check-at-map's head moved to aaf38cd2ddff | A3 row d1000s4 x1000 at prospect c99e6be: base, proto and A/ |
| 261124-185649-bbc152 | field-check-at-map | cancelled |  |  |  | 11-24 19:00 | field-check-at-map's head moved to aaf38cd2ddff | A3 row d1000s10 x1000 at prospect c99e6be: base, proto and A |
| 261124-190051-bc3346 | consensus-fetch-oversize-abort | done |  | yes |  | 11-24 19:01 | the code its mutation reverts, or its test, changed by afe0d312c3c6 (test/transport/rpc_host_test.cc) | fetch-gone under TSan fails when the peer exits by _exit (b0 |
| 261124-191358-2c98e3 | relay-mirror-idle-wake | cancelled |  |  |  | 11-24 19:48 | relay-mirror-idle-wake's head moved to 75021884ad2b | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-191402-bcf6ff | relay-mirror-idle-wake | cancelled |  |  |  | 11-24 19:48 | the code its mutation reverts, or its test, changed by 75021884ad2b (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-191411-92866f | relay-mirror-idle-wake | cancelled |  |  |  | 11-24 19:48 | relay-mirror-idle-wake's head moved to 75021884ad2b | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261124-191423-7888d0 | relay-mirror-idle-wake | cancelled |  |  |  | 11-24 19:48 | relay-mirror-idle-wake's head moved to 75021884ad2b | ctest --test-dir .scratch/build -V -R '^test_relay_hung$' at |
| 261124-191432-a5cd86 | relay-mirror-idle-wake | cancelled |  |  |  | 11-24 19:48 | relay-mirror-idle-wake's head moved to 75021884ad2b | ctest --test-dir .scratch/build -V -R '^test_relay_cut-off$' |
| 261124-204700-cfc2f7 | journal-recovery-refill | done |  | yes |  | 11-24 20:47 | the code its mutation reverts, or its test, changed by a6fff53995ce (docs/mechanisms/admission.md, include/journal/admission.h, test/admission_test.cc) | A2 fails-without: admission_test recovery at main's admissio |
| 261124-212655-c6962c | consensus-fetch-alongside-loop-stall | cancelled |  | yes |  | 11-24 21:27 | consensus-fetch-alongside-loop-stall's head moved to ee78a292784d | lags at the fix: serving loops' longest turn, 10 plain runs |
| 261124-212659-d0b200 | consensus-fetch-alongside-loop-stall | cancelled |  | yes |  | 11-24 21:27 | consensus-fetch-alongside-loop-stall's head moved to ee78a292784d | A2: fetch-alongside with node 2's replies 6 s slow passes at |
| 261124-212704-2b98ad | consensus-fetch-alongside-loop-stall | done |  | yes |  | 11-24 21:27 | the code its mutation reverts, or its test, changed by 1af7530c3b9c (test/transport/groups_test.cc) | A2 fails without: same case at main + knob (reader builds on |
| 261124-212724-a26bae | consensus-fetch-alongside-loop-stall | cancelled |  | yes |  | 11-24 21:27 | consensus-fetch-alongside-loop-stall's head moved to ee78a292784d | A3: 25 runs of fetch-alongside beside 4 burners at the fix |
| 261124-212804-eb47f1 | consensus-fetch-alongside-loop-stall | done |  |  |  | 11-24 21:49 | consensus-fetch-alongside-loop-stall's head moved to ee77b26740c2 | lags at the fix: serving loops' longest turn, 10 plain runs |
| 261124-212808-829111 | consensus-fetch-alongside-loop-stall | cancelled |  | yes |  | 11-24 21:49 | consensus-fetch-alongside-loop-stall's head moved to ee77b26740c2 | A2: fetch-alongside with node 2's replies 6 s slow passes at |
| 261124-212812-9fd35e | consensus-fetch-alongside-loop-stall | cancelled |  | yes |  | 11-24 21:49 | consensus-fetch-alongside-loop-stall's head moved to ee77b26740c2 | A3: 25 runs of fetch-alongside beside 4 burners at the fix |
| 261124-214629-09b395 | evidence-once | cancelled |  |  |  | 11-24 22:22 | evidence-once's head moved to 7dbb859a097d | A6 suite shard 2 of 2 |
| 261124-215649-56b54a | consensus-fetch-alongside-loop-stall | done |  | yes |  | 11-24 21:57 | the code its mutation reverts, or its test, changed by 4fa72a5cd9df (test/transport/rpc_host_test.cc) | A2 rpc_host fails without: same at main + knob (reader copie |
| 261124-220506-8f8cec | journal-replaces-wal | done |  |  |  | 11-24 22:22 | journal-replaces-wal's head moved to 0fffbb26a40b | round-3 review L1: 12 concurrent writers (half ack=none) + s |
| 261124-220841-6c01fb | journal-replaces-wal | done |  |  |  | 11-24 22:22 | journal-replaces-wal's head moved to 0fffbb26a40b | round-3 review L1 bulk: 125 MiB RESTORE at ack=none and quor |
| 261124-225605-635aa9 | consensus-group-last | done |  | yes |  | 11-24 23:03 | the code its mutation reverts, or its test, changed by dff54e42e806 (docs/DRIVER.md) | sh -c 'cmake -G Ninja -S . -B /Users/kronuz/.scratch/xapiand |
| 261124-231353-1ad1c6 | rocksdb-parity | done |  |  |  | 11-25 02:01 | rocksdb-parity's head moved to 34791d518424 | task 7 rows: tenx1 and twox1 at 19ddcbd0 vs RocksDB 11.11 pi |
| 261124-233717-f5e430 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233721-7bae55 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233725-c02fa6 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_relay/http_upstream.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233730-a95aa5 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233734-b457de | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233739-86bdee | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233743-924fd7 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233748-de8d7a | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233752-694f7a | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233757-fab66e | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233802-d2e0b5 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_authority/namespace_sessions.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233806-589a92 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233811-6aa80b | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233815-d50bfc | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233819-2443ee | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233824-aa3d6e | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233828-8e3455 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233833-e40242 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233838-9a08ad | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | ctest --test-dir .scratch/build -V -R '^test_client_reset$'  |
| 261124-233842-de1dba | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_client_reset$'  |
| 261124-233847-d27d26 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261124-233851-8c0429 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh, src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261124-233856-4d800e | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (include/detent_relay/http_upstream.hh, include/detent_relay/namespace_relay.hh, src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh) | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261124-233901-c578fd | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | ctest --test-dir .scratch/build -V -R '^test_relay_hung$' at |
| 261124-233905-9e80bf | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (include/detent_relay/http_upstream.hh, include/detent_relay/namespace_relay.hh, src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh) | ctest --test-dir .scratch/build -V -R '^test_relay_hung$' at |
| 261124-233910-6acdab | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | ctest --test-dir .scratch/build -V -R '^test_relay_cut-off$' |
| 261124-233914-0d0617 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | the code its mutation reverts, or its test, changed by 5f601d6b23cd (include/detent_relay/http_upstream.hh, include/detent_relay/namespace_relay.hh, src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh) | ctest --test-dir .scratch/build -V -R '^test_relay_cut-off$' |
| 261124-233923-494ac5 | relay-mirror-idle-wake | done |  |  |  | 11-25 03:43 | relay-mirror-idle-wake's head moved to f550d3a25585 | bash -c 'bash bench/idle-wakeups/compare.sh latency "$JOB_RE |
| 261124-233927-d29ae2 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:43 | relay-mirror-idle-wake's head moved to f550d3a25585 | bash -c 'bash bench/idle-wakeups/compare.sh latency "$JOB_RE |
| 261124-234020-0cb2a9 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:43 | superseded by 261125-034343-bbe132 | relay-mirror-idle-wake check suite at 5bde2b99cae5 |
| 261125-000324-c1acff | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | review r4: seal_late_park (Release) |
| 261125-000329-ded940 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | review r4: seal_late_park (TSan) |
| 261125-000334-fb7bf1 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | review r4: test_http_upstream x5 (TSan) |
| 261125-002106-d9444f | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:34 | relay-mirror-idle-wake's head moved to 5f601d6b23cd | review r4: seal_window (authority, unmirrored writes; 600 ms |
| 261125-003938-bb7451 | pin-wave | cancelled | yes | yes |  | - | - | pin-wave check native at dda447e3bb5b |
| 261125-010306-5d2928 | evidence-once | cancelled | yes |  |  | - | - | review correctness r3: hold: every entry point and status |
| 261125-010311-15f8d1 | evidence-once | cancelled | yes |  |  | - | - | review correctness r3: mutant footprint after 2e23b09 |
| 261125-010313-cf663a | evidence-once | cancelled | yes |  |  | - | - | '--commit 6bf23e9' --minutes 20 --what 'review correctness r |
| 261125-010316-6d9937 | evidence-once | cancelled | yes |  |  | - | - | '--commit 2e23b09' --minutes 20 --what 'review correctness r |
| 261125-010318-9f39a2 | evidence-once | cancelled | yes |  |  | - | - | review correctness r3: C14 attribution: filter and differ |
| 261125-010323-c0ac88 | evidence-once | cancelled | yes |  |  | - | - | '--commit 7dbb859' --minutes 30 --what 'review correctness r |
| 261125-010326-0e9624 | evidence-once | cancelled | yes |  |  | - | - | review correctness r3: reach surveys: task mutants, tagged g |
| 261125-013258-77d915 | rocksdb-parity | done |  |  |  | 11-25 02:01 | rocksdb-parity's head moved to 34791d518424 | rocksdb-parity check build-test at 31fcb7b3af0b |
| 261125-014205-8b80b9 | evidence-once | cancelled | yes |  |  | - | - | fix round 3 tests at head |
| 261125-014221-591634 | evidence-once | done |  | yes |  | 11-25 01:59 | the code its mutation reverts, or its test, changed by ac6658f60f36 (tests/test_evidence_once.py) | a1-d9 fails without its fix |
| 261125-014223-32d197 | evidence-once | done |  | yes |  | 11-25 01:59 | the code its mutation reverts, or its test, changed by ac6658f60f36 (tests/test_evidence_once.py) | a1-n19 fails without its fix |
| 261125-014225-f998e5 | evidence-once | done |  | yes |  | 11-25 01:59 | the code its mutation reverts, or its test, changed by ac6658f60f36 (tests/test_evidence_once.py) | a3-d8 fails without its fix |
| 261125-014227-29cd2c | evidence-once | done |  | yes |  | 11-25 01:59 | the code its mutation reverts, or its test, changed by ac6658f60f36 (tests/test_evidence_once.py) | a3-c22 fails without its fix |
| 261125-014228-556752 | evidence-once | cancelled | yes |  |  | - | - | A6 suite shard 1 of 2 |
| 261125-014230-4410d4 | evidence-once | cancelled | yes |  |  | - | - | A6 suite shard 2 of 2 |
| 261125-014232-5daffd | evidence-once | cancelled | yes |  |  | - | - | A5 replay through the head's own journal_states/ready/set_at |
| 261125-014330-1f8213 | evidence-once | cancelled | yes |  |  | - | - | evidence-once check targeted at 1081cb8e496d |
| 261125-020618-9f6c9c | rocksdb-parity | done |  |  |  | 11-25 02:07 | rocksdb-parity's head moved to 54b4c043c552 | step 2 tests: merge_policy, background_merge |
| 261125-020727-610311 | rocksdb-parity | done |  |  |  | 11-25 03:39 | rocksdb-parity's head moved to 8888ecf28fcf | step 2 exclusive A/B with A/A: runs set 3 trials, readall ov |
| 261125-022340-33344a | consensus-inline-sync-loop | done |  | yes |  | 11-25 02:43 | the code its mutation reverts, or its test, changed by 9f1419472e00 (bench/netlab/node.cc, docs/DRIVER.md, test/transport/groups_test.cc, test/transport/mutant_commit.py) | F1/F2 fails without: SyncThread (7a9ae86) races in fetch-alo |
| 261125-031224-b0beee | first-read-1ms | cancelled | yes | yes |  | - | - | A2 gate exclusive stopped:1 at the round 3 head, cell_pass ( |
| 261125-031228-873097 | first-read-1ms | cancelled | yes |  |  | 11-25 05:55 | first-read-1ms's head moved to 80f3cf09f89b | A2 gate exclusive stopped:1000 at the round 3 head, cell_pas |
| 261125-031230-95829a | first-read-1ms | cancelled | yes |  |  | 11-25 05:55 | first-read-1ms's head moved to 80f3cf09f89b | A2 gate exclusive running:1 at the round 3 head, cell_pass ( |
| 261125-031233-4a1cfb | first-read-1ms | cancelled | yes |  |  | 11-25 05:55 | first-read-1ms's head moved to 80f3cf09f89b | A2 gate exclusive running:1000 at the round 3 head, cell_pas |
| 261125-033050-247c98 | strata-journal-behind | done |  | yes |  | 11-25 03:43 | the code its mutation reverts, or its test, changed by 0b3d0092d3d2 (docs/mechanisms/group-install.md, docs/mechanisms/replication-group.md) | mutant no-busy-retry |
| 261125-033054-178f63 | strata-journal-behind | done |  | yes |  | 11-25 03:43 | the code its mutation reverts, or its test, changed by 0b3d0092d3d2 (docs/mechanisms/group-install.md, docs/mechanisms/replication-group.md) | mutant pin-at-head |
| 261125-033057-a58c2b | strata-journal-behind | done |  | yes |  | 11-25 03:43 | the code its mutation reverts, or its test, changed by 0b3d0092d3d2 (docs/mechanisms/group-install.md, docs/mechanisms/replication-group.md) | mutant repair-epoch-dropped |
| 261125-033101-eb5028 | strata-journal-behind | done |  | yes |  | 11-25 03:43 | the code its mutation reverts, or its test, changed by 0b3d0092d3d2 (docs/mechanisms/group-install.md, docs/mechanisms/replication-group.md) | mutant stage-head-unchecked |
| 261125-033120-14f397 | strata-journal-behind | done |  |  |  | 11-25 03:50 | strata-journal-behind's head moved to 63ff377350fd | confirm 0ee55a: sim corruption trace at D5 |
| 261125-033123-d47653 | strata-journal-behind | done |  |  |  | 11-25 03:50 | strata-journal-behind's head moved to 63ff377350fd | confirm 991b02: busy probe at D5 |
| 261125-033134-b6ba15 | strata-journal-behind | done |  |  |  | 11-25 03:50 | strata-journal-behind's head moved to 63ff377350fd | strata-journal-behind check build-test at e084e32d26fc |
| 261125-033905-9f2de8 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 05:00 | the code its mutation reverts, or its test, changed by 02444cad97e6 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261125-033909-b0740b | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261125-033933-ac469a | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-033956-509945 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 05:00 | the code its mutation reverts, or its test, changed by 02444cad97e6 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034005-23cdb1 | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:00 | the code its mutation reverts, or its test, changed by 02444cad97e6 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034011-9f1416 | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:00 | the code its mutation reverts, or its test, changed by 02444cad97e6 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034016-ed5d3e | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:00 | the code its mutation reverts, or its test, changed by 02444cad97e6 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034045-e43fcd | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:00 | relay-mirror-idle-wake's head moved to 02444cad97e6 | ctest --test-dir .scratch/build -V -R '^test_distribution_se |
| 261125-034052-da3edf | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:00 | relay-mirror-idle-wake's head moved to 02444cad97e6 | ctest --test-dir .scratch/build -V -R '^test_delivery_namesp |
| 261125-034100-0f3c46 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:00 | relay-mirror-idle-wake's head moved to 02444cad97e6 | ctest --test-dir .scratch/build -V -R '^test_client_reset$'  |
| 261125-034107-15fd57 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:00 | relay-mirror-idle-wake's head moved to 02444cad97e6 | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261125-034111-2412e0 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:00 | relay-mirror-idle-wake's head moved to 02444cad97e6 | ctest --test-dir .scratch/build -V -R '^test_relay_hung$' at |
| 261125-034114-2c7d46 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:00 | relay-mirror-idle-wake's head moved to 02444cad97e6 | ctest --test-dir .scratch/build -V -R '^test_relay_cut-off$' |
| 261125-034206-861c71 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:00 | relay-mirror-idle-wake's head moved to 02444cad97e6 | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034209-d0d4dc | relay-mirror-idle-wake | done |  | yes |  | 11-25 03:42 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (CHANGELOG.md, bench/idle-wakeups/paths.py, bench/idle-wakeups/relay_latency.py, bench/idle-wakeups/seal_window.py) | R4-1 seal_late_park at the reviewed head (must fail) |
| 261125-034215-62a666 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:42 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (bench/idle-wakeups/seal_window.py) | R4-1 seal_window at the reviewed head (must fail) |
| 261125-034343-bbe132 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | relay-mirror-idle-wake check suite at f550d3a25585 |
| 261125-035316-b8b4f2 | rocksdb-parity | cancelled | yes |  |  | - | - | full suite at d80addd0 plus the out-of-set tier-test edits ( |
| 261125-035437-7398ae | rocksdb-parity | cancelled | yes |  |  | 11-25 04:16 | rocksdb-parity's head moved to 3292724f7f6b | sh -c 'cmake -G Ninja -S . -B build -DCMAKE_BUILD_TYPE=RelWi |
| 261125-041535-6106a9 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | fix round 4 tests at head |
| 261125-041605-10433c | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c12 fails without its fix |
| 261125-041609-7a3e22 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c13 fails without its fix |
| 261125-041613-79f699 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-d6 fails without its fix |
| 261125-041621-0ad253 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-n11 fails without its fix |
| 261125-041625-8748bc | evidence-once | cancelled | yes |  |  | - | - | a1-c9 fails without its fix |
| 261125-041628-2b4ae6 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c17 fails without its fix |
| 261125-041632-63c5a5 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c17b fails without its fix |
| 261125-041637-d7899a | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c23 fails without its fix |
| 261125-041641-7b3fc2 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c24 fails without its fix |
| 261125-041646-34d6b3 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c26 fails without its fix |
| 261125-041649-8780be | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-d9 fails without its fix |
| 261125-041653-995a9b | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-n19 fails without its fix |
| 261125-041657-3dfbbd | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c29 fails without its fix |
| 261125-041701-4cbda8 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c29h fails without its fix |
| 261125-041705-45ee4a | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c29v fails without its fix |
| 261125-041710-144468 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c31 fails without its fix |
| 261125-041712-dedde3 | rocksdb-parity | cancelled | yes |  |  | 11-25 04:38 | rocksdb-parity's head moved to 60e6cf55a3cb | msg-1 search smoke: 64 runs vs tiers, term/phrase/AND p50/p9 |
| 261125-041715-31563b | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a1-c31m fails without its fix |
| 261125-041719-6829c7 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2 fails without its fix |
| 261125-041723-865e94 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c3 fails without its fix |
| 261125-041728-54b311 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c4 fails without its fix |
| 261125-041728-c7bab8 | rocksdb-parity | cancelled |  |  |  | 11-25 04:38 | rocksdb-parity's head moved to 60e6cf55a3cb | msg-1 search A/B with A/A: 64 runs (and 16) vs tiers, term/p |
| 261125-041732-3d838b | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c5 fails without its fix |
| 261125-041735-3d1226 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-r2 fails without its fix |
| 261125-041740-6b3451 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c14 fails without its fix |
| 261125-041743-3819e2 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c15 fails without its fix |
| 261125-041747-35936c | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c16 fails without its fix |
| 261125-041751-726610 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c21 fails without its fix |
| 261125-041754-93da4e | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c25 fails without its fix |
| 261125-041758-ac1683 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c30 fails without its fix |
| 261125-041802-1b16ff | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a2-c33 fails without its fix |
| 261125-041806-0a8b5c | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a3 fails without its fix |
| 261125-041810-c1839c | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a3-c8 fails without its fix |
| 261125-041814-d55b54 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a3-d5a fails without its fix |
| 261125-041818-ee8a18 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a3-d5b fails without its fix |
| 261125-041822-3b8dbc | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a3-d8 fails without its fix |
| 261125-041826-d88663 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a3-c22 fails without its fix |
| 261125-041831-df7ddf | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a3-c32 fails without its fix |
| 261125-041835-e961a2 | evidence-once | cancelled | yes |  |  | - | - | a8 fails without its fix |
| 261125-041840-3ccc75 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a9 fails without its fix |
| 261125-041844-a67212 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | the code its mutation reverts, or its test, changed by dd740ed0a6b1 (tests/test_evidence_once.py) | a10 fails without its fix |
| 261125-041848-55a682 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | A6 suite shard 1 of 2 |
| 261125-041851-5c9e1c | evidence-once | cancelled | yes |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | A6 suite shard 2 of 2 |
| 261125-041855-0a974a | evidence-once | cancelled | yes |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | C29: the four readers over the store's States, part 00 |
| 261125-041858-2c7fd0 | evidence-once | cancelled | yes |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | C29: the four readers over the store's States, part 01 |
| 261125-041902-8b654d | evidence-once | cancelled | yes |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | C29: the four readers over the store's States, part 02 |
| 261125-041905-bf379e | evidence-once | cancelled | yes |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | C29: the four readers over the store's States, part 03 |
| 261125-042132-c02302 | evidence-once | done |  |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | review correctness r2: C8 D3 guard replay over 72 h |
| 261125-042135-b2f6b1 | evidence-once | done |  |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | review correctness r2: hold rows and uncovered events |
| 261125-042138-4015dc | evidence-once | done |  |  |  | 11-25 04:37 | evidence-once's head moved to dd740ed0a6b1 | review correctness r2: b8544ce and C5 holes |
| 261125-042143-2cfc4f | evidence-once | cancelled | yes |  |  | - | - | evidence-once check targeted at abb5257cbd98 |
| 261125-042735-a72c72 | pin-wave | cancelled | yes |  |  | - | - | pin-wave: test_relay_service A1 layouts x8 at main (3) |
| 261125-042738-2a10f2 | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 layouts x8 at head (2) |
| 261125-042740-5b0baa | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 layouts x8 at head (3) |
| 261125-042911-084970 | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 with every write 1.2 s apart |
| 261125-042912-8dac5b | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 with every write 1.2 s apart |
| 261125-043935-9d680b | rocksdb-parity | cancelled | yes |  |  | - | - | full suite at the layout run cap |
| 261125-045622-7a9de0 | evidence-once | cancelled | yes |  |  | - | - | review correctness r3: guard: rounds whose test failed, at 7 |
| 261125-050127-77b9ec | evidence-once | cancelled | yes |  |  | - | - | design r5: hold_probes_r4 (R16, R18) at the head |
| 261125-050129-19078d | evidence-once | cancelled | yes |  |  | - | - | design r5: guard_probe_r4 (G4t, G7, G12, G13) at the head |
| 261125-050131-8e2140 | evidence-once | cancelled | yes |  |  | - | - | design r5: hold_probes_r5 (R19-R21, uncommitted States, a ta |
| 261125-050133-f4cb2f | evidence-once | cancelled | yes |  |  | - | - | design r5: readers_drift_r5 (the agreement test against drif |
| 261125-050135-1cd67b | evidence-once | cancelled | yes |  |  | - | - | design r5: guard_whatif_r5, 96 h to 11-25 04:00, at the head |
| 261125-050137-17835f | evidence-once | cancelled | yes |  |  | - | - | design r5: guard_whatif_r5, 96 h to its run, at the head |
| 261125-050139-1d1b14 | evidence-once | cancelled | yes |  |  | - | - | design r5: context_r4 (test_context, context per load) at th |
| 261125-050140-6926e1 | evidence-once | cancelled | yes |  |  | - | - | design r5: r2 and r3 harness probes rerun at the head |
| 261125-050209-e116a3 | evidence-once | cancelled | yes |  |  | - | - | design r5: guard_whatif_r5, 96 h to 11-25 04:00, at the head |
| 261125-050211-a9cd23 | evidence-once | cancelled | yes |  |  | - | - | design r5: guard_whatif_r5, 96 h to its run, at the head |
| 261125-050214-425dc8 | evidence-once | cancelled | yes |  |  | - | - | design r5: r2 and r3 harness probes rerun at the head |
| 261125-051031-8103bd | evidence-once | cancelled | yes |  |  | - | - | design r5: hold_probes_r5b (R22, a job two quests share) at  |
| 261125-051313-0412f3 | consensus-inline-sync-loop | done |  | yes |  | 11-25 06:21 | consensus-inline-sync-loop's head moved to 80540ca61cf5 | A5 shard 2 of 2: fetch-alongside on a shared link loop, nati |
| 261125-051315-1359b6 | consensus-inline-sync-loop | done |  | yes |  | 11-25 06:21 | consensus-inline-sync-loop's head moved to 80540ca61cf5 | A2 groups_test, driver, blocking-entry and native-completion |
| 261125-051316-363c84 | consensus-inline-sync-loop | done |  | yes |  | 11-25 06:21 | consensus-inline-sync-loop's head moved to 80540ca61cf5 | A6 reader: the gap bound takes the host's lag |
| 261125-051318-738a52 | consensus-inline-sync-loop | done |  | yes |  | 11-25 06:21 | consensus-inline-sync-loop's head moved to 80540ca61cf5 | F1/F2 TSan: driver, joiner, relayout, fetch-alongside, insta |
| 261125-051912-c12324 | resource-adoption | cancelled | yes |  |  | - | - | D162 A/B: allocators out-of-line hot paths 1567b18 vs 73baa4 |
| 261125-051931-4c08af | resource-adoption | failed |  |  |  | 11-25 05:22 | resource-adoption's head moved to 090679a04d2e | D162 A/B: allocators out-of-line hot paths 1567b18 vs 73baa4 |
| 261125-053207-d64cca | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:32 | the code its mutation reverts, or its test, changed by e200ee50735b (bench/idle-wakeups/seal_window.py) | R5-2 seal_shortwait at the reviewed head (must fail) |
| 261125-053228-f656b3 | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:32 | the code its mutation reverts, or its test, changed by e200ee50735b (bench/idle-wakeups/seal_window.py) | R4-1 seal_window at the reviewed head (must fail) |
| 261125-055021-ea057c | persistent-map-adoption | done |  | yes |  | 11-25 05:56 | persistent-map-adoption's head moved to 69cb8492acf9 | A6: tree-cost A/A/B, baseline private tree vs persistent-map |
| 261125-055028-de0f76 | persistent-map-adoption | done |  | yes |  | 11-25 05:56 | persistent-map-adoption's head moved to 69cb8492acf9 | A9: persistent-map cost bench, 1K-1M keys x batch 1/16/128 x |
| 261125-055700-53c71a | persistent-map-adoption | cancelled | yes |  |  | - | - | A1: private tree body gone (grep), authority builds on persi |
