-- RETURNING: INSERT and DELETE hand back the rows they touched.
-- Run in any database:   mariadb -u root -p your_database < examples/returning.sql
-- Needs MariaDB 10.5 or newer. Creates (or replaces) a table named ex_orders.
-- UPDATE ... RETURNING needs MariaDB 13.0: see examples/returning_update_13.sql.

CREATE OR REPLACE TABLE ex_orders (
    id         INT AUTO_INCREMENT PRIMARY KEY,
    customer   VARCHAR(30) NOT NULL,
    created_at TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Without RETURNING you insert, then SELECT to learn the id and the timestamp the server made.
-- With it, one statement:
INSERT INTO ex_orders (customer) VALUES ('Ada'), ('Grace') RETURNING id, created_at;
-- expected: two rows, id 1 and 2, each with the time of the insert

-- It can return expressions, not only columns:
INSERT INTO ex_orders (customer) VALUES ('Edsger') RETURNING id, UPPER(customer) AS shouting;
-- expected: 3 | EDSGER

-- DELETE tells you what it removed, so you do not SELECT ... FOR UPDATE first:
DELETE FROM ex_orders WHERE customer = 'Grace' RETURNING id, customer;
-- expected: 2 | Grace

-- It also works with ON DUPLICATE KEY UPDATE and REPLACE (see results/edge_cases_*.txt).

DROP TABLE ex_orders;