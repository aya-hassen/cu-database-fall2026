-- INET4: IPv4 addresses that sort and compare as numbers.
-- Run in any database:   mariadb -u root -p your_database < examples/inet4.sql
-- Needs MariaDB 10.10 or newer. Creates (or replaces) tables ex_ip_native and ex_ip_text.

CREATE OR REPLACE TABLE ex_ip_native (ip INET4        NOT NULL);
CREATE OR REPLACE TABLE ex_ip_text   (ip VARCHAR(15)  NOT NULL);

INSERT INTO ex_ip_native VALUES ('10.0.0.2'), ('192.168.1.9'), ('192.168.1.10'), ('9.255.255.255');
INSERT INTO ex_ip_text   VALUES ('10.0.0.2'), ('192.168.1.9'), ('192.168.1.10'), ('9.255.255.255');

-- Sorting. INET4: 9.255.255.255, 10.0.0.2, 192.168.1.9, 192.168.1.10 (numeric order).
--          text:  10.0.0.2, 192.168.1.10, 192.168.1.9, 9.255.255.255 (alphabetical order).
SELECT ip FROM ex_ip_native ORDER BY ip;
SELECT ip FROM ex_ip_text   ORDER BY ip;

-- A range. INET4 returns the two addresses inside it (192.168.1.9 and 192.168.1.10).
--          The text column returns no rows at all, and raises no error.
SELECT ip FROM ex_ip_native WHERE ip BETWEEN '192.168.1.2' AND '192.168.1.20' ORDER BY ip;
SELECT ip FROM ex_ip_text   WHERE ip BETWEEN '192.168.1.2' AND '192.168.1.20' ORDER BY ip;

-- Bad input: INET4 rejects it under strict sql_mode (the text column keeps it).
-- Uncomment to see the error:
-- INSERT INTO ex_ip_native VALUES ('256.1.1.1');

DROP TABLE ex_ip_native, ex_ip_text;
