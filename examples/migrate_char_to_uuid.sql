-- Converting existing CHAR(36) ids and VARCHAR(15) addresses to UUID and INET4.
-- Run in any database:   mariadb -u root -p your_database < examples/migrate_char_to_uuid.sql
-- Needs MariaDB 10.10 or newer. Creates (or replaces) tables ex_old_users and ex_old_logins.

CREATE OR REPLACE TABLE ex_old_users (
    id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
    email VARCHAR(60) NOT NULL
);
CREATE OR REPLACE TABLE ex_old_logins (
    id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
    user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    ip VARCHAR(15) CHARACTER SET ascii NOT NULL,
    KEY (user_id),
    CONSTRAINT fk_ex_old_user FOREIGN KEY (user_id) REFERENCES ex_old_users (id)
);
INSERT INTO ex_old_users VALUES ('5f4d2a10-3b7c-4e0a-9d51-0a1b2c3d4e5f', 'a@example.com');
INSERT INTO ex_old_logins VALUES ('11111111-2222-4333-8444-555555555555',
                                  '5f4d2a10-3b7c-4e0a-9d51-0a1b2c3d4e5f', '192.168.1.10');

-- Check first: list the rows the new types would refuse. Run this on your real columns
-- before converting; it should return no rows. (Under strict sql_mode one bad value makes
-- the ALTER fail; with an empty sql_mode it can be turned into zeros with only a warning.)
SELECT id, user_id, ip FROM ex_old_logins
WHERE (id      IS NOT NULL AND CAST(id      AS UUID)  IS NULL)
   OR (user_id IS NOT NULL AND CAST(user_id AS UUID)  IS NULL)
   OR (ip      IS NOT NULL AND CAST(ip      AS INET4) IS NULL);
-- expected: empty result

-- A foreign key between two columns of the same type has to be dropped before one side
-- changes type, and added again after both sides have.
ALTER TABLE ex_old_logins DROP FOREIGN KEY fk_ex_old_user;
ALTER TABLE ex_old_users  MODIFY id UUID NOT NULL;
ALTER TABLE ex_old_logins MODIFY id UUID NOT NULL, MODIFY user_id UUID NOT NULL,
                          MODIFY ip INET4 NOT NULL;
ALTER TABLE ex_old_logins ADD CONSTRAINT fk_ex_old_user FOREIGN KEY (user_id) REFERENCES ex_old_users (id);

-- Whether these ALTERs block writes depends on the server version. On 13.0.2 the type change
-- let writes continue (results/concurrent_alter_mariadb-13.0.2.txt). Other versions may
-- behave differently, so test on your own version before converting a busy table.
-- expected: one row, same values as inserted: 11111111-..., 5f4d2a10-..., 192.168.1.10, a@example.com
SELECT l.id, l.user_id, l.ip, u.email FROM ex_old_logins l JOIN ex_old_users u ON u.id = l.user_id;

DROP TABLE ex_old_logins, ex_old_users;