CREATE TABLE invoices (id int PRIMARY KEY, order_id int REFERENCES orders, created_at timestamptz NOT NULL);
