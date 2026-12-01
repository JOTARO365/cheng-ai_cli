-- 202612010003_google_login.sql
-- Sign in with Google beside the password: the invited e-mail address and the
-- Google account id bound at the first sign-in.  Idempotent; adds columns only.

ALTER TABLE fm_user ADD COLUMN IF NOT EXISTS email text
    CHECK (email IS NULL OR email = lower(email));
ALTER TABLE fm_user ADD COLUMN IF NOT EXISTS google_sub text;

CREATE UNIQUE INDEX IF NOT EXISTS ux_fm_user_email
    ON fm_user (email) WHERE email IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_fm_user_google_sub
    ON fm_user (google_sub) WHERE google_sub IS NOT NULL;

-- Table grants of 202612010002 already cover the new columns.
