# Traceability: plan tests to code

The design plan lists three acceptance tests per capability, T01A to T18C. This table says which
test in this repository covers each one, and which ones need a real AWS account and therefore were not run.

Status: **local** means covered by an automated test here. **partial** means the local part is covered and the
AWS part is not. **needs AWS** means it can only be shown against real AWS resources.

| Plan test | What it checks | Status | Tests |
|---|---|---|---|
| T01A | Manifest rejects duplicate regions, missing durations, unknown fields | local | `test_config.py::test_t01a_rejects_duplicate_regions_missing_duration_and_unknown_fields` |
| T01B | Local run makes no cloud calls | local | `test_observer_and_evidence.py::test_demo_makes_no_network_connections`, `test_aws_plan.py::test_preflight_offline_reports_not_run` |
| T01C | Wrong account or expired approval provisions nothing | local | `test_aws_plan.py::test_preflight_wrong_account_fails`, `test_experiment.py::test_approval_expires` |
| T02A | Good probe records duration, slot and result | local | `test_probe_and_replication.py::test_t02a_good_probe` |
| T02B | Timeouts, redirects and bad bodies are classified | partial | `test_probe_and_replication.py::test_t02b_bad_answers_are_failures` (no TLS certificate case on loopback) |
| T02C | Clock steps never give negative durations | local | `test_probe_and_replication.py::test_t02c_wall_clock_step_does_not_break_duration` |
| T03A | Duplicate slot delivery stores one row | local | `test_probe_and_replication.py::test_duplicate_scheduler_delivery_replays_instead_of_reprobing`, `test_store_contract.py::test_t04a_create_then_replay` |
| T03B | Conflicting outcome keeps the original | local | `test_store.py::test_create_only_replay_and_conflict`, `test_store_contract.py::test_t04a_conflict_never_overwrites` |
| T03C | A dropped invocation shows as a gap | local | `test_history_api.py::test_history_reports_trailing_gap_when_writer_stops`, `test_metrics.py::test_marker_gaps` |
| T04A | A region cannot write another region's stream | partial | `test_store.py::test_t04a_cross_region_writes_are_refused`, `test_store_contract.py::test_t04a_cross_region_write_refused` (live IAM denial needs AWS) |
| T04B | Shuffled inserts query in the right order | local | `test_store.py::test_t04b_shuffled_insertion_matches_oracle`, `test_store_contract.py::test_t04b_replicated_row_applies_once` |
| T04C | Duplicates with other digests, tampering or storage failure fail closed | local | `test_store_contract.py::test_t04b_replicated_tamper_rejected`, `test_store_contract.py::test_unavailable_store_refuses_reads_and_writes`, `test_projection.py::test_conflicting_payloads_for_one_slot_fail_closed` |
| T05A | Delayed replication turns remote data UNKNOWN | local | `test_probe_and_replication.py::test_t05a_delayed_replication_turns_remote_streams_unknown` |
| T05B | Out-of-order delivery never regresses status | local | `test_probe_and_replication.py::test_t05b_out_of_order_delivery_never_regresses_status` |
| T05C | Missing heartbeat is reported without claiming loss | local | `test_probe_and_replication.py::test_t05c_missing_heartbeat_is_visible_without_claiming_loss` |
| T06A | Projection truth table | local | `test_projection.py::test_t06a_truth_table`, `test_projection.py::test_e02_exhaustive_four_states_per_producer` |
| T06B | Order and duplicates do not change the projection | local | `test_projection.py::test_t06b_order_and_duplicates_do_not_matter` |
| T06C | A resolved incident does not hide failing probes | local | By design: the projection takes no incident input. `test_projection.py::test_t06a_truth_table` |
| T07A | Store gone: `/ready` 503, `/live` 200 | local | `test_api.py::test_t07a_ready_fails_when_local_store_is_gone_but_live_stays_up` |
| T07B | Slow remote link keeps the region ready | local | `test_api.py::test_t07b_remote_delay_keeps_ready_and_shows_uncertainty` |
| T07C | A lab fault expires without the controller | local | `test_api.py::test_t07c_lab_fault_expires_without_any_controller` |
| T08A | Failover needs the threshold and respects the TTL | partial | `test_router.py::test_t08a_failover_needs_threshold_and_ttl` (real DNS needs AWS) |
| T08B | Impair one region and measure DNS and HTTP recovery | partial | `test_report_and_demo.py::test_single_api_recovers_on_shared_hostname_first`, `test_trials.py::test_every_trial_measures_shared_and_both_regions` (simulated; Route 53 needs AWS) |
| T08C | Both unhealthy, or a stale answer, shows outage or stale | local | `test_router.py::test_all_unhealthy_still_answers`, `test_router.py::test_cached_answer_to_dead_region_gives_typed_502` |
| T09A | Status contract and golden body | local | `test_api.py::test_t09a_status_contract`, `test_history_api.py::test_openapi_served_and_lists_routes` |
| T09B | Bad cursor and limit give typed errors | local | `test_api.py::test_t09b_bad_queries_are_typed_errors`, `test_history_api.py::test_history_rejects_bad_queries`, `test_history_api.py::test_cursor_codec_round_trip_and_tamper` |
| T09C | Private diagnostics and secrets never leak | local | `test_api.py::test_t09c_private_diagnostics_never_leave` |
| T10A | Static page survives origin failure | partial | `test_router.py::test_static_shell_survives_both_apis_down_and_has_csp` (CloudFront origin failover needs AWS) |
| T10B | Page shows age and stale status after losing the API | partial | `test_web_model.py::test_status_model_in_node`, `tests/web/status-model.test.js` (model tests; no automated browser test) |
| T10C | Both APIs down: unavailable, retry, no fake data | partial | `test_router.py::test_static_shell_survives_both_apis_down_and_has_csp`, `tests/web/history-model.test.js` |
| T11A | Incident chain and idempotent replay | local | `test_incidents.py::test_t11a_chain_and_idempotent_replay` |
| T11B | Unauthorized and cross-region edits denied | local | `test_incidents.py::test_collision_wrong_region_and_unauthorized`, `test_incidents.py::test_other_region_cannot_edit_a_replicated_incident` |
| T11C | Concurrent updates: only one accepted | local | `test_incidents.py::test_t11c_two_updates_on_same_previous_only_one_wins` |
| T12A | 5xx and throttles show in metrics and alarms | partial | `test_monitoring.py::test_t12a_immediate_rule_fires_and_resolves`, `test_report_and_demo.py::test_alert_history_shows_fire_and_resolve` (CloudWatch needs AWS) |
| T12B | Stopped writer raises missing-data, not outage | local | `test_monitoring.py::test_t12b_writer_missing_uses_two_periods_plus_slack`, `test_monitoring.py::test_writer_never_seen_is_no_data` |
| T12C | Logs redacted, label cardinality bounded | local | `test_monitoring.py::test_t12c_value_redaction`, `test_monitoring.py::test_t12c_unknown_label_values_collapse_to_other`, `test_monitoring.py::test_series_cap_drops_new_series` |
| T13A | Known sequence maps to S/F counts | local | `test_observer_and_evidence.py::test_t13a_observer_writes_scheduled_before_result` |
| T13B | Observer killed midway: gaps, not invented outcomes | local | `test_observer_and_evidence.py::test_t13b_torn_final_line_and_unfinished_sample` |
| T13C | Direct region vs shared hostname during impairment | local | `test_report_and_demo.py::test_single_api_recovers_on_shared_hostname_first` |
| T14A | Golden recovery interval | local | `test_metrics.py::test_t14a_golden_recovery_interval` |
| T14B | No outage or no sustained success is not zero | local | `test_metrics.py::test_t14b_flapping_needs_sustained_successes` |
| T14C | Missing marker stays a gap | local | `test_metrics.py::test_t14c_absence_is_not_zero` |
| T15A | Wrong scope, expired approval or second run refused | local | `test_experiment.py::test_t15a_refusals`, `test_experiment.py::test_one_experiment_at_a_time` |
| T15B | Controller killed: expiry and manual stop recover | local | `test_experiment.py::test_t15b_fault_expires_by_itself_and_run_completes`, `test_experiment.py::test_manual_stop` |
| T15C | Live single-region impairment on AWS | needs AWS | Simulated in `regionpulse demo`; not run against AWS |
| T16A | Restore matches every expected row, original untouched | local | `test_backup.py::test_t16a_rehearsal_passes_and_leaves_original_alone`, `test_store.py::test_t16a_restore_into_new_file_and_compare` |
| T16B | Missing row blocks qualification | local | `test_backup.py::test_t16b_missing_row_detected` |
| T16C | Real AWS restore into a new table | needs AWS | `test_store_contract.py::test_dynamo_backup_points_to_pitr` only checks the adapter refuses and points to PITR |
| T17A | Policy rejects wildcard writes, public S3, unapproved regions | local | `test_iac.py::test_t17a_repository_infra_passes` and the `test_p0*` rule tests |
| T17B | Interrupted apply reconciles state | needs AWS | Not run: nothing is applied |
| T17C | Two applies show no drift; destroy leaves nothing | needs AWS | Not run: nothing is applied |
| T18A | Golden report recomputes offline | local | `test_evidence_v2.py::test_t18a_signed_demo_bundle_verifies`, `test_observer_and_evidence.py::test_t18a_metrics_recompute_from_bundle_alone` |
| T18B | Corrupt file or path traversal rejected before extraction | local | `test_evidence_v2.py::test_t18b_import_rejects_unsafe_members`, `test_observer_and_evidence.py::test_t18b_tampered_bundle_is_rejected` |
| T18C | Incomplete run shows gaps and failed gates | local | `test_report_and_demo.py::test_report_gates_are_honest`, `test_report_and_demo.py::test_gate_status_fails_on_bad_integrity` |

Totals: 42 local, 8 partial, 4 need AWS.

`tests/test_traceability.py` checks that every test named here exists, so this table cannot drift silently.
