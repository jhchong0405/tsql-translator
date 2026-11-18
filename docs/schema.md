# The schema (catalogue document)

`translate(..., schema=document)` and `python -m tsql_translator --schema FILE` take one catalogue document of the
target database: a plain dict (or a JSON file) with its tables, columns, types and keys. The translator reads it,
never the database. The same document gives the same result; the built form is kept for the next call (up to 32
documents).

With a schema the rules know the type of each column, so implicit conversions, the type of an expression, the text
comparison rules, NULL rules and the rows that a write changes are exact. Without a schema:

- the type rules are off for every table (warning W19), and a rule that needs a type refuses (R25);
- every write is refused (R19), because the rows to change cannot be matched as SQL Server matches them;
- a table that is not in the schema works the same way (W19 names it).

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
  database name is refused (R12). The schema `dbo` stands for `public`.
- `type`: the PostgreSQL type as `format_type()` gives it. `not_null`, `default` (a `nextval(..)` default is an
  identity) and `keys` (`P` primary, `U` unique, `R` foreign) are optional.
- `tsql_type` (optional): the SQL Server type of the column when you know it (for example a table that was copied
  from SQL Server). It wins over the mapping of `type`.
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
- `data_type`, `precision`, `scale`, `length`, `nullable`, `identity` and `virtual` are the values of
  `ALL_TAB_COLUMNS`: `data_type` is the bare type name (`VARCHAR2`, `NUMBER`, `TIMESTAMP(6)`), and the size of a text
  column is `length` in characters (`CHAR_LENGTH`). `tsql_type` (optional) wins over the mapping, as on PostgreSQL.
- A table that exists under several owners without a synonym is refused (R13): write `OWNER.TABLE`.

## Structure

A document with a wrong structure raises `ValueError` (the command line prints it and exits with 1), and the message
names the bad part, for example `schema: tables[0].columns[0].field.ttype must be a string`. Every table lists at
least one column; names, types and `default` are strings; `precision`, `scale` and `length` are integers;
`not_null`, `nullable`, `identity` and `virtual` are `true` or `false`; `field` is an object with a string `ttype`.
Optional keys may be missing.

## Sequences

`"sequences": {"dbo.seq_orders": "bigint"}` gives `NEXT VALUE FOR` the declared type of its sequence. A sequence
without an entry has no type, and a rule that needs it refuses.

The made-up catalogues of the checks are a full example: `tests/tsql_corpus/schema_fixture.json` (both targets) and
`tests/tsql_corpus/schema_oracle_subset.json` (links, owners, synonyms, long and quoted names).
