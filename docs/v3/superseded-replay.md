# superseded-cancel A4: replay of the job store, 2026-11-24/25

`docs/v3/superseded-replay.py` replays the host's job store's submits (2,144) and final landings (43)
of 2026-11-24 and 2026-11-25 through `jobcmds.superseded`, each quest's head, journal and status as
they were at the event (heads by commit time on each quest's first-parent line). Job
261207-130555-cff073 at agent-campaign:a31f681 printed the tables below.

Detent's lead cancelled 38 jobs by hand at 05:48-05:49 on 11-25 (33 on relay-mirror-idle-wake, 5
on pin-wave). The replay cancels 27 of them, hours earlier (relay at 03:39-05:30, pin-wave at its
landing, 04:57). The other 11 it keeps, as evidence's own rules do:
- 9 relay fails-without mutants (A3: f30bfe54, 18ddb924, 0b52a83c, fec99079, 12dcdb61, ccad8b87,
  1188e862, and round 5's 4ac53591 and 59f7958e) whose mutated lines no later head changed: each
  would still have counted (`mutant_moved` finds nothing);
- relay's suite check at f550d3a2 (A5), whose code still counted at the head (`placed_at`);
- pin-wave's strict `layouts x8 at main (3)`, which the worker had claimed at 04:55 (a strict job
  waiting for its hold): a running job finishes.

Nothing the replay cancels counts as evidence at its quest's landing by today's rules (last
column: 0 of 175). 49 of them were cited later by landing records or Evidence sections; each is a
fails-without job whose mutated lines, or a run whose code, had changed by that landing, cited
under the rules of its time, which today's gate rejects. Across every quest, 79 of the replay's
cancels were jobs that in fact ran afterwards, for nothing.

"By hand" in the table is every cancel with no note on 11-25 or 11-26 (it also counts
campaign-v3's 72 evidence-once cancels and pin-wave's check at 00:43, outside the 38).

| Campaign | Quest | Replay cancels | By hand | Both | Hand only | Replay only | Replay only, ran | Replay, cited later | Replay, counts at its landing |
|---|---|---|---|---|---|---|---|---|---|
| campaign-v3 | drain-yields | 5 | 0 | 0 | 0 | 5 | 1 | 0 | 0 |
| campaign-v3 | evidence-once | 26 | 72 | 1 | 71 | 25 | 23 | 11 | 0 |
| campaign-v3 | steady-tests | 2 | 0 | 0 | 0 | 2 | 2 | 2 | 0 |
| detent | authority-pages-design | 10 | 0 | 0 | 0 | 10 | 1 | 0 | 0 |
| detent | consensus-driver-pipelined-sim | 6 | 0 | 0 | 0 | 6 | 0 | 1 | 0 |
| detent | consensus-fetch-alongside-loop-stall | 13 | 0 | 0 | 0 | 13 | 7 | 8 | 0 |
| detent | consensus-fetch-oversize-abort | 2 | 0 | 0 | 0 | 2 | 2 | 2 | 0 |
| detent | consensus-follower-read | 2 | 0 | 0 | 0 | 2 | 1 | 2 | 0 |
| detent | consensus-inline-sync-loop | 1 | 0 | 0 | 0 | 1 | 1 | 1 | 0 |
| detent | consensus-liveness-asan-timeout | 1 | 0 | 0 | 0 | 1 | 1 | 1 | 0 |
| detent | consensus-next-deadline-removal | 4 | 0 | 0 | 0 | 4 | 4 | 3 | 0 |
| detent | first-read-1ms | 6 | 4 | 0 | 4 | 6 | 1 | 0 | 0 |
| detent | journal-recovery-refill | 1 | 0 | 0 | 0 | 1 | 1 | 1 | 0 |
| detent | persistent-map-adoption | 2 | 1 | 0 | 1 | 2 | 2 | 2 | 0 |
| detent | pin-wave | 4 | 6 | 4 | 2 | 0 | 0 | 0 | 0 |
| detent | relay-mirror-idle-wake | 45 | 33 | 23 | 10 | 22 | 8 | 7 | 0 |
| detent | resource-adoption | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 |
| detent | split-detent | 1 | 0 | 0 | 0 | 1 | 1 | 0 | 0 |
| xapiand | catalog-restructure | 2 | 0 | 0 | 0 | 2 | 1 | 0 | 0 |
| xapiand | completion-flush-mode | 2 | 0 | 0 | 0 | 2 | 2 | 0 | 0 |
| xapiand | consensus-join-v2 | 3 | 0 | 0 | 0 | 3 | 3 | 1 | 0 |
| xapiand | field-check-at-map | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 |
| xapiand | file-set-seal-streaming | 1 | 0 | 0 | 0 | 1 | 1 | 1 | 0 |
| xapiand | journal-replaces-wal | 23 | 0 | 0 | 0 | 23 | 9 | 1 | 0 |
| xapiand | rocksdb-parity | 5 | 4 | 2 | 2 | 3 | 2 | 0 | 0 |
| xapiand | strata-journal-behind | 6 | 0 | 0 | 0 | 6 | 6 | 4 | 0 |


