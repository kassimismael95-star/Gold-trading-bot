
# PostgreSQL migration order

Back up the database and verify the target schema before applying migrations.

## Fresh database

Apply the numbered SQL files in order, from `0001` through `0023`:

1. `0001_initial_schema.sql` — core database schema.
2. `0002_command_ack_and_account_heartbeat.sql` — command results and account heartbeat.
3. `0003_wallet_ledger.sql` — wallet ledger, balance snapshots, reconciliation, webhooks, refunds and disputes.
4. `0004_account_credential_vault.sql` — encrypted broker credentials and EA-token ciphertext.
5. `0005_email_verification_challenges.sql` — email verification and OTP challenges.
6. `0006_audit_and_rate_limit.sql` — audit trail and persistent rate limiting.
7. `0007_subscription_lifecycle.sql` — payment-linked subscriptions.
8. `0008_session_revocation.sql` — JWT revocation blocklist.
9. `0009_agent_identity_secrets.sql` — per-agent credential hashes.
10. `0010_account_risk_settings.sql` — account-level risk settings.
11. `0011_account_telemetry.sql` — account telemetry.
12. `0012_account_token_version.sql` — EA token rotation version.
13. `0013_account_event_idempotency.sql` — deduplicated trade-deal history.
14. `0014_payment_provider_id_unique.sql` — unique provider transaction IDs.
15. `0015_merchant_wallet_currency_unique.sql` — unique merchant wallet per currency.
16. `0016_user_session_version.sql` — session invalidation after password reset.
17. `0017_agent_capacity.sql` — per-agent account capacity.
18. `0018_agent_resource_metrics.sql` — resource-based capacity telemetry.
19. `0019_account_telemetry_connection.sql` — broker connection state.
20. `0020_wallet_reconciliation_snapshot_link.sql` — links reconciliation records to snapshots.
21. `0021_account_soft_delete.sql` — safe account removal after the EA reports connected and flat.
22. `0022_wallet_snapshot_wallet_id.sql` — associates provider balance snapshots with merchant wallets.
23. `0023_account_platform_and_credential_type.sql` — adds account platform and credential type fields and allows API-based accounts without terminal login/server values.

Use PostgreSQL-compatible migration tooling such as `psql` or the project's migration runner.

## Existing database

Do not replay migration `0001` or blindly run every migration again.

1. Back up the database.
2. Inspect the live schema and migration history.
3. Identify which changes are already present.
4. Apply only missing, reviewed migrations in order.
5. Verify indexes, foreign keys, constraints and column types after applying.

## Production safety

Production API startup does not call `create_all()` unless `AUTO_CREATE_DB=true` is explicitly enabled.

Keep `AUTO_CREATE_DB` disabled in production. Use reviewed migrations instead.
