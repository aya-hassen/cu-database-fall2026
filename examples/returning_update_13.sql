-- UPDATE ... RETURNING and OLD_VALUE(): the old and the new value in one statement.
-- Run in any database:   mariadb -u root -p your_database < examples/returning_update_13.sql
-- NEEDS MariaDB 13.0 OR NEWER. On older servers the UPDATE below is a syntax error.
-- Creates (or replaces) a table named ex_accounts.

CREATE OR REPLACE TABLE ex_accounts (
    id    INT AUTO_INCREMENT PRIMARY KEY,
    email VARCHAR(60) NOT NULL
);
INSERT INTO ex_accounts (email) VALUES ('old@example.com');

-- Without this you SELECT ... FOR UPDATE, then UPDATE: two statements to learn the old value safely.
UPDATE ex_accounts SET email = 'new@example.com' WHERE id = 1
RETURNING OLD_VALUE(email) AS old_email, email AS new_email;
-- expected: old@example.com | new@example.com

DROP TABLE ex_accounts;