| Job | Quest | State | Hand | Cited later | Counts at its landing | Replayed at | Reason | What |
|---|---|---|---|---|---|---|---|---|
| 261124-034500-c0335d | relay-mirror-idle-wake | cancelled |  | yes |  | 11-24 03:51 | relay-mirror-idle-wake's head moved to 80393d761ae5 | A/A idle at 250 ms: main's binaries twice (b06a8102 vs main) |
| 261124-034503-387342 | relay-mirror-idle-wake | done |  |  |  | 11-24 03:51 | relay-mirror-idle-wake's head moved to 80393d761ae5 | A/A latency at 250 ms: main's binaries twice (b06a8102 vs ma |
| 261124-233717-f5e430 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233721-7bae55 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233725-c02fa6 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_relay/http_upstream.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233730-a95aa5 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233734-b457de | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261124-233739-86bdee | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233743-924fd7 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233748-de8d7a | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233752-694f7a | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233757-fab66e | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233802-d2e0b5 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_authority/namespace_sessions.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233806-589a92 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233811-6aa80b | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233815-d50bfc | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233819-2443ee | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233824-aa3d6e | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233828-8e3455 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233833-e40242 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261124-233838-9a08ad | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | ctest --test-dir .scratch/build -V -R '^test_client_reset$'  |
| 261124-233842-de1dba | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_client_reset$'  |
| 261124-233847-d27d26 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261124-233851-8c0429 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh, src/detent_authority/service_runtime.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261124-233856-4d800e | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (include/detent_relay/http_upstream.hh, include/detent_relay/namespace_relay.hh, src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh) | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261124-233901-c578fd | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | ctest --test-dir .scratch/build -V -R '^test_relay_hung$' at |
| 261124-233905-9e80bf | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (include/detent_relay/http_upstream.hh, include/detent_relay/namespace_relay.hh, src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh) | ctest --test-dir .scratch/build -V -R '^test_relay_hung$' at |
| 261124-233910-6acdab | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | ctest --test-dir .scratch/build -V -R '^test_relay_cut-off$' |
| 261124-233914-0d0617 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (include/detent_relay/http_upstream.hh, include/detent_relay/namespace_relay.hh, src/detent_authority/namespace_sessions.cc, src/detent_authority/namespace_sessions.hh) | ctest --test-dir .scratch/build -V -R '^test_relay_cut-off$' |
| 261124-233923-494ac5 | relay-mirror-idle-wake | done |  |  |  | 11-25 03:43 | relay-mirror-idle-wake's head moved to f550d3a25585 | bash -c 'bash bench/idle-wakeups/compare.sh latency "$JOB_RE |
| 261124-233927-d29ae2 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:43 | relay-mirror-idle-wake's head moved to f550d3a25585 | bash -c 'bash bench/idle-wakeups/compare.sh latency "$JOB_RE |
| 261124-234020-0cb2a9 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 04:24 | relay-mirror-idle-wake's head moved to 3bbed75585fe | relay-mirror-idle-wake check suite at 5bde2b99cae5 |
| 261125-000324-c1acff | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | review r4: seal_late_park (Release) |
| 261125-000329-ded940 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | review r4: seal_late_park (TSan) |
| 261125-000334-fb7bf1 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | review r4: test_http_upstream x5 (TSan) |
| 261125-002106-d9444f | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 03:39 | relay-mirror-idle-wake's head moved to cb6ce9f2fd07 | review r4: seal_window (authority, unmirrored writes; 600 ms |
| 261125-003938-bb7451 | pin-wave | cancelled | yes | yes |  | - | - | pin-wave check native at dda447e3bb5b |
| 261125-033905-9f2de8 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 05:30 | the code its mutation reverts, or its test, changed by e200ee50735b (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261125-033909-b0740b | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_http_upstream$' |
| 261125-033933-ac469a | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-033956-509945 | relay-mirror-idle-wake | cancelled | yes |  |  | 11-25 05:30 | the code its mutation reverts, or its test, changed by e200ee50735b (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034005-23cdb1 | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:30 | the code its mutation reverts, or its test, changed by e200ee50735b (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034011-9f1416 | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:30 | the code its mutation reverts, or its test, changed by e200ee50735b (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034016-ed5d3e | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:30 | the code its mutation reverts, or its test, changed by e200ee50735b (src/detent_relay/mirror_service.cc) | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034045-e43fcd | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:30 | relay-mirror-idle-wake's head moved to e200ee50735b | ctest --test-dir .scratch/build -V -R '^test_distribution_se |
| 261125-034052-da3edf | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:30 | relay-mirror-idle-wake's head moved to e200ee50735b | ctest --test-dir .scratch/build -V -R '^test_delivery_namesp |
| 261125-034100-0f3c46 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:30 | relay-mirror-idle-wake's head moved to e200ee50735b | ctest --test-dir .scratch/build -V -R '^test_client_reset$'  |
| 261125-034107-15fd57 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:30 | relay-mirror-idle-wake's head moved to e200ee50735b | ctest --test-dir .scratch/build -V -R '^test_relay_idle$' at |
| 261125-034111-2412e0 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:30 | relay-mirror-idle-wake's head moved to e200ee50735b | ctest --test-dir .scratch/build -V -R '^test_relay_hung$' at |
| 261125-034114-2c7d46 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:30 | relay-mirror-idle-wake's head moved to e200ee50735b | ctest --test-dir .scratch/build -V -R '^test_relay_cut-off$' |
| 261125-034206-861c71 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 05:30 | relay-mirror-idle-wake's head moved to e200ee50735b | ctest --test-dir .scratch/build -V -R '^test_relay_seal_stam |
| 261125-034209-d0d4dc | relay-mirror-idle-wake | done |  | yes |  | 11-25 03:42 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (CHANGELOG.md, bench/idle-wakeups/paths.py, bench/idle-wakeups/relay_latency.py, bench/idle-wakeups/seal_window.py) | R4-1 seal_late_park at the reviewed head (must fail) |
| 261125-034215-62a666 | relay-mirror-idle-wake | cancelled |  |  |  | 11-25 03:42 | the code its mutation reverts, or its test, changed by cb6ce9f2fd07 (bench/idle-wakeups/seal_window.py) | R4-1 seal_window at the reviewed head (must fail) |
| 261125-034343-bbe132 | relay-mirror-idle-wake | cancelled | yes |  |  | - | - | relay-mirror-idle-wake check suite at f550d3a25585 |
| 261125-042735-a72c72 | pin-wave | cancelled | yes |  |  | - | - | pin-wave: test_relay_service A1 layouts x8 at main (3) |
| 261125-042738-2a10f2 | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 layouts x8 at head (2) |
| 261125-042740-5b0baa | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 layouts x8 at head (3) |
| 261125-042911-084970 | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 with every write 1.2 s apart |
| 261125-042912-8dac5b | pin-wave | cancelled | yes |  |  | 11-25 04:57 | quest landed | pin-wave: test_relay_service A1 with every write 1.2 s apart |
| 261125-053207-d64cca | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:32 | the code its mutation reverts, or its test, changed by e200ee50735b (bench/idle-wakeups/seal_window.py) | R5-2 seal_shortwait at the reviewed head (must fail) |
| 261125-053228-f656b3 | relay-mirror-idle-wake | done |  | yes |  | 11-25 05:32 | the code its mutation reverts, or its test, changed by e200ee50735b (bench/idle-wakeups/seal_window.py) | R4-1 seal_window at the reviewed head (must fail) |
