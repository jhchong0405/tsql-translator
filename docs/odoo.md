# The optional Odoo profile

Odoo stores some fields of its PostgreSQL tables as `jsonb`: a translatable field holds one text per language
(`product_template.name`), a company-dependent field one value per company (`product_product.standard_price`). A
T-SQL statement that reads such a column as plain text or a number would give other rows on PostgreSQL.

The profile is **off** by default. Turn it on with `translate(..., profile="odoo")` or
`tsql-translate --profile odoo`, and give a PostgreSQL schema whose columns carry the Odoo flags:

```json
{"name": "name", "type": "jsonb", "field": {"ttype": "char", "translate": true}}
{"name": "standard_price", "type": "jsonb", "field": {"ttype": "float", "company_dependent": true}}
```

A table can carry `"model": "product.template"`. With the profile on ([rules.md](rules.md) lists all rules):

| Rule | What it does |
|---|---|
| O01 | A read of a translatable column is the text of one language: `(name ->> 'en_US')`, or `COALESCE(name ->> '<lang>', name ->> 'en_US')` for another language (option `lang`, default `en_US`). Warning W13. A `SELECT *`, an OUTPUT column (`inserted.name`, `deleted.*`) and a column of an outer query are reads too. |
| O02 | A read of a company-dependent column is the value of one company, cast by the field type: `CAST(standard_price ->> '1' AS DECIMAL)` (option `company`, default 1). Warning W12: NULL where Odoo uses the default value of `ir_default`. |
| O03 | A write into such a column changes only its key: `jsonb_set(..)` in UPDATE and MERGE, `jsonb_build_object(..)` in INSERT. A NULL fails the constraint of a NOT NULL column, as on SQL Server: an INSERT of a value that can be NULL writes `jsonb_set('{}'::jsonb, '{<key>}', to_jsonb(..))` there. `DEFAULT` stays in an INSERT; `SET col = DEFAULT` is refused (R25), because it would replace the values of all languages or companies. |
| R46 | A write into another `jsonb` column (JSON data, properties) is refused: change it in Odoo. |

Without the profile these flags are ignored: the columns are plain `jsonb` columns, a read is left as written, LEN, LEFT,
RIGHT, CONCAT and CONCAT_WS of such a column are refused (R25), because the target would read the JSON object, and a
write into a `jsonb` column is refused (R46, "a write into it cannot give the SQL Server result").
