-- sample.sql: exercises every state of the SQL definition
/* block comment
   /* nested comment */
   still inside */
CREATE TABLE IF NOT EXISTS users (
    id          BIGSERIAL PRIMARY KEY,
    "Full Name" VARCHAR(100) NOT NULL DEFAULT 'it''s a "name"',
    `email`     text UNIQUE,
    balance     NUMERIC(10, 2) DEFAULT 0.00,
    flags       INT DEFAULT 0xFF,
    created_at  timestamp DEFAULT CURRENT_TIMESTAMP
);

select u.id, upper(u.name) as name, count(*) over (partition by u.dept) as n,
       coalesce(sum(o.total), 0) + 1.5e3 * .25 as revenue
  from users u
  left join orders o on o.user_id = u.id and o.status <> 'paid'
 where u.created_at >= '2024-01-01' and u.name like 'A%\_x'
   and u.id in (1, 2, 3) or u.email is not null
   and u.balance between -10 and 100
 group by u.id, u.name
having count(*) > 1
 order by revenue desc, name asc
 limit 10 offset 20;

INSERT INTO users (name, email) VALUES ('multi
line string', :email), (@name, $1), (?, 'x') RETURNING id;
UPDATE users SET balance = balance - @@amount WHERE id = :id;
DELETE FROM users WHERE id = 7; -- trailing comment
SELECT CAST(x AS int), y::text, now() FROM t WHERE flag = TRUE AND val IS NULL;

CREATE FUNCTION add(a int, b int) RETURNS int AS $$
BEGIN
  -- body is a dollar-quoted string
  RETURN a + b;
END;
$$ LANGUAGE plpgsql;
CREATE FUNCTION tagged() RETURNS text AS $body$ select 'x'; $$ not the end $body$ LANGUAGE sql;

CASE WHEN a THEN 1 ELSE 2 END;
