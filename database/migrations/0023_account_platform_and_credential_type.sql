
-- 0023_account_platform_and_credential_type.sql
-- Align account and credential columns with the current ORM models.
-- Apply after migrations 0001 through 0022.
-- Back up the database before applying.

ALTER TABLE trading_account
    ADD COLUMN IF NOT EXISTS platform VARCHAR(20)
    NOT NULL DEFAULT 'MT5';

CREATE INDEX IF NOT EXISTS ix_trading_account_platform
    ON trading_account(platform);

ALTER TABLE account_credential
    ADD COLUMN IF NOT EXISTS credential_type VARCHAR(24)
    NOT NULL DEFAULT 'PASSWORD';

-- API-based connections may not use terminal login/server credentials.
ALTER TABLE trading_account
    ALTER COLUMN login DROP NOT NULL;

ALTER TABLE trading_account
    ALTER COLUMN server DROP NOT NULL;
