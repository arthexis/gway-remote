# Independent SQLite review for #1360

Compared base 1fcf63001d9e90bec66972c1f8acbddd9c05d0cd with test commit
87800c451ee5a62813cf3ae045e7543277c28d5a on dacf46d29195dbcd45a1eb02a3e0750c0ad35813.
Both runs used fresh worktrees, the same Python 3.11.18 environment and pytest
9.2.0 with python -m pytest tests -vv --tb=short --disable-warnings --junitxml.
The separate current-schema diagnostic on 0b864be is outside these two runs.

| Revision | Unique IDs | Passed | Failed | Skipped | Seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
| Base | 4150 | 4112 | 19 | 19 | 386.22 |
| Reviewed tree | 4169 | 4131 | 19 | 19 | 383.74 |

All original IDs have identical outcomes. All additional IDs passed.
No node, production ledger, deployment or change to access controls was used.

SHA-256 of sorted JUnit classname::name, tab, status, LF in UTF-8.
Statuses are passed, skipped and failure.

- base 80e05f610777f235d6fa2b3f6c9c6cdfefb8551ab3f56f2db7ad53a06e8bf166
- pr 73e388912e077872ffa6385fc40244179179ebbb96708466143e4827bff614fc

## Additional passing tests

- `tests.core.test_enrollment_migration_1359.MigrationTests::test_changed_inline_constraints_preserve_source`
- `tests.core.test_enrollment_migration_1359.MigrationTests::test_inline_unique_constraint_is_not_silently_lost`
- `tests.core.test_enrollment_migration_1359.MigrationTests::test_interrupted_rebuild_rolls_back`
- `tests.core.test_enrollment_migration_1359.MigrationTests::test_migrate_restore_and_retry`
- `tests.core.test_enrollment_migration_1359.MigrationTests::test_pending_work_defers_maintenance`
- `tests.core.test_enrollment_migration_1359.MigrationTests::test_read_only_preflight_and_stable_retry`
- `tests.core.test_enrollment_migration_1359.MigrationTests::test_unexpected_source_schema_is_preserved`
- `tests.core.test_enrollment_migration_1359.MigrationTests::test_unreviewed_local_ddl_is_preserved`
- `tests.core.test_enrollment_migration_1359.PreflightOrder::test_read_only_check_before_mcp_and_refresh_after_activation`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_advance_only_changes_pending_operation`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_bindings`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_inventory`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_optional_foreign_keys`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_optional_policy`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_reachability`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_reopen_backup_and_history`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_reset_journal_and_scoped_cleanup`
- `tests.core.test_ledger_compat_1359.LedgerCompatibility::test_transport_lookup`
- `tests.core.test_ledger_compat_1359.LegacyFixture::test_frozen_source_with_and_without_policy`

## Shared failures

- `tests.core.test_box_capture_scope.CaptureTests::test_native_publisher_cannot_substitute_unrelated_lock`
- `tests.core.test_browser_provider.BrowserContractTests::test_native_stdio_roundtrip_and_cleanup`
- `tests.core.test_node_exec_negotiation_981.NegotiatedProfiles981::test_verified_https_with_real_signed_bridge_and_durable_recovery`
- `tests.infrastructure.test_mcp_health_probe_contract.ProbeFullChainCanary::test_authenticated_http_signed_bridge_and_real_worker`
- `tests.mobile.test_mcp_authenticated_receipt_boundary.AuthenticatedReceiptBoundaryTests::test_wrong_principal_session_node_never_poison_receipt_or_dispatch`
- `tests.test_mcp_bridge_multinode_p2.ManagedBridgeHTTPTests::test_002_and_004_work_without_001_or_the_private_backend`
- `tests.test_mcp_bridge_multinode_p2.ManagedBridgeHTTPTests::test_cross_node_spoofing_denial_and_scope`
- `tests.test_mcp_bridge_multinode_p2.ManagedBridgeHTTPTests::test_revocation_drops_subsequent_result_without_redispatch`
- `tests.test_mcp_bridge_multinode_p2.ManagedBridgeHTTPTests::test_signed_envelope_cannot_reuse_one_session_for_another_node`
- `tests.test_mcp_bridge_multinode_p2.ManagedBridgeHTTPTests::test_slow_signed_execution_round_trip_in_isolated_gateway`
- `tests.test_mcp_bridge_multinode_p2.ManagedBridgeHTTPTests::test_upload_signed_large_chunk_and_read_denial`
- `tests.test_mcp_bridge_server.GatewayBridgeIntegrationTests::test_socket_dispatch_session_replay_revocation_and_execute`
- `tests.test_mcp_bridge_sessions.SessionManagerTests::test_signed_session_socket_and_revocation`
- `tests.test_mcp_bridge_transport.BridgeTransportTests::test_active_socket_is_never_replaced`
- `tests.test_mcp_bridge_transport.BridgeTransportTests::test_recovery_rejects_changed_socket_identity`
- `tests.test_mcp_bridge_transport.BridgeTransportTests::test_server_close_does_not_unlink_replacement`
- `tests.test_mcp_bridge_transport.BridgeTransportTests::test_signed_reply_round_trip_and_replay_rejection`
- `tests.test_mcp_bridge_transport.BridgeTransportTests::test_socket_round_trip`
- `tests.test_mcp_bridge_transport.BridgeTransportTests::test_stale_socket_recovers_after_abrupt_process_exit`
