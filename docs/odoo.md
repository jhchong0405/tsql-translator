# The optional Odoo profile

Odoo stores some fields of its PostgreSQL tables as `jsonb`: a translatable field holds one text per language
(`product_template.name`), a company-dependent field one value per company (`product_product.standard_price`). A
T-SQL statement that reads such a column as plain text or a number would give other rows on PostgreSQL.

The profile is **off** by default. Turn it on with `translate(..., profile="odoo")` or
`python -m tsql_translator --profile odoo`, and give a PostgreSQL schema whose columns carry the Odoo flags:

```json
{"name": "name", "type": "jsonb", "field": {"ttype": "char", "translate": true}}
{"name": "standard_price", "type": "jsonb", "field": {"ttype": "float", "company_dependent": true}}
```

A table can carry `"model": "product.template"`. With the profile on:

| Rule | What it does |
|---|---|
| O01 | A read of a translatable column is the text of one language: `(name ->> 'en_US')`, or `COALESCE(name ->> '<lang>', name ->> 'en_US')` for another language (option `lang`, default `en_US`). Warning W13. |
| O02 | A read of a company-dependent column is the value of one company, cast by the field type: `CAST(standard_price ->> '1' AS DECIMAL)` (option `company`, default 1). Warning W12: NULL where Odoo uses the default value of `ir_default`. |
| O03 | A write into such a column changes only its key: `jsonb_set(..)` in UPDATE and MERGE, `jsonb_build_object(..)` in INSERT. |
| R46 | A write into another `jsonb` column (JSON data, properties) is refused: change it in Odoo. |

Without the profile these flags are ignored: the columns are plain `jsonb` columns, a read is left as written and a
write into a `jsonb` column is refused (R46, "a write into it cannot give the SQL Server result").
