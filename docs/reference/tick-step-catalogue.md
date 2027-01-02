---
title: Tick step catalogue
parent: Reference
nav_order: 73
---

# Tick step catalogue

Every registered tick step, by group and name, with the lane it runs on, its budget floor and interval in seconds, the
steps it needs, the ports its effects name and its feature map id. `python -m scripts.tick.catalogue render` writes this
page from `scripts.tick.registry.steps()`, and `tests/test_docs_tick.py` fails when it no longer matches the registry.
How a step is added is in [Tick engine steps](tick-engine-steps.md#adding-a-step).

| Step | Group | Lane | Floor | Interval | Needs | Effects | Feature |
|---|---|---|---|---|---|---|---|
| failed panes | agents | slow | 2 | 120 | none | none | none |
| reap | agents | tick | 22 | 60 | automated cleanup, ledger state, stopped branch | inbox, ledger, runtime | swarm-tick-agents-reap |
| recover outages | agents | tick | 2 | 60 | automated cleanup, ledger state, stopped branch | none | none |
| strays | agents | slow | 2 | 120 | drained resume, recover master | none | none |
| ledger health | before | tick | 2 | 120 | none | none | none |
| ledger probe | before | tick | 7 | 120 | ledger watchdog | none | none |
| ledger stop | before | tick | 2 | 60 | ledger health | none | swarm-tick-step-isolation |
| ledger watchdog | before | tick | 2 | 120 | ledger stop | none | none |
| close space | close | tick | 2 | 60 | drained resume | none | none |
| conversations | close | slow | 2 | 120 | none | none | none |
| handoff transfers | close | tick | 2 | 60 | none | none | none |
| session models | close | slow | 2 | 120 | none | none | none |
| settle | close | tick | 2 | 60 | dispatch seat, launch checks, orphans, overrun pass, quiet pass, reap, track outages, verify | none | tick-settle-after-finished-prerequisites |
| heartbeat | closing | closing | 2 | 60 | none | none | none |
| last tick | closing | closing | 2 | 60 | none | none | none |
| status publish | closing | closing | 2 | 60 | health findings | none | tick-status-publish-last-findings |
| step starvation | closing | closing | 2 | 60 | none | inbox | tick-step-starvation |
| dispatch seat | dispatch seat | tick | 2 | 60 | drained resume, quota notice, sleeping | none | dispatch-seat-launch-detached |
| expert seats | dispatch seat | tick | 30 | 60 | drained resume, reap | coordination, inbox, runtime | expert-seat-step |
| drained resume | drained resume | tick | 2 | 60 | automated cleanup, front door give back, ledger state, master move fail over, master start watch, master wake, recover master, sleeping, stopped branch | none | none |
| sleeping | drained resume | tick | 2 | 60 | automated cleanup, ledger state, stopped branch | none | none |
| forced_downscale | master seats | tick | 2 | 60 | automated cleanup, ledger state, orphans, reap, settle, stopped branch | coordination, inbox, ledger, runtime, source_control | forced-downscale |
| master down | master seats | tick | 2 | 60 | drained resume | none | none |
| master scale | master seats | tick | 2 | 60 | drained resume | none | master-fill-launch-detached |
| seat alarm | master seats | tick | 2 | 60 | ledger state | none | kept-placing-steps-first-on-the-placement-worker |
| slave-seats | master seats | tick | 2 | 60 | drained resume | coordination, inbox, ledger, processes, runtime, source_control | slave-seat-launch-detached |
| tick master | master seats | tick | 2 | 60 | drained resume | none | tick-master-launch-detached |
| master alarm | master watch | slow | 2 | 60 | ledger state | none | master-outage-notices |
| night watch | master watch | slow | 22 | 120 | ledger state, sleeping | coordination, ledger, processes, runtime, source_control | night-watch-worker-freshness |
| master drain order | masters | tick | 2 | 60 | drained resume | coordination, inbox | master-drain-order |
| master stall | masters | slow | 2 | 60 | drained resume | none | none |
| master wake | masters | tick | 2 | 60 | ledger state, stopped branch | none | none |
| prompt stall | masters | slow | 2 | 60 | drained resume | none | none |
| retire idle master | masters | slow | 2 | 60 | launch checks, orphans, overrun pass, quiet pass, reap, track outages, verify | none | none |
| seat crons | masters | slow | 2 | 60 | drained resume | coordination, inbox | seat-crons-swarm-document |
| stand in mail | masters | tick | 2 | 60 | drained resume | coordination, inbox | stand-in-seat-mail |
| automated cleanup | observe | tick | 2 | 60 | ledger state | none | none |
| execution reconcile | observe | tick | 2 | 60 | none | none | none |
| exits sweep | observe | tick | 10 | 60 | none | none | exits-sweep-batch-home |
| front door give back | observe | tick | 2 | 60 | recover master, stopped branch | coordination, inbox | front-door-give-back |
| lab capacity | observe | slow | 3 | 60 | none | metrics | lab-capacity-reader |
| launch checks | observe | tick | 2 | 60 | automated cleanup, ledger state, stopped branch | none | none |
| ledger state | observe | tick | 10 | 60 | none | none | none |
| master move fail over | observe | tick | 2 | 60 | stopped branch | none | none |
| master start watch | observe | tick | 2 | 60 | stopped branch | none | none |
| pane evidence | observe | slow | 2 | 120 | none | none | none |
| quota pace sample | observe | slow | 2 | 600 | none | coordination | quota-pace-samples |
| recover master | observe | tick | 2 | 60 | stopped branch | none | none |
| track outages | observe | tick | 6 | 60 | automated cleanup, ledger state, stopped branch | none | none |
| verify | observe | tick | 2 | 60 | automated cleanup, ledger state, stopped branch | none | swarm-tick-observe-verify |
| pass budget | pass setup | tick | 2 | 60 | none | none | none |
| spawn hold clear | pass setup | tick | 2 | 60 | none | none | none |
| bottleneck remedy | placement | tick | 2 | 60 | ledger state | none | none |
| rank pass | placement | tick | 7 | 60 | drained resume | none | rank-compute-on-a-bounded-cpu-worker |
| codex hook order | placement acks | tick | 2 | 60 | sleeping | none | kept-placing-steps-first-on-the-placement-worker |
| lost runner | placement notices | slow | 2 | 60 | drained resume | none | none |
| quota notice | placement notices | tick | 2 | 60 | codex hook order, drained resume, master down, master scale, seat alarm, tick master | none | quota-compute-on-a-bounded-cpu-worker |
| time left | placement notices | slow | 2 | 60 | ledger state | none | none |
| autoscaler alert | reopen passes | slow | 2 | 60 | drained resume | none | swarm-autoscaler-scale-up-alert |
| dev red reopen | reopen passes | tick | 2 | 60 | drained resume | none | none |
| prerequisite reopen | reopen passes | tick | 2 | 60 | dev red reopen | none | none |
| promotion refresh | reopen passes | slow | 2 | 60 | drained resume | none | none |
| config load | start | tick | 2 | 60 | command runner, reboot pass | none | none |
| stopped branch | start | tick | 2 | 60 | config load | none | none |
| grouping release | task passes | tick | 2 | 60 | ledger state | none | none |
| run window | task passes | tick | 2 | 60 | drained resume | none | none |
| size pass | task passes | tick | 2 | 60 | ledger state | none | none |
| orphans | tasks | tick | 2 | 60 | drained resume, reap | none | swarm-tick-events-orphans |
| command runner | wrapper commands | tick | 2 | 60 | none | none | none |
| deliver pending scope | wrapper events | slow | 2 | 60 | tick view | inbox, ledger | deliver-pending-scope-on-settle |
| doc items map | wrapper events | slow | 2 | 60 | drained resume, ledger state, tick view | coordination, ledger | tick-doc-items-map |
| doc report | wrapper events | slow | 2 | 600 | none | none | none |
| done recheck | wrapper events | slow | 2 | 60 | tick view | none | none |
| findings pass | wrapper events | slow | 2 | 60 | health findings | none | none |
| health findings | wrapper events | slow | 8 | 60 | tick view | coordination, host | tick-health-findings-worker |
| hive rollout halt | wrapper events | slow | 2 | 600 | none | host, inbox | hive-rollout-halt-alert |
| ledger event pass | wrapper events | slow | 2 | 60 | tick view | none | none |
| long waits | wrapper events | slow | 2 | 60 | page relay, tick view | inbox, ledger | tick-long-waits |
| master loop | wrapper events | tick | 2 | 120 | live agents, tick view | coordination, inbox | master-loop-seat-inbox |
| merge pass | wrapper events | tick | 2 | 60 | tick view | none | none |
| overrun pass | wrapper events | tick | 2 | 60 | live agents | none | none |
| priorities sweep | wrapper events | slow | 2 | 60 | tick view | none | none |
| progress checks | wrapper events | slow | 2 | 60 | tick view | none | none |
| progress heads | wrapper events | slow | 2 | 60 | tick view | source_control | tick-progress-heads |
| quiet pass | wrapper events | tick | 2 | 60 | none | none | none |
| restart check | wrapper events | slow | 20 | 600 | none | ledger | workstation-restart-check |
| stall watch | wrapper events | tick | 18 | 60 | live agents, tick view | none | none |
| waits end | wrapper events | tick | 3 | 60 | tick view | none | none |
| hive drain notice | wrapper health | slow | 2 | 120 | none | coordination | hive-stop-drain-notice |
| hive sweep | wrapper health | slow | 2 | 600 | none | coordination | hive-quiet-sweep |
| host pressure | wrapper health | slow | 2 | 120 | none | none | none |
| prompt backlog | wrapper health | slow | 2 | 120 | none | none | none |
| intent check | wrapper intent | tick | 8 | 60 | none | none | none |
| bottleneck status | wrapper metrics | slow | 2 | 120 | none | none | none |
| inbox wake | wrapper metrics | slow | 2 | 60 | page relay | none | none |
| knowledge warm | wrapper metrics | slow | 2 | 60 | none | host | tick-knowledge-warm |
| metrics record | wrapper metrics | slow | 29 | 600 | health findings | none | metrics-report-process |
| note index fill | wrapper metrics | slow | 2 | 60 | none | host | note-write-bounded-index |
| snapshot job | wrapper metrics | tick | 2 | 600 | none | none | none |
| delivery week | wrapper phases | slow | 2 | 600 | none | host | swarm-weekly-delivery-metrics |
| dependency audit | wrapper phases | tick | 2 | 60 | none | none | swarm-ordering-dependency-audit |
| focus id push | wrapper phases | slow | 2 | 60 | none | coordination, inbox | swarm-focus-id-push |
| focus unclaimed | wrapper phases | tick | 2 | 60 | none | coordination | swarm-focus-unclaimed-finding |
| freeze expiry | wrapper phases | slow | 2 | 600 | none | ledger | swarm-freeze-expiry |
| generated task cleanup | wrapper phases | tick | 2 | 120 | none | ledger | tick-generated-task-cleanup |
| hold expiry | wrapper phases | slow | 2 | 600 | none | host | swarm-fix-hold-metric-expiry |
| instruction expiry | wrapper phases | slow | 2 | 600 | none | coordination, host | instruction-expiry |
| order waiting | wrapper phases | slow | 2 | 600 | none | coordination | swarm-order-waiting-finding |
| planning after phase | wrapper phases | tick | 12 | 60 | planning and phase pass | none | none |
| planning and phase pass | wrapper phases | tick | 12 | 60 | none | none | none |
| review pass | wrapper phases | tick | 2 | 60 | none | coordination, ledger, source_control | swarm-review-trigger |
| urgent hold | wrapper phases | tick | 2 | 60 | none | none | none |
| workflow runner | wrapper phases | slow | 2 | 60 | drained resume, ledger state, planning and phase pass | host | swarm-workflow-runner |
| hive ledger | wrapper probes | slow | 2 | 120 | none | none | none |
| inbox relay | wrapper probes | tick | 2 | 60 | none | none | none |
| launch slots | wrapper probes | tick | 2 | 60 | none | none | none |
| outage probes | wrapper probes | tick | 2 | 60 | none | none | none |
| reboot pass | wrapper reboot | tick | 2 | 60 | none | none | none |
| refresh job | wrapper refresh | tick | 2 | 600 | none | none | none |
| live agents | wrapper relay | tick | 10 | 60 | page relay | none | tick-live-set-step |
| outbox migration | wrapper relay | tick | 2 | 60 | none | none | none |
| page relay | wrapper relay | tick | 2 | 60 | none | none | swarm-tick-host-page-relay |
| view wait | wrapper relay | tick | 60 | 60 | intent check | none | tick-view-wait-off-scheduler |
| tick view | wrapper view | tick | 3 | 60 | view wait | none | none |
