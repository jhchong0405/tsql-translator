# The schema (catalogue document)

`translate(..., schema=document)` and `tsql-translate --schema FILE` take one catalogue document of the
target database: a plain dict (or a JSON file) with its tables, columns, types and keys. The translator reads it,
never the database. The same document gives the same result; the built form is kept for the next call (up to 32
documents). Each call still writes the document as JSON text to find its built form, so a program that translates many
statements with a large document builds it one time ([embedding.md](embedding.md#the-schema-cache)).

With a schema the rules know the type of each column, so implicit conversions, the type of an expression, the text
comparison rules, NULL rules and the rows that a write changes are exact. Without a schema:

- the type rules are off for every table. Many conversions are refused (R25), for example `CAST(order_date AS date)`,
  but not every form that needs a type is: `order_id / 2` of an int column is 1.5 on Oracle and 1 on SQL Server for 3.
  [Without a schema](known-differences.md#without-a-schema) lists these forms, and the warning W19 names those that the
  statement has;
- every write is refused (R19), because the rows to change cannot be matched as SQL Server matches them. CREATE TABLE
  and DROP TABLE of a table need no schema: no row decides their result;
- a table that is not in the schema works the same way (W19 names it in Read, R19 in Write).

[Make the document from your database](#make-the-document-from-your-database) has one query for each target.

## PostgreSQL

```json
{
  "kind": "postgres",
  "database": "shop",
  "tables": [
    {
      "name": "customers",
      "kind": "table",
      "keys": [{"type": "P", "columns": ["customer_id"]}],
      "columns": [
        {"name": "customer_id", "type": "integer", "not_null": true, "default": null},
        {"name": "code", "type": "varchar(20)", "not_null": true},
        {"name": "name", "type": "varchar(100)", "not_null": false},
        {"name": "created_at", "type": "timestamp without time zone"}
      ]
    }
  ]
}
```

- `database`: the current database (default `postgres`). A T-SQL name `shop.dbo.customers` reads it; another
  database name is refused (R12). The schema `dbo` stands for `public`. A document describes the tables of `public`
  only: a table with a `schema` other than `public` or `dbo` raises `ValueError`.
- `type`: the PostgreSQL type as `format_type()` gives it. `not_null`, `identity` (true or false), `default` (a
  `nextval(..)` default is an identity) and `keys` (`P` primary, `U` unique; another type is not read) are optional.
- `tsql_type` (optional): the SQL Server type of the column when you know it (for example a table that was copied
  from SQL Server). It wins over the mapping of `type` ([types](#types)).
- `field` (a column) and `model` (a table): the flags of the optional Odoo profile ([odoo.md](odoo.md)). Without
  `profile="odoo"` they are ignored.

## Oracle

```json
{
  "kind": "oracle",
  "home": "ORCL",
  "account": "APP",
  "links": {"REMOTE": "REMOTE"},
  "objects": [
    {
      "db": "ORCL", "owner": "SALES", "name": "ORDERS", "type": "TABLE",
      "keys": [{"type": "P", "columns": ["ORDER_ID"]}],
      "columns": [
        {"name": "ORDER_ID", "data_type": "NUMBER", "precision": 10, "scale": 0, "nullable": false},
        {"name": "NOTE", "data_type": "VARCHAR2", "length": 200, "nullable": true},
        {"name": "ORDER_DATE", "data_type": "DATE"}
      ]
    }
  ],
  "synonyms": [{"db": "ORCL", "owner": "APP", "name": "ORDERS", "target": "ORCL:SALES.ORDERS"}]
}
```

- `home`: the database of the session; `account`: the session user. Its own objects, its private synonyms and the
  PUBLIC synonyms resolve a bare name and a `dbo.` name in that order, as Oracle resolves them.
- `links`: a database name of the T-SQL text and the database link that reaches it. `objects[].db` names the home
  database or a linked one.
- `data_type`, `precision`, `scale`, `length`, `nullable`, `identity` and `virtual` come from `ALL_TAB_COLS` (the view
  `ALL_TAB_COLUMNS` does not have `VIRTUAL_COLUMN`): `data_type` is the bare type name (`VARCHAR2`, `NUMBER`,
  `TIMESTAMP(6)`), and the size of a text column is `length` in characters (`CHAR_LENGTH`). The last three are `true` or
  `false`, not `YES` or `NO`. A size in `data_type` (`NUMBER(10,2)`, `VARCHAR2(20 CHAR)`) wins over the three numbers.
  `tsql_type` (optional) wins over the mapping, as on PostgreSQL ([types](#types)).
- `identity` tells whether the column is an identity column. TRUNCATE TABLE needs `"identity": false` on every column
  of the table (R47 otherwise), because SQL Server starts the identity values again and Oracle does not.
- `synonyms`: `db` is optional (the home database), and `target` is `DB:OWNER.TABLE` or `OWNER.TABLE` of the home
  database. A synonym of a table that the document does not hold is not used.
- A table that exists under several owners without a synonym is refused (R13): write `OWNER.TABLE`.

## Make the document from your database

Each query gives the document as one JSON value for the tables and views that the account can see. **No engine ran these
two queries yet.** Run them on a test database, and compare some tables with the result, before you use the document.

The query cannot know the SQL Server type of a column. Where the mapping of the [types](#types) is not the type that the
SQL Server table has (a `NUMBER(1)` that was a `bit`, a `DATE` that was a `date`, a `varchar` that was no `nvarchar`),
add `tsql_type` to the column.

### PostgreSQL query

It reads the schema `public`. A column of a domain has the type under the domain. `psql -XAt -f catalogue.sql shop >
schema.json` writes the file.

```sql
WITH RECURSIVE column_type AS (
  SELECT a.attrelid, a.attnum, a.atttypid AS type_id, a.atttypmod AS type_mod, a.attnotnull AS not_null
  FROM pg_attribute a
  JOIN pg_class c ON c.oid = a.attrelid
  WHERE c.relnamespace = 'public'::regnamespace
    AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
    AND a.attnum > 0
    AND NOT a.attisdropped
  UNION ALL
  SELECT s.attrelid, s.attnum, t.typbasetype, t.typtypmod, s.not_null OR t.typnotnull
  FROM column_type s
  JOIN pg_type t ON t.oid = s.type_id AND t.typtype = 'd'
),
table_columns AS (
  SELECT a.attrelid,
         json_agg(json_build_object(
           'name', a.attname,
           'type', format_type(s.type_id, s.type_mod),
           'not_null', s.not_null,
           'identity', a.attidentity <> '',
           'default', CASE WHEN a.attgenerated = '' THEN pg_get_expr(d.adbin, d.adrelid) END
         ) ORDER BY a.attnum) AS items
  FROM column_type s
  JOIN pg_type t ON t.oid = s.type_id AND t.typtype <> 'd'
  JOIN pg_attribute a ON a.attrelid = s.attrelid AND a.attnum = s.attnum
  LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
  GROUP BY a.attrelid
),
table_keys AS (
  SELECT k.conrelid,
         json_agg(json_build_object(
           'type', CASE k.contype WHEN 'p' THEN 'P' ELSE 'U' END,
           'columns', (SELECT json_agg(a.attname ORDER BY p.place)
                       FROM unnest(k.conkey) WITH ORDINALITY AS p (attnum, place)
                       JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = p.attnum)
         ) ORDER BY k.conname) AS items
  FROM pg_constraint k
  WHERE k.contype IN ('p', 'u')
  GROUP BY k.conrelid
)
SELECT json_build_object(
         'kind', 'postgres',
         'database', current_database(),
         'tables', json_agg(json_build_object(
           'name', c.relname,
           'kind', CASE WHEN c.relkind IN ('v', 'm') THEN 'view' ELSE 'table' END,
           'keys', COALESCE(k.items, '[]'::json),
           'columns', t.items
         ) ORDER BY c.relname)) AS document
FROM pg_class c
JOIN table_columns t ON t.attrelid = c.oid
LEFT JOIN table_keys k ON k.conrelid = c.oid
```

### Oracle query

It reads each schema that Oracle does not maintain. The result is a CLOB: save it with a driver or with SQLcl, because
SQL*Plus breaks a long line. `home` is the name of the database in the T-SQL text (`shop.dbo.orders`): change
`SYS_CONTEXT('USERENV', 'DB_NAME')` to that name when they differ. Add the `links`, and the objects of a linked
database, by hand.

```sql
WITH home AS (
  SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS name FROM dual
),
owners AS (
  SELECT username FROM all_users WHERE oracle_maintained = 'N'
),
table_columns AS (
  SELECT c.owner, c.table_name,
         JSON_ARRAYAGG(JSON_OBJECT(
           'name' VALUE c.column_name,
           'data_type' VALUE c.data_type,
           'precision' VALUE c.data_precision,
           'scale' VALUE c.data_scale,
           'length' VALUE CASE WHEN c.char_length > 0 THEN c.char_length
                               WHEN c.data_type = 'RAW' THEN c.data_length END,
           'nullable' VALUE CASE c.nullable WHEN 'Y' THEN 'true' ELSE 'false' END FORMAT JSON,
           'identity' VALUE CASE c.identity_column WHEN 'YES' THEN 'true' ELSE 'false' END FORMAT JSON,
           'virtual' VALUE CASE c.virtual_column WHEN 'YES' THEN 'true' ELSE 'false' END FORMAT JSON
           ABSENT ON NULL RETURNING CLOB
         ) ORDER BY c.column_id RETURNING CLOB) AS items
  FROM all_tab_cols c
  WHERE c.owner IN (SELECT username FROM owners)
    AND c.hidden_column = 'NO'
    AND c.table_name NOT LIKE 'BIN$%'
  GROUP BY c.owner, c.table_name
),
key_columns AS (
  SELECT k.owner, k.table_name, k.constraint_type,
         JSON_ARRAYAGG(p.column_name ORDER BY p.position RETURNING CLOB) AS items
  FROM all_constraints k
  JOIN all_cons_columns p ON p.owner = k.owner AND p.constraint_name = k.constraint_name
  WHERE k.constraint_type IN ('P', 'U')
    AND k.status = 'ENABLED'
    AND k.validated = 'VALIDATED'
  GROUP BY k.owner, k.table_name, k.constraint_name, k.constraint_type
),
table_keys AS (
  SELECT owner, table_name,
         JSON_ARRAYAGG(JSON_OBJECT(
           'type' VALUE constraint_type,
           'columns' VALUE items FORMAT JSON
           RETURNING CLOB
         ) RETURNING CLOB) AS items
  FROM key_columns
  GROUP BY owner, table_name
)
SELECT JSON_OBJECT(
         'kind' VALUE 'oracle',
         'home' VALUE h.name,
         'account' VALUE SYS_CONTEXT('USERENV', 'SESSION_USER'),
         'links' VALUE '{}' FORMAT JSON,
         'objects' VALUE (
           SELECT JSON_ARRAYAGG(JSON_OBJECT(
                    'db' VALUE h.name,
                    'owner' VALUE t.owner,
                    'name' VALUE t.table_name,
                    'type' VALUE CASE WHEN v.view_name IS NULL THEN 'TABLE' ELSE 'VIEW' END,
                    'keys' VALUE COALESCE(k.items, TO_CLOB('[]')) FORMAT JSON,
                    'columns' VALUE t.items FORMAT JSON
                    RETURNING CLOB
                  ) RETURNING CLOB)
           FROM table_columns t
           LEFT JOIN table_keys k ON k.owner = t.owner AND k.table_name = t.table_name
           LEFT JOIN all_views v ON v.owner = t.owner AND v.view_name = t.table_name
         ) FORMAT JSON,
         'synonyms' VALUE (
           SELECT COALESCE(JSON_ARRAYAGG(JSON_OBJECT(
                    'owner' VALUE s.owner,
                    'name' VALUE s.synonym_name,
                    'target' VALUE s.table_owner || '.' || s.table_name
                    RETURNING CLOB
                  ) RETURNING CLOB), TO_CLOB('[]'))
           FROM all_synonyms s
           WHERE s.db_link IS NULL
             AND s.table_owner IN (SELECT username FROM owners)
         ) FORMAT JSON
         RETURNING CLOB) AS document
FROM home h
```

## Types

The rules work with SQL Server types. A type of the document maps to one of them, within the limits of SQL Server:

| Type in the document | SQL Server type |
|---|---|
| Oracle `NUMBER(p,s)` | `int` (scale 0, p up to 9), `bigint` (scale 0, p up to 18), else `decimal(p,s)` |
| Oracle `INTEGER`, `INT`, `SMALLINT`, `DECIMAL`, `NUMERIC` without a size | `decimal(38,0)` |
| PostgreSQL `smallint`, `integer`, `bigint` | `smallint`, `int`, `bigint` |
| PostgreSQL `oid` | `bigint` |
| PostgreSQL `boolean` | `bit` |
| PostgreSQL `numeric(p,s)`, `decimal(p,s)`, `dec(p,s)` | `decimal(p,s)` |
| a number without a precision, with more than 38 digits, or with a scale below 0 or above the precision | `float` |
| PostgreSQL `double precision`; Oracle `FLOAT`, `REAL`, `DOUBLE PRECISION`, `BINARY_DOUBLE` | `float` |
| PostgreSQL `real`; Oracle `BINARY_FLOAT` | `real` |
| PostgreSQL `money` | `money`; an expression reads the column as `CAST(m AS DECIMAL)`, and a write of a value that can have more than two decimals is R25 (also a `real` value with decimals from 1,000 on, and a `float` value from 1E11 on), because PostgreSQL keeps two and SQL Server four |
| Oracle `VARCHAR2(n)`, `CHAR(n)`, `NVARCHAR2(n)`, `NCHAR(n)` | `varchar(n)`, `char(n)`, `nvarchar(n)`, `nchar(n)` |
| PostgreSQL `varchar(n)`, `char(n)` | `nvarchar(n)`, `nchar(n)` |
| PostgreSQL `varchar` without a length | `nvarchar(4000)` |
| a text longer than 8000 (`varchar`) or 4000 (`nvarchar`) characters, a binary longer than 8000 bytes | the `max` type |
| Oracle `CLOB`, `LONG` | `varchar(max)` |
| PostgreSQL `text`, `citext`, `name`, `jsonb`; Oracle `NCLOB` | `nvarchar(max)` |
| Oracle `ROWID`, `UROWID` | `varchar(18)` |
| PostgreSQL `uuid` | `uniqueidentifier` |
| Oracle `RAW(n)` | `varbinary(n)` |
| PostgreSQL `bytea`; Oracle `BLOB`, `LONG RAW` | `varbinary(max)` |
| PostgreSQL `date` | `date` |
| PostgreSQL `time` | `time` |
| PostgreSQL `timestamp`; Oracle `DATE` | `datetime` |
| Oracle `TIMESTAMP(n)` | `datetime2(n)`, at most 7 digits |
| PostgreSQL `timestamp with time zone`; Oracle `TIMESTAMP(n) WITH TIME ZONE`, `TIMESTAMP(n) WITH LOCAL TIME ZONE` | `datetimeoffset` |

A synonym (`int4`, `serial`, `bool`, `float8`, `timestamptz`, `character varying(n)`, `DEC`) has the type of the name
that it stands for.

`tsql_type` takes each system type of SQL Server and its synonyms (`dec`, `character varying(n)`, `national character
varying(n)`, `double precision`), with the same limits. `sysname` is `nvarchar(128)`, `rowversion` and `timestamp` are
`binary(8)`.

Every other type is not known: a missing type, a spelling error, an alias type (`dbo.PhoneNumber`), `xml`,
`sql_variant`, `hierarchyid`, a PostgreSQL enum, domain, array, `json`, `inet`, `interval`, `time with time zone`,
`bit(n)` or `bit varying(n)`, an Oracle `XMLTYPE` or `INTERVAL`. The translator takes no type for it, because each guess
can change a result:

- the output of the column, IS NULL, IS NOT NULL and COUNT work, because they do not read the type;
- in Read every other use is without type rules (W19 names the column and its type; `schema_state` "partial"), and a
  conversion of the column is refused (R25);
- in Write every other use is refused (R19), also a value that is written into the column.

Give such a column a `tsql_type` when a SQL Server type describes its values. In a query an Oracle `SDO_GEOMETRY` column
can stand in the output only (R45).

## Names that differ in case only

SQL Server compares names without case; Oracle and PostgreSQL can hold two tables `Orders` and `orders`. The exact
spelling of the statement then selects one of them. A statement with another spelling, or with both tables, is refused
(R13). A statement that uses a table with two such columns is always refused (R13). CREATE TABLE, SELECT INTO and ALTER
TABLE ADD of a name that is there in another case are refused (R25), because SQL Server raises (Msg 2714, Msg 2705).

## Structure

The document holds JSON values only (dict, list, text, number, true, false, null) with text keys. A document with a
wrong structure raises `ValueError` (the command line prints it and exits with 1), and the message
names the bad part, for example `schema: tables[0].columns[0].field.ttype must be a string`. Every table lists at
least one column; names, types and `default` are strings; `precision`, `scale` and `length` are integers;
`not_null`, `nullable`, `identity` and `virtual` are `true` or `false`; `field` is an object with a string `ttype`.
Optional keys may be missing.

## Sequences

`"sequences": {"dbo.seq_orders": "bigint"}` gives `NEXT VALUE FOR` the declared type of its sequence. A sequence
without an entry, or with a type that is not known ([types](#types)), has no type, and a rule that needs it refuses. The
two queries above do not write this key.

The made-up catalogues of the checks are a full example: `tests/tsql_corpus/schema_fixture.json` (both targets) and
`tests/tsql_corpus/schema_oracle_subset.json` (links, owners, synonyms, long and quoted names).
