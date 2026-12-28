# Known differences from SQL Server

The translator must give the SQL Server 2022 result on Oracle 19c and PostgreSQL 16, or refuse the statement with a
code ([codes.md](codes.md)). This file lists each class that we know where that is not true. The corpus holds the
SQL Server 2022 results; the checks compare them with Oracle XE 18c and PostgreSQL 16 ([testing.md](testing.md)). There
are three kinds:

- **known difference**: the target result differs from the SQL Server result. The table says what you see: a warning, an
  error of the target (**LOUD**: you never get a wrong value silently), or **nothing**.
- **guarded**: the translation runs with a warning, or with a run-time check that raises where SQL Server raises.
- **refused**: you get a code and a position, never a wrong value.

`tests/test_docs.py` runs the examples of this file: a statement of the known differences translates and shows its
warning, a refused statement gives the code of its row on the targets that the row names, and translates on the other
one. A target name after a warning or a code, as in `W01 (oracle)`, means that only this target gives it. The
statements use the tables of the test fixture (`tests/tsql_fixture/`) and some tables of `tests/test_docs.py`.

## What "the same result" means

For the same rows in the tables, the checks compare:

- the rows and the number of columns; the order of the rows only when the statement has an ORDER BY at its top level;
- the values: text and dates exactly, NULL and `''` as two values, a number without its trailing zeros, a float at 9
  significant digits. A date equals a datetime at midnight, because an Oracle DATE holds both;
- the names that the statement gives with AS (the case of another column name can differ);
- for a write, the number of the changed rows and the rows after it;
- an error where SQL Server raises an error, of the same class (overflow, conversion, divide by zero ..). The number and
  the text of the error are those of the target.

The time that a statement needs is not a part of the result: a text comparison with the SQL Server rules cannot use a
normal index (W03).

## Assumptions about the target

- **Rows and types.** The tables of the target hold the rows of the SQL Server tables. The schema document gives the
  type of each column ([schema.md](schema.md)); a column of another type in the database gives other results.
- **Collation.** The text rules are those of `SQL_Latin1_General_CP1_CI_AS`, the default collation of a US English
  server: no difference between capital and small letters, trailing blanks ignored, accents count. The schema document
  has no place for the collation of a column. For a column with another collation write `COLLATE` in the statement.
- **Text rules off.** With `text_rules=False` in Read the comparisons are those of the target (W02).
- **Language.** The session of the T-SQL text is us_english with DATEFORMAT mdy and DATEFIRST 7. For another login
  language write SET LANGUAGE, DATEFORMAT or DATEFIRST before the statement.
- **Clock and time zone.** `GETDATE()`, `SYSDATETIME()` and the other clock functions read the clock of the target
  session: Oracle `SYSTIMESTAMP` of the database host, PostgreSQL `LOCALTIMESTAMP` in the session time zone (W08).
  For the SQL Server value, run the PostgreSQL session in the time zone of the SQL Server host (for example
  `SET TIME ZONE 'UTC'`).
- **Oracle number format.** The conversions between text and numbers need the decimal point `.`: run
  `ALTER SESSION SET NLS_NUMERIC_CHARACTERS = '.,'`. A session of a territory with a decimal comma reads `'1.5'` as an
  invalid number (ORA-01722), also in TRY_CAST. The engine checks run with this setting. They also set the date formats
  and the date language of the session, but no translation needs these: each date conversion carries its own format and
  language. The sort and comparison settings are the defaults of the database.
- **PostgreSQL settings.** The engine checks run with DateStyle `ISO, MDY`, `extra_float_digits` 3 and TimeZone UTC.
- **Environment values.** `OBJECT_ID`, `DB_ID`, `DB_NAME`, `SCHEMA_NAME`, `HOST_NAME`, the login names,
  `@@VERSION` and `@@SERVERNAME` give the value of the target session (W07). So do the names in `sys.schemas` and the
  catalogue and schema columns of INFORMATION_SCHEMA: the schema of a table is `public` or another PostgreSQL schema, on
  Oracle the account, and never `dbo`.
- **Functions of the user.** `dbo.f(x)` goes to the target as it is written. The target must have a function of that
  name with the same result; the translator does not check it.
- **Rights.** The account of the target needs the rights that the statement needs on SQL Server, also on a table of
  another owner: without them Oracle raises ORA-01031 for `UPDATE sales.customers ..`.
- **Triggers, constraints and views** are those of the target. The translator reads the statement and the schema
  document, never the database.

## Without a schema

Without a schema document the translator does not know the type of a column (W19, which names the forms of this table
that the statement has). A form whose translation needs the type is refused where a rule asks for it (R25, for example
`CAST(order_date AS date)`). These forms are **not** refused, and their result can differ, also silently (the results
follow from the rules of the engines: no recorded run shows them):

| Form | Example | SQL Server / Oracle / PostgreSQL |
|---|---|---|
| Division of two int columns on Oracle | `SELECT order_id / 2 AS v FROM orders` with 3 | 1 / 1.5 / 1 |
| AVG of an int column | `SELECT AVG(order_id) AS v FROM orders` with 1 and 2 | 1 / 1.5 / 1.5 |
| DISTINCT, GROUP BY, UNION, COUNT(DISTINCT), MIN and MAX of text | `SELECT DISTINCT city FROM customers` with `KL` and `kl` | 1 row / 2 rows / 2 rows |
| A comparison of two text columns | `SELECT a.name FROM customers a JOIN customers b ON a.city = b.city` | `KL` equals `kl` / no / no |
| ORDER BY of a text column | `SELECT name FROM customers ORDER BY name` | the order of SQL Server / of the session / of the database |
| `+` of two columns | `SELECT name + city AS v FROM customers` | the joined text / a sum or ORA-01722 / an error |
| A result past the range of its type | `SELECT SUM(qty) AS v FROM order_lines` | Msg 8115 past int / a larger number / a larger number |
| A datetime value + or - a column | `SELECT CAST('2024-01-31' AS datetime) + customer_id AS v FROM orders` with 1 | 2024-02-01 / 2024-02-01 / an unknown operator |

A comparison with a text literal (`city = 'KL'`) follows the SQL Server rules also without a schema. Give a schema for
each statement whose result must be exact. A write needs one (R19), except CREATE TABLE and DROP TABLE.

## Known differences

The results come from the engine checks. A result with `*` follows from the rules of the engines: no recorded run
shows it.

| Class | You see | Example | SQL Server / Oracle / PostgreSQL |
|---|---|---|---|
| The last bit of COS, TAN, ATAN, ASIN, ACOS and COT on both targets, and of LOG10 on PostgreSQL (the maths library of the platform) | nothing | `SELECT COS(-1.0) AS v` | 0.5403023058681397 / 0.5403023058681398 / 0.5403023058681398 |
| The order in which the rows of a float sum are added: STDEV and VAR of a hash aggregate, and SUM, AVG and the variances of a partition without an ORDER BY or of a whole-partition frame | nothing | `SELECT SUM(rating) OVER (PARTITION BY parent_id) AS v FROM products` | the last digits differ * |
| A float SUM or AVG of values near 1E308 with both signs: the order of the rows decides if a partial sum leaves the range | nothing, or an error | `SELECT SUM(rating) AS v FROM products` with 1E308, 1E308 and -1E308 | each server: 1E308 or an overflow error * |
| Oracle: an int expression whose inner step leaves the range of int while the last step comes back into it (the check reads the whole expression) | nothing | `SELECT 2147483647 + 1 - 1 AS v` | Msg 8115 / 2147483647 / integer out of range * |
| A money or smallmoney expression whose inner step leaves the range of its type while the last step comes back into it (the check reads the whole expression) | nothing | `SELECT CAST(900000000000000 AS money) * 2 - CAST(900000000000000 AS money) AS v` | Msg 8115 / 900000000000000 / 900000000000000 * |
| The lowest money or smallmoney value after a minus or divided by -1 | nothing | `SELECT -credit_limit AS v FROM customers` with -922337203685477.5808 | Msg 8115 / 922337203685477.5808 / 922337203685477.5808 * |
| A GROUP BY key with a money or smallmoney expression that leaves the range of its type inside it | nothing | `SELECT COUNT(*) AS n FROM customers GROUP BY credit_limit * 2` | Msg 8115 / one group more / one group more * |
| Oracle: a float step that gives Infinity inside an expression whose value is a number again | nothing | `SELECT 1 / (1E308 * 10) AS v` | Msg 8115 / 0 / out of range * |
| Oracle: a GROUP BY key of an int or float expression that leaves the range of its type and is not in the select list | nothing | `SELECT COUNT(*) AS n FROM products GROUP BY qty_on_hand + 2147483647` | Msg 8115 / one group more / integer out of range * |
| PostgreSQL: POWER whose exact result is 2 to the power -1075 | LOUD | `SELECT POWER(2E0, -1075E0) AS v` | 4.9E-324 / not measured / underflow * |
| PostgreSQL: a chain of more than four float steps (`*`, `/`, EXP, POWER) that underflows after the fourth one: only the first four have the check that gives 0 | LOUD | `SELECT rating * rating * rating * rating * rating * rating AS v FROM products` with 1E-60 | 0 / 0 / underflow * |
| Oracle: LEN of a varchar(max) or nvarchar(max) value counts a character past U+FFFF one time | nothing (W01 (oracle) names another class) | `SELECT LEN(remarks) AS v FROM orders` with one emoji | 2 / 1 / 2 * |
| LEFT, RIGHT, SUBSTRING, STUFF, CHARINDEX, PATINDEX and REPLICATE count a character past U+FFFF one time; SQL Server counts its two UTF-16 units (Oracle also fills such a value of nchar(n) up to n characters). A text that SQL Server cuts between the two units keeps the whole character on PostgreSQL. So does a CAST or CONVERT to nvarchar(n) of a value that is not one constant | nothing (W01 (oracle) names another class) | `SELECT LEFT(N'😀b', 2) AS v` | `😀` / `😀b` / `😀b` * |
| Oracle stores '' as NULL: LEFT, RIGHT, REPLICATE and SPACE of a count of 0 (also a bit 0); LEN, ISNULL and CHARINDEX of a text column; COUNT(DISTINCT) and APPROX_COUNT_DISTINCT, which count '' on SQL Server (the second one also beside a text of blanks); SUBSTRING, LEFT, RIGHT, REPLICATE and STUFF of a max type that give ''; a text column with '' that is converted to a date or time type (1900-01-01 00:00 on SQL Server) | W01 (oracle) | `SELECT LEFT(sku, 0) AS v FROM products` | '' / NULL / '' |
| Oracle stores '' as NULL: TRY_CAST and TRY_CONVERT of a text column that holds '' to an int, float, money or bit type (CAST and CONVERT give W01; a `''` in a CASE, IIF, COALESCE or ISNULL converts as on SQL Server) | nothing | `SELECT TRY_CAST(s_vc AS int) AS v FROM w_matrix` with `''` | 0 / NULL / 0 |
| A datetime column whose Oracle table has the type DATE keeps no fraction of a second, also where the value is read: a CAST to float, a DATEADD, a comparison with `x AT TIME ZONE 'zone'`. So `order_date >= '2024-12-31 23:59:59.997'` does not find the row with that value | nothing | `SELECT order_date FROM orders` | 2024-02-02 23:59:59.997 / 2024-02-02 23:59:59 / 2024-02-02 23:59:59.997 |
| A PIVOT value with a fraction of a second finds no row in such a column | nothing | `SELECT * FROM (SELECT order_id, order_date FROM orders) s PIVOT (COUNT(order_id) FOR order_date IN ([2024-01-31 23:59:59.997])) p` with that time in one row | 1 / 0 / 1 * |
| UNPIVOT over columns of different types (also another length, precision or scale): SQL Server refuses the list, the targets take one common type | nothing | `SELECT v FROM (SELECT 2 AS b, CAST(3 AS bigint) AS c) s UNPIVOT (v FOR j IN (b, c)) w` | Msg 8167 / 2 rows / 2 rows * |
| The schema and database names of the catalogue views are those of the target, so `TABLE_SCHEMA = 'dbo'` finds no row | W07, W19 | `SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = 'orders'` | dbo / the account / public |
| A text compared with a datetime or smalldatetime value keeps its literal value; SQL Server rounds the text into the type (a design choice; the subject of an IN list follows it) | W06 | `DECLARE @d datetime = '2024-01-31 13:45:10'; SELECT 1 AS a WHERE @d = '2024-01-31 13:45:10.001'` | one row / no row / no row |
| PostgreSQL timestamp and time keep 6 fraction digits, so a 7th digit is lost (also a datetime converted to datetime2(7) or time(7), and a datetimeoffset(7) value in CONVERT style 126 and 127, DATEPART(nanosecond), DATEDIFF(nanosecond) and a comparison). The text of a datetime2(7) or time(7) value that is no constant ends with 0: `.1234567` is shown as `.1234560` | W09 | `DECLARE @t time(0) = '13:45:10'; SELECT 1 AS a WHERE @t = '13:45:10.0000004'` (postgres) | no row / no row / one row |
| Unicode text with a hyphen or an apostrophe in a comparison or an ORDER BY: SQL Server compares nvarchar text with word sort, which ignores `-` and `'`; both targets compare every character. The corpus cases `class_ws_literals`, `class_ws_name_between`, `class_ws_name_gt_o_z`, `class_ws_name_lt_ob` and `class_ws_order_values` of `query` fail on both targets; `class_ws_order_varchar` is the control with varchar text, which is equal | nothing | `SELECT CASE WHEN N'co-op' < N'coop' THEN 1 ELSE 0 END AS v` | 0 / 1 / 1 |
| Unicode text whose letters differ only in the width, the kana type or an expansion (`Ａ` and `A`, `あ` and `ア`, `ß` and `ss`): SQL Server compares them as equal, both targets do not. A constant with such a letter against a column has the warning; two such constants are refused, also in a column of constants; two columns of a table, and DISTINCT, GROUP BY and UNION of them, show nothing | W25 | `SELECT name FROM customers WHERE name = N'Ａ'` with `A` | one row / no row / no row |
| MIN, MAX and ORDER BY of text with punctuation: the order of the target collation | W25 | `SELECT MIN(name) AS v FROM customers` (oracle) | the first name of each order * |
| Binary columns whose values differ only in 0x00 bytes at the end: SQL Server compares them as equal | nothing | `SELECT CASE WHEN hash_a = hash_b THEN 1 ELSE 0 END AS v FROM scans` with 0x01 and 0x0100 | 1 / 0 / 0 |
| Oracle: ORDER BY of a varchar(max) or nvarchar(max) value reads its first 4,000 characters | W17, W03 | `SELECT order_id FROM orders ORDER BY remarks` (oracle) | the order of the whole text / of the first 4,000 characters / of the whole text * |
| Oracle: DISTINCT, GROUP BY, UNION, MIN and MAX of a varchar(max) or nvarchar(max) value of more than 4,000 bytes | LOUD, W03 | `SELECT DISTINCT remarks FROM orders` | rows / ORA-22835 / rows |
| Oracle: REPLACE with a result of more than 4,000 bytes (LEN of such a result is exact up to 8,000 characters) | LOUD (W01 (oracle) names another class) | `SELECT REPLACE(code, '0', REPLICATE('x', 2000)) AS v FROM customers` | 4,002 characters / ORA-22835 / 4,002 characters * |
| Oracle: REPLACE with a result of more than 4,000 bytes from a text without a known length: the replacements that do not fit are left out | nothing (W01 (oracle) and W19 name other classes) | `SELECT REPLACE(a, 'x', b) AS v FROM t` without a schema file | the whole text, up to 8,000 bytes / the first replacements / the whole text * |
| REPLACE of a text that is no max type ends at 8,000 bytes on SQL Server; LEN on Oracle and every read on PostgreSQL see the whole text | nothing (W01 (oracle) names another class) | `SELECT LEN(REPLACE('000', '0', REPLICATE('x', 3000))) AS v` | 8000 / 9000 / 9000 * |
| REPLICATE of a text that is no max type past 8,000 bytes: SQL Server keeps whole copies only, and the target also a part of the last one | nothing | `SELECT LEN(REPLICATE('abcdefg', 5000)) AS v` (postgres) | 7994 / refused / 8000 |
| Oracle: STRING_AGG and the FOR XML list are LISTAGG, which ends at 4,000 bytes | LOUD, W16, W01 | `SELECT STRING_AGG(name, ',') AS v FROM customers` (oracle) | 8,000 bytes or more / ORA-01489 / no limit * |
| Oracle: a `+` or CONCAT of texts that are no max type whose result is over 4,000 bytes; with Unicode text and an NCHAR value over 2,000 characters it is ORA-01401 | LOUD (W01 (oracle) names another class) | `SELECT REPLICATE('a', 3999) + code AS v FROM customers` | 4,003 characters / ORA-01489 / 4,003 characters |
| The display scale of an exact number: the value is equal, the digits after the point differ | nothing | `SELECT $1.5 AS v` | 1.5000 / 1.5 / 1.50 |
| A decimal chain whose middle step overflows its type while a later step brings the value back | nothing | `SELECT CAST(9.5 AS decimal(38,37)) + CAST(0.5 AS decimal(38,37)) - CAST(1 AS decimal(38,37)) AS v` | Msg 8115 / 9 / 9 |
| Oracle: LAG and LEAD with a run-time bigint offset past the range of int (a constant offset is refused) | nothing | `SELECT LEAD(order_id, big_qty, -7) OVER (ORDER BY order_id) AS v FROM order_lines` with 9223372036854775807 | Msg 8115 / -7 / an overflow error |
| Oracle: PERCENTILE_DISC of a number or a date in a query with a join, GROUP BY, an aggregate or a `*`, with a fraction whose product with the number of rows is not exact in binary (0.55 of 100 rows): the row before or after | nothing | `SELECT PERCENTILE_DISC(0.55) WITHIN GROUP (ORDER BY c.credit_limit) OVER () AS v FROM customers c JOIN orders o ON o.customer_id = c.customer_id` (oracle) with 100 rows | the value of the row 56 / 55 / refused |
| PostgreSQL: CHAR(n) of a column that is 0 on one row (a PostgreSQL text holds no NUL; `CHAR(0)` of a constant is refused) | LOUD, W24 | `SELECT CHAR(qty_on_hand) AS v FROM products` with 0 | the NUL character / the NUL character / null character not permitted |
| CHAR above 127 and ASCII of such a letter follow code page 1252 | W24 | `SELECT CHAR(qty_on_hand) AS v FROM products` with 163 | the letter of the code page of the database / `£` / `£` * |
| A time with a fraction of a second as the item of a FOR XML list: the xml text of the fraction is not measured | LOUD, W22, W01 (oracle), W16 (oracle) | `SELECT STUFF((SELECT CAST('13:45:10.5' AS time) FROM customers FOR XML PATH('')), 1, 0, '') AS v` | the times with the fraction / an error / an error |
| FORMAT of a float of 1E18 and more (a float has no digit count in its type, so the mask holds 18 digits; the mask of a constant has its digits) | LOUD | `SELECT FORMAT(rating, 'N0') AS v FROM products` with 1E20 | 100,000,000,000,000,000,000 / an overflow error / an overflow error |
| Oracle ROUND(x, -d) with d over 108 of a run-time x near the NUMBER range | LOUD | `SELECT ROUND(rating, -308) AS v FROM products` with 5E307 | 1E308 / ORA-01426 / 1E308 |
| Oracle: a text with blanks over the length of its column, from a subquery, a random value or an expression of more than 32 nodes | LOUD, W15, W25 (oracle) | `UPDATE t_kv SET k = (SELECT MAX(code) FROM customers)` (write) | the blanks are cut / ORA-12899 / the blanks are cut |
| PARTITION BY a constant whose conversion fails | LOUD, W01 (oracle) | `SELECT COUNT(*) OVER (PARTITION BY CAST('a' AS int)) AS n FROM orders` | one partition / ORA-01722 / invalid input syntax |
| TRY_CAST of a text with two time-zone offsets to date, datetime2(7) or time(7) | LOUD, W10 | `SELECT TRY_CAST(CAST('2024-02-29 13:45:10 +08:00 +00:00' AS varchar(40)) AS date) AS v` | NULL / ORA-01722 / invalid input syntax |
| The text of an error: where SQL Server raises a compile error, the target raises its own error | LOUD | `SELECT CASE WHEN 10 IN (SELECT a, b FROM (SELECT 10 AS a, 1 AS b) AS t UNION SELECT 9, 2) THEN 1 END AS v` | Msg 116 / ORA-00913 / subquery has too many columns |
| An object that is not there (Msg 208, Msg 3701) or that is there already (Msg 2714): the target raises its own error. On PostgreSQL the name of a table that is there in another case is refused | LOUD, W14 (oracle) | `DROP TABLE t_absent` (write) | Msg 3701 / ORA-00942 / table "t_absent" does not exist |
| A derived-table or CTE column that holds the shown text of a datetimeoffset value, sorted by a position or by an alias: both targets sort the text, SQL Server sorts the instant. A sort by the name of the column is refused | W26 (postgres), nothing on Oracle | `WITH c AS (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS v UNION ALL SELECT CAST('2024-01-01 00:00:00 +00:00' AS datetimeoffset(0))) SELECT TOP 1 v FROM c ORDER BY 1` | 2024-01-01 01:00:00 +08:00 / 2024-01-01 00:00:00 +00:00 / 2024-01-01 00:00:00 +00:00 |
| `ISNULL` of a scalar subquery that selects an untyped NULL: SQL Server types the subquery as int and converts the second argument to int; both targets keep the text. `COALESCE((SELECT NULL), ..)` is refused; `ISNULL(NULL, ..)` and a typed NULL translate as SQL Server | nothing | `SELECT ISNULL((SELECT NULL), '0007') AS v` | 7 / '0007' / '0007' |
| A client shows an Oracle BINARY_FLOAT value (a real variable or real arithmetic) with the digits of its double value; SQL Server shows the shortest text of the real value. The value is equal | nothing | `DECLARE @r real = 1.1; SELECT @r AS v` | 1.1 / 1.100000023841858 / 1.1 |
| `x AT TIME ZONE 'zone'` uses the time-zone rules of the target (IANA; the zone of each Windows name is that of the Unicode CLDR data, [THIRD-PARTY.md](../THIRD-PARTY.md)); SQL Server uses the Windows rules. They differ for a repeated local time at the end of daylight saving time, a local time before the current rule of a zone, a local time that does not exist (Oracle raises ORA-01878) and a UTC time before the year 1. A time in the current rule of a zone without daylight saving time is equal | W26 (postgres), nothing on Oracle | `SELECT CAST('1981-06-01 12:00:00' AS datetime2(0)) AT TIME ZONE 'Singapore Standard Time' AS v` | +08:00 / +07:30 / +07:30 |
| A Unicode text written into a varchar variable: SQL Server stores `?` for each character outside its code page; both targets keep the letters (`nvarchar_in_varchar`) | nothing | `DECLARE @n varchar(100) = (SELECT name FROM products WHERE product_id = 11); SELECT @n AS v` | `Side Mirror ???` / `Side Mirror 后视镜` / `Side Mirror 后视镜` |
| A constant N'..' with letters that the character set of an Oracle database may not store (option `charset`) | W28 | `SELECT N'后视镜' AS v` (oracle) with `charset="WE8MSWIN1252"` | the letters / `?` when the client sends the text in that character set / the letters |
| PARSE and TRY_PARSE of a text column: the run-time parse raises a conversion error for a text form that it does not reproduce, where SQL Server gives a value (`fail closed`) | LOUD, W10 | `SELECT TRY_PARSE(s_vc AS date) AS v FROM w_matrix` with `'3/2/24'` | 2024-03-02 / a conversion error / a conversion error |
| A text column with a date text that the run-time parse does not read raises, also for TRY_CAST, TRY_CONVERT and ISDATE: a month name with a year of one or two digits, without a day or in another order, a date with a Z (not for datetime), a numeric date with a year of one digit, a numeric date that can have the day first under a CONVERT style whose reading was not measured, a time with a field of three digits or with a Z in a conversion to datetime (ISDATE reads both). A literal of the month and time forms translates | LOUD, W10 | `SELECT TRY_CAST(s_vc AS date) AS v FROM w_matrix` with `'29-Feb-24'` | 2024-02-29 / a conversion error / a conversion error |
| A text column with a date text with a `T` and a blank or a tab before the date or before the Z or the offset: SQL Server reads no date, time or datetime2 there, and a datetime with a blank before the Z | W10 | `SELECT TRY_CAST(v AS datetime2(0)) AS x FROM (VALUES (' 2024-02-29T13:45:10')) t(v)` | NULL / 2024-02-29 13:45:10 / 2024-02-29 13:45:10 |
| Oracle: a date before 1582-10-15 is a date of the Julian calendar, so its day of the week, its week and a count of days over 1582-10-15 differ (DATETRUNC of the week of a literal date is exact) | nothing | `SELECT DATETRUNC(iso_week, cal_date) AS v FROM calendar` with 1500-03-01 | 1500-02-26 / 1500-02-24 / 1500-02-26 * |
| ISNUMERIC of a text with a currency sign other than `$`, or with a vertical tab, a form feed or a no-break space | W11 | `SELECT ISNUMERIC(s_vc) AS v FROM w_matrix` with `'€5'` | 1 / 0 / 0 * |
| SQL Server stops on the error of an assignment that the statement does not read; the translation reads only what the statement reads | W30 | `DECLARE @a int, @b tinyint; SELECT @a = product_id, @b = qty_on_hand FROM products WHERE product_id = 12; SELECT @a AS v` | Msg 220 (tinyint overflow) / 12 / 12 |
| OBJECT_ID with the type FN, IF or TF: Oracle finds a function of each kind, and PostgreSQL finds a function that returns rows for IF and for TF, because the catalogue does not tell the two kinds apart | W07 | `SELECT OBJECT_ID('dbo.fn_lines', 'TF') AS v` of an inline function | NULL / the id / the id * |
| A SELECT assignment of a date into a datetime or smalldatetime variable over more than one row: SQL Server can convert the date of each row, and it stops on one outside the range of the type; the translation converts only the row that the assignment takes | W30 | `DECLARE @d datetime; SELECT @d = launched_on FROM products ORDER BY product_id; SELECT @d AS v` with 1600-01-01 in the first row | Msg 242 / the date of the last row / the date of the last row * |
| A method of a column of a CLR type (`ToString`, `STAsText`) goes to the target as it is written | LOUD | `SELECT remarks.ToString() AS v FROM orders` | the text / an unknown function / an unknown function * |
| A LIKE pattern that is not a constant: a [ ] set is plain text on the targets, and with an ESCAPE character the trailing blanks of a varchar value count. On Oracle such a pattern of more than 512 bytes on a varchar value raises ORA-12733 | W05 | `SELECT customer_id FROM customers WHERE code LIKE state` with `'ab'` and `'a[bc]'` | one row / no row / no row * |
| A letter range of a LIKE or PATINDEX pattern holds the accented letters of Latin-1 between its ends (`[a-f]` matches `é`), and no other letter outside ASCII | W05 | `SELECT sku FROM products WHERE sku LIKE '[A-C]%'` | with `Ā` / without / without * |
| SQL Server stops a recursive CTE after 100 levels, or after the levels of a MAXRECURSION hint; Oracle stops only a cycle, and PostgreSQL runs on. A number of levels that the text gives is refused | W04 | `WITH n AS (SELECT MIN(id) AS i FROM m_source UNION ALL SELECT i + 1 FROM n WHERE i < 200) SELECT COUNT(*) AS c FROM n` from the id 1 | Msg 530 / 200 / 200 * |
| Hints are removed. `NOLOCK` reads rows that are not committed on SQL Server; the targets read committed rows | W04 | `SELECT order_id FROM orders WITH (NOLOCK)` | also uncommitted rows / committed rows / committed rows * |
| SET TRANSACTION ISOLATION LEVEL is removed: the statement runs in the isolation level of the target session | nothing | `SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SELECT order_id FROM orders` | also uncommitted rows / committed rows / committed rows * |
| SET ANSI_WARNINGS OFF in Read is removed | W29 | `SET ANSI_WARNINGS OFF; SELECT 1 / qty_on_hand AS v FROM products` with 0 | NULL (with ARITHABORT OFF) / an error / an error * |
| RAND() is one value for each query; Oracle does not guarantee that it computes the scalar subquery one time | W23 | `SELECT RAND() AS v FROM orders` (oracle) | one value / one value, not guaranteed / one value * |
| A group of texts that differ in case or trailing blanks shows the smallest of them; SQL Server shows any one of them | W03 | `SELECT city, COUNT(*) AS n FROM customers GROUP BY city` | `KL` or `kl` / `KL` / `KL` * |
| The unique keys of the target compare the bytes of a text: a row that SQL Server refuses is stored | W15 | `INSERT INTO t_kv (k, v, n) VALUES ('A', 'x', 1)` (write) beside the key `a` | Msg 2627 / stored / stored * |
| A write through a CTE that picks rows by a ROW_NUMBER, NTILE, LAG, LEAD, FIRST_VALUE, LAST_VALUE or ROWS frame whose order has tied rows: each server numbers the tied rows in its own order | W31 | `WITH x AS (SELECT id, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY qty) AS rn FROM loc_part) DELETE FROM x WHERE rn > 1` (write) | one of the tied rows stays, and it can be another one |
| Oracle: an UPDATE .. FROM or a MERGE whose source gives several rows for one target row. SQL Server takes one of them in an UPDATE and raises Msg 8672 in a MERGE; PostgreSQL refuses an UPDATE without a proof of one row (R18) | LOUD | `UPDATE t SET val = d.val FROM m_target t JOIN m_source_dup d ON d.id = t.id` (oracle, write) | one of the rows / ORA-30926 / refused |
| Oracle: a UNIQUE column or constraint accepts a second row whose key columns are all NULL (CREATE UNIQUE INDEX does so with 32 such columns only); PostgreSQL gets NULLS NOT DISTINCT | W32, W14 | `ALTER TABLE t_alt ADD a int NULL UNIQUE` (oracle, write) on a table with two rows | Msg 1505 / runs / could not create unique index |
| Oracle: an index or a key over text columns that are together too long for one index entry (6,398 bytes in a block of 8 KB; the key of a text is longer than the text) | LOUD, W03, W14 | `CREATE UNIQUE INDEX ux_long ON customers (code, name)` (oracle, write) with two long columns | an index with a warning / ORA-01450 / an index |
| Oracle: an overflow in a computed column comes when the column is read, also for PERSISTED; SQL Server and PostgreSQL raise it at the write for PERSISTED | LOUD, W14 (oracle) | `CREATE TABLE t_new (a int, b int, c AS (a * b) PERSISTED)` (write) with two large values | an error at the INSERT / at the SELECT / at the INSERT |
| Oracle commits before and after DDL and TRUNCATE | W14 | `DROP TABLE t_alt` (oracle, write) | can be rolled back / cannot / can * |
| The Odoo profile: a value of one company or one language | W12, W13 | [odoo.md](odoo.md) | the value of each language and company / no profile / one value |

Warnings without a difference in the rows: W03 (the speed of a text comparison), W20 (a name over 63 bytes is cut by
PostgreSQL, and `"` in a name becomes `'` on Oracle), W22 (`&amp;` stays, as on SQL Server) and W27 (a message of the
SQLGlot parser).

## Guarded

- W26 (PostgreSQL): for a text compared with a datetimeoffset value, the value shows in the session time zone; the
  instant and the comparison are exact. A datetimeoffset value of COALESCE, ISNULL, CASE, IIF, CHOOSE, NULLIF, MIN,
  MAX or a window has no offset on PostgreSQL: only the reads of the instant translate there (a comparison,
  DATEDIFF, DATEPART of the second or a fraction, AT TIME ZONE and CONVERT style 127); a read of its local parts is
  refused (R42).
- `x AT TIME ZONE 'zone'` has the fraction digits of x, as SQL Server types it. Its comparison with a
  datetimeoffset value, `SYSDATETIMEOFFSET()`, another AT TIME ZONE value, a datetime value or a text translates on
  both targets; its comparison with a datetime2, date or smalldatetime value that is not a literal is refused.
- A date or time text in COALESCE, ISNULL, CASE, IIF or CHOOSE that does not convert raises at run time only where
  SQL Server reads it.
- The range guards and the cast to the SQL Server result type raise where SQL Server raises Msg 8115.

## Refused forms that SQL Server runs

The functions, statements and clauses that never translate are in
[codes.md](codes.md#functions-without-a-translation). This list has the forms that are refused for some types, some
places or one target only. A code without a target name is the code of both targets; `R25 (oracle)` means that the
statement translates on PostgreSQL. Where the form to write instead gives another result, the words before it say so.

### Variables and session

| Form | Code | Example | Write instead |
|---|---|---|---|
| A variable of the type uniqueidentifier, binary, varbinary, datetimeoffset, text, ntext, image, xml or sql_variant | R25 | `DECLARE @id uniqueidentifier = 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'; SELECT name FROM customers WHERE customer_guid = @id` | the value in the statement: `SELECT name FROM customers WHERE customer_guid = 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'` |
| A variable that gets a value of another type family: text from a date, bit, decimal, money or float value, a number from a text or date value, a date from a number or text value | R25 | `DECLARE @v varchar(20) = (SELECT MAX(order_date) FROM orders); SELECT @v AS v` | the conversion in the query: `DECLARE @v varchar(20) = (SELECT CONVERT(varchar(20), MAX(order_date)) FROM orders); SELECT @v AS v` |
| A time variable from another value than a time text | R25 | `DECLARE @t time(0) = GETDATE(); SELECT @t AS v` | `SELECT CAST(GETDATE() AS time(0)) AS v` |
| A smalldatetime variable from a value that is not a constant; a datetime variable from a datetime2 value | R25 | `DECLARE @d smalldatetime = GETDATE(); SELECT @d AS v` | the value in the query: `SELECT CAST(GETDATE() AS smalldatetime) AS v` |
| A bit, money, decimal or date variable from a binary literal | R25 | `DECLARE @m money = 0x01; SELECT @m AS v` | the number itself: `DECLARE @m money = 0.0001; SELECT @m AS v` |
| A variable whose value depends on DATEFORMAT, DATEFIRST or LANGUAGE, read after another SET, or on a function or catalogue view of the current database, read after another USE | R25 | `SET DATEFIRST 1; DECLARE @w int = (SELECT MAX(DATEPART(weekday, order_date)) FROM orders); SET DATEFIRST 7; SELECT @w AS v` | read the variable before the second SET |
| A SELECT DISTINCT assignment with OFFSET | R25 | `DECLARE @a int; SELECT DISTINCT @a = customer_id FROM orders ORDER BY customer_id OFFSET 2 ROWS; SELECT @a AS v` | the different rows in a derived table: `DECLARE @a int; SELECT @a = d.customer_id FROM (SELECT DISTINCT customer_id FROM orders) d ORDER BY d.customer_id OFFSET 2 ROWS; SELECT @a AS v` |
| Oracle: OBJECT_ID, OBJECT_NAME, SCHEMA_NAME, DB_NAME, DB_ID and USER_NAME after USE of another database | R25 (oracle), R12 (postgres) | `USE archive; SELECT DB_NAME() AS v` | read the value before the USE |
| Oracle: a table of a linked database that the catalogue does not hold there, when the home database has a table of that name | R25 (oracle), R12 (postgres) | `SELECT order_id FROM archive.dbo.orders` | a table that the catalogue holds: `SELECT order_id FROM orders` |
| SET TEXTSIZE with a limit and a result column of a max type, or without a known type, also an operand of CONCAT: SQL Server cuts the returned value | R24 | `SET TEXTSIZE 5; SELECT remarks FROM orders` | LEFT with a number of characters (TEXTSIZE counts bytes): `SELECT LEFT(remarks, 5) AS remarks FROM orders` |

### Types and conversions

| Form | Code | Example | Write instead |
|---|---|---|---|
| Oracle: a decimal value CAST to real | R25 (oracle) | `SELECT CAST(unit_price AS real) AS v FROM products` | `SELECT CAST(CAST(unit_price AS float) AS real) AS v FROM products` |
| Oracle: a float, decimal or money value written into a column of the Oracle type DATE | R25 (oracle) | `UPDATE w_matrix SET t_dtm = s_flt` (write) | a date value |
| Oracle: a real value written into a bit column | R25 (oracle) | `UPDATE products SET is_active = CAST(rating AS real)` (write) | `UPDATE products SET is_active = rating` (write) |
| A written value whose type the translator does not know, such as the result of a user function | R25 | `UPDATE t_kv SET n = dbo.f(1)` (write) | CAST the value to the type of the column |
| A column of a set operation with a binary value in one branch and another type family in another | R25 | `SELECT CAST(0x01 AS varbinary(4)) AS v UNION ALL SELECT 1` | `SELECT CAST(0x01 AS int) AS v UNION ALL SELECT 1` |
| Arithmetic on a binary literal without an integer beside it | R25 | `SELECT 0x0A + 1.5 AS v` | the integer value: `SELECT CAST(0x0A AS int) + 1.5 AS v` |
| Two binary constants that differ only in 0x00 bytes at the end | R25 | `SELECT CASE WHEN 0x01 = 0x0100 THEN 1 ELSE 0 END AS v` | the two constants with the same length |
| PostgreSQL: ISNULL or arithmetic of a column of a VALUES table or a set operation that holds only untyped NULLs, beside a value that is no text | R25 (postgres) | `SELECT ISNULL(t.v, 5) AS v FROM (VALUES (NULL), (NULL)) AS t(v)` | `SELECT ISNULL(t.v, 5) AS v FROM (VALUES (CAST(NULL AS int)), (NULL)) AS t(v)` |
| ISNULL, LAG or LEAD whose first value is a STUFF with an insert of `''`, with a start or an end outside the text, or with a start or length that is no literal, or a REPLICATE with a count below 1, when the default is longer than each text that this value can give | R25 | `SELECT ISNULL(REPLICATE('x', -1), 'Unknown') AS v` | `SELECT ISNULL(CAST(REPLICATE('x', -1) AS varchar(10)), 'Unknown') AS v` |
| A NULL of the type image or sql_variant | R25 | `SELECT CAST(NULL AS image) AS v` | `SELECT CAST(NULL AS varbinary(max)) AS v` |
| Oracle: a NULL of the type xml | R25 (oracle) | `SELECT CAST(NULL AS xml) AS v` | `SELECT CAST(NULL AS nvarchar(max)) AS v` |
| Oracle: a uniqueidentifier column of the type RAW(16) that is compared with text, written from or into text, or read by a text function | R25 (oracle) | `SELECT CAST(token_id AS varchar(36)) AS v FROM tokens` | a column of the type CHAR(36) |
| PostgreSQL: a simple CASE that compares a value with a real and with a value of another type | R25 (postgres) | `SELECT CASE 1.5 WHEN CAST(1 AS real) THEN 1 WHEN 2.5 THEN 2 END AS v` | `SELECT CASE WHEN 1.5 = CAST(1 AS real) THEN 1 WHEN 1.5 = 2.5 THEN 2 END AS v` |
| CONVERT of a float value with a style; CONVERT of a money value with a style other than 0, 1, 2, 3, 21, 120, 126 and 128, or with one of these but 0 into a char type or in TRY_CONVERT | R25 | `SELECT CONVERT(char(20), credit_limit, 1) AS v FROM customers` | `SELECT CAST(CONVERT(varchar(20), credit_limit, 1) AS char(20)) AS v FROM customers` |
| A CONVERT style that is a column or a subquery where the style is not read: SQL Server gives NULL for a NULL style | R25 | `SELECT CONVERT(varchar(20), order_id, customer_id) AS v FROM orders` | when the style is never NULL: `SELECT CONVERT(varchar(20), order_id) AS v FROM orders` |
| STDEV, STDEVP, VAR and VARP with DISTINCT | R25 | `SELECT STDEV(DISTINCT rating) AS v FROM products` | `SELECT STDEV(d.rating) AS v FROM (SELECT DISTINCT rating FROM products) d` |
| ISDATE of a decimal, money, float or bit value | R25 | `SELECT ISDATE(1.5) AS v` | `SELECT ISDATE(CAST(1.5 AS varchar(10))) AS v` |
| Oracle: STR with a length over 63 | R25 (oracle) | `SELECT STR(rating, 70) AS v FROM products` | a length up to 63 |
| FORMAT of a number with a pattern that holds a blank, or a 0 after a # in the decimals | R36 | `SELECT FORMAT(unit_price, '0.#0') AS v FROM products` | `SELECT FORMAT(unit_price, '0.00') AS v FROM products` |

### Text

| Form | Code | Example | Write instead |
|---|---|---|---|
| A varchar literal with characters outside code page 1252 | R25 | `SELECT '后视镜' AS v` | to keep the letters: `SELECT N'后视镜' AS v` |
| Two Unicode constants that differ only in the width, the kana type or an expansion | R25 | `SELECT CASE WHEN N'ß' = N'ss' THEN 1 ELSE 0 END AS v` | the value of the comparison |
| A binary argument of a text function. A binary literal whose bytes are a text translates in CHARINDEX, REPLACE, STUFF, REVERSE, ASCII, UNICODE, CONCAT and CONCAT_WS | R25 | `SELECT UPPER(0x41) AS v` | `SELECT UPPER(CONVERT(varchar(10), 0x41)) AS v` |
| DATALENGTH of a TRANSLATE whose second argument alone is Unicode | R25 | `SELECT DATALENGTH(TRANSLATE('abc', N'b', 'x')) AS v` | the three arguments of one type: `SELECT DATALENGTH(TRANSLATE('abc', 'b', 'x')) AS v` |
| UPPER, LOWER, LTRIM and RTRIM of a time or datetimeoffset value | R25 | `SELECT LTRIM(CAST('13:45:10' AS time(3))) AS v` | `SELECT LTRIM(CAST(CAST('13:45:10' AS time(3)) AS varchar(12))) AS v` |
| An order (ORDER BY, <, >, BETWEEN, MIN, MAX) under a _CI_ collation of another language | R30 | `SELECT name FROM customers ORDER BY name COLLATE French_CI_AS` | when the English order is right: `SELECT name FROM customers ORDER BY name COLLATE Latin1_General_CI_AS` |
| Every use of a Turkish or Azeri _CI_ collation, of a German phone book collation that is not binary, and of an accent-insensitive collation | R30 | `SELECT name FROM customers WHERE name = 'x' COLLATE Turkish_CI_AS` | when the English rules are right: `SELECT name FROM customers WHERE name = 'x' COLLATE Latin1_General_CI_AS` |
| A letter range of LIKE or PATINDEX under a _CI_ collation of another language, and one of LIKE under a case-sensitive collation that is not binary | R30 | `SELECT name FROM customers WHERE name COLLATE French_CI_AS LIKE '[o-p]%'` | when the English order is right: `SELECT name FROM customers WHERE name COLLATE Latin1_General_CI_AS LIKE '[o-p]%'` |
| A letter range of PATINDEX under a case-sensitive collation that is not binary | R25 | `SELECT PATINDEX('%[A-Z]%', name COLLATE Latin1_General_CS_AS) AS v FROM customers` | for the capital letters A to Z only: `SELECT PATINDEX('%[A-Z]%', name COLLATE Latin1_General_BIN2) AS v FROM customers` |
| A [ ] range whose low end is above its high end in code-point order | R25 | `SELECT name FROM customers WHERE name LIKE '[z-a]'` | the range in its order: `SELECT name FROM customers WHERE name LIKE '[a-z]'` |
| Oracle: a LIKE or PATINDEX pattern whose regular expression has more than 512 bytes, with equal sets in a row counted as one | R25 (oracle) | `SELECT name FROM customers WHERE name LIKE '[a-f]..4,001 characters..'` | two shorter patterns |
| DATALENGTH of a varchar text under a UTF-8 collation, and its CAST to a varchar(n) that can cut it or to a char(n). A constant of ASCII characters translates | R25 | `SELECT DATALENGTH(code COLLATE Latin1_General_100_BIN2_UTF8) AS v FROM customers` | the characters: `SELECT LEN(code COLLATE Latin1_General_100_BIN2_UTF8) AS v FROM customers` |
| JSON_VALUE of a column or of a text that is not constant, and one whose path is not a constant with plain keys | R25 | `SELECT JSON_VALUE(remarks, '$.a') AS v FROM orders` | a column of its own for the value |
| Oracle: JSON_VALUE of a constant whose value is an empty text (Oracle reads '' as NULL) | R25 (oracle) | `SELECT JSON_VALUE('{"a":""}', '$.a') AS v` | the value of the expression |
| A letter as the ESCAPE character of a LIKE pattern that is not a constant | R25 | `SELECT name FROM customers WHERE name LIKE code ESCAPE 'x'` | a character that is no letter, also in the pattern: `SELECT name FROM customers WHERE name LIKE code ESCAPE '!'` |
| FOR XML PATH('') of a money, float or datetime value without a CONVERT, of an aggregate or a window function, and `.value()` with a path other than `.` and `(./text())[1]` or with a type that is not varchar or nvarchar | R31 | `SELECT STUFF((SELECT credit_limit FROM customers FOR XML PATH('')), 1, 1, '') AS v` | a list of the values: `SELECT STUFF((SELECT ',' + CONVERT(varchar(20), credit_limit) FROM customers FOR XML PATH('')), 1, 1, '') AS v` |
| Oracle: a text literal over 4,000 bytes that is not a whole value | R25 (oracle) | `SELECT order_id FROM orders WHERE status = '..4,001 characters..'` | a column or a shorter text |
| Oracle: REVERSE in a query with GROUP BY or an aggregate | R25 (oracle) | `SELECT REVERSE(status) AS v FROM orders GROUP BY status` | `SELECT d.v FROM (SELECT REVERSE(status) AS v FROM orders) d GROUP BY d.v` |
| Oracle: a grouped varchar(max) or nvarchar(max) column that the query reads again outside MIN and MAX, and with `text_rules=False` a text function of such a value in a comparison, GROUP BY, DISTINCT, PARTITION BY, UNION, MIN or MAX | R25 (oracle) | `SELECT remarks, LEN(remarks) AS n FROM orders GROUP BY remarks` | for texts of at most 4,000 characters: `SELECT d.r, LEN(d.r) AS n FROM (SELECT CAST(remarks AS nvarchar(4000)) AS r FROM orders) d GROUP BY d.r` |
| A `$` without a number, before a sign that has no number right after it: the reading of SQL Server was not measured | R25 | `SELECT 2 * $ - 5 AS v` | `SELECT 2 * $-5 AS v` |
| A `~` before a sign whose operand has a `*`, `/` or `%` after it: the order of SQL Server was not measured | R25 | `SELECT ~-1 * 2 AS v` | `SELECT ~(-1) * 2 AS v` |
| An ODBC function `{fn ..}` whose result was not measured equal: CHAR, CONCAT, CONVERT, COS, COT, LTRIM, RTRIM, SPACE, SUBSTRING, NOW, CURDATE, DAYOFWEEK, HOUR and others | R25 | `SELECT {fn LTRIM(' a')} AS v` | `SELECT LTRIM(' a') AS v` |
| Another ODBC date escape than `{d 'yyyy-mm-dd'}` and `{ts 'yyyy-mm-dd hh:mi:ss[.fff]'}` | R25 | `SELECT {ts '2024-01-01'} AS v` | `SELECT {ts '2024-01-01 00:00:00'} AS v` |

### Dates and times

| Form | Code | Example | Write instead |
|---|---|---|---|
| An implicit conversion of a datetimeoffset value that is not a literal: a comparison with a datetime2, date or smalldatetime value that is not a literal, and a COALESCE, ISNULL, CASE or IIF result with such a value | R25 | `SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' > SYSUTCDATETIME()` | `SELECT order_id FROM orders WHERE CAST(order_date AT TIME ZONE 'UTC' AS datetime2) > SYSUTCDATETIME()` |
| A COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF with a datetimeoffset result type and a text, another date or time type or a nested such function among its results | R25 | `SELECT CONVERT(varchar(40), COALESCE(SYSDATETIMEOFFSET(), order_date), 127) AS v FROM orders` | `SELECT CONVERT(varchar(40), COALESCE(SYSDATETIMEOFFSET(), CAST(order_date AS datetimeoffset)), 127) AS v FROM orders` |
| An output column of a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN, MAX or window value of datetimeoffset values, or of a datetimeoffset of a VALUES table | R42 | `SELECT COALESCE(SYSDATETIMEOFFSET(), CAST(order_date AS datetimeoffset)) AS v FROM orders` | the UTC time with Z: `SELECT CONVERT(varchar(40), COALESCE(SYSDATETIMEOFFSET(), CAST(order_date AS datetimeoffset)), 127) AS v FROM orders` |
| PostgreSQL: a read of the local date or time of a datetimeoffset value that passed through COALESCE, ISNULL, CASE, IIF, CHOOSE, NULLIF, MIN, MAX, a window, a derived table, a CTE, a VALUES table or a set operation | R42 (postgres) | `SELECT DATEPART(hour, COALESCE(CAST(NULL AS datetimeoffset(0)), CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)))) AS v` | read the part inside each branch |
| A datetimeoffset that a derived table, a CTE or a scalar subquery shows as text, read by anything but the output, IS NULL and COUNT | R25 | `WITH c AS (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS x) SELECT DATEPART(hour, c.x) AS v FROM c` | read the part inside the derived table |
| A datetimeoffset value of CAST, TODATETIMEOFFSET or AT TIME ZONE that an INSERT reads from a derived table or a CTE, and one in the select list of SELECT INTO | R25 | `SELECT order_id, ordered_at AT TIME ZONE 'UTC' AS v INTO order_times FROM orders` (write) | the value in the select list of the INSERT, or its text: `SELECT order_id, CONVERT(varchar(40), ordered_at AT TIME ZONE 'UTC', 121) AS v INTO order_times FROM orders` (write) |
| A set-operation column with a datetimeoffset value in one branch and a date, datetime2 or typed NULL in another | R25 | `SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS v UNION ALL SELECT ordered_at FROM orders` | convert every branch to datetimeoffset |
| CONVERT of a datetimeoffset value with a style other than 21, 25, 121, 126 and 127 | R42 (postgres), R25 (oracle) | `SELECT CONVERT(varchar(40), SYSDATETIMEOFFSET(), 120) AS v` | with the fraction of the second: `SELECT CONVERT(varchar(40), SYSDATETIMEOFFSET(), 121) AS v` |
| CONVERT of a time value with a style other than 8, 14, 21, 24, 25, 108, 114 and 121 | R25 | `SELECT CONVERT(varchar(20), CAST('13:45' AS time), 100) AS v` | the time as hh:mi:ss: `SELECT CONVERT(varchar(20), CAST('13:45' AS time), 108) AS v` |
| DATENAME(tzoffset) of a datetime2 value or of a text | R25 | `SELECT DATENAME(tzoffset, ordered_at) AS v FROM orders` | `SELECT DATENAME(tzoffset, CAST(ordered_at AS datetimeoffset)) AS v FROM orders` |
| DATETRUNC of a datetimeoffset value | R25 | `SELECT DATETRUNC(day, SYSDATETIMEOFFSET()) AS v` | with the offset of the value: `SELECT TODATETIMEOFFSET(DATETRUNC(day, CAST(SYSDATETIMEOFFSET() AS datetime2)), '+08:00') AS v` |
| TODATETIMEOFFSET of a time value | R25 | `SELECT TODATETIMEOFFSET(CAST('10:00' AS time(0)), '+08:00') AS v` | `SELECT TODATETIMEOFFSET(CAST(CAST('10:00' AS time(0)) AS datetime2(0)), '+08:00') AS v` |
| A date text with a Z and without a time, for another type than datetime | R25 | `SELECT CAST('2024-01-01Z' AS datetime2) AS v` | `SELECT CAST('20240101' AS datetime2) AS v` |
| A date text with a month name in a form that was not measured: a hyphen, a slash or a point beside a year that is not at the end | R25 | `SELECT CAST('2024-Feb-29' AS date) AS v` | `SELECT CAST('2024 Feb 29' AS date) AS v` |
| A numeric date text with a year of one digit, without a style or with a style 1, 3, 4, 5 or 10 | R25 | `SELECT CAST('2/3/4' AS date) AS v` | the date as yyyymmdd: `SELECT CAST('20040203' AS date) AS v` |
| CONVERT of a numeric date text that can have the day first with style 6 to 9, 12 to 14, 107, 108, 113 or 114 | R25 | `SELECT CONVERT(datetime, '02/02/2004', 13) AS v` | the date as yyyymmdd: `SELECT CONVERT(datetime, '20040202', 13) AS v` |
| PARSE and TRY_PARSE to decimal or money of a number text with 28 or more zeros between the point and its first digit | R25 | `SELECT TRY_PARSE('0.00000000000000000000000000001' AS decimal(10,2)) AS v` | `SELECT TRY_PARSE('0.00' AS decimal(10,2)) AS v` |
| DATEPART, DATENAME, YEAR, MONTH, DAY, DATEDIFF, EOMONTH, DATETRUNC and DATEADD of a text value that is not a literal (a varchar variable translates) | R25 | `SELECT YEAR(code) AS v FROM customers` | `SELECT YEAR(CAST(code AS datetime)) AS v FROM customers` |
| PostgreSQL: a window value that CAST, CONVERT, PARSE, ISDATE or an implicit conversion reads as the text of a date or time | R25 (postgres) | `SELECT TRY_CAST(LAG(code) OVER (ORDER BY customer_id) AS date) AS v FROM customers` | `SELECT TRY_CAST(q.p AS date) AS v FROM (SELECT LAG(code) OVER (ORDER BY customer_id) AS p FROM customers) AS q` |
| DATEPART of the hour or a smaller part of a date value that is NULL | R25 | `SELECT DATEPART(hour, CAST(NULL AS date)) AS v` | `SELECT CAST(NULL AS int) AS v` |
| DATEADD of a time value; DATEDIFF of a time value beside another type, or by the day and the larger parts | R41 | `SELECT DATEADD(hour, 1, CAST('23:30' AS time)) AS v` | `SELECT CAST(DATEADD(hour, 1, CAST('23:30' AS datetime2)) AS time) AS v` |
| A datetime value + or - a text that is not a literal, and a smalldatetime value + or - a text | R25 | `SELECT order_date + remarks AS v FROM orders` | `SELECT order_date + CAST(remarks AS datetime) AS v FROM orders` |
| smalldatetime + smalldatetime, and a number - a smalldatetime value | R25 | `SELECT e_sdt + e_sdt AS v FROM w_edge` | `SELECT CAST(e_sdt AS datetime) + CAST(e_sdt AS datetime) AS v FROM w_edge` |
| FORMAT of a time value | R36 | `SELECT FORMAT(CAST('17:35' AS time), N'hh\:mm') AS v` | `SELECT CONVERT(varchar(5), CAST('17:35' AS time), 108) AS v` |
| FORMAT with a date pattern that is no literal and no variable (a column, a function, a sum of texts) | R36 | `SELECT FORMAT(cal_date, LEFT('yyyy-MM-dd', 7)) AS v FROM calendar` | `SELECT FORMAT(cal_date, 'yyyy-MM') AS v FROM calendar` |
| A FORMAT date pattern with a year of five or more letters, or with two parts of one letter side by side | R36 | `SELECT FORMAT(cal_date, 'yyyyy-MM') AS v FROM calendar` | with a year of four digits: `SELECT FORMAT(cal_date, 'yyyy-MM') AS v FROM calendar` |

### Queries

| Form | Code | Example | Write instead |
|---|---|---|---|
| PostgreSQL: an IN, ANY, SOME or ALL subquery with a row limit whose output converts to the compared type, with DISTINCT, an ORDER BY position or an ORDER BY key that names the output alias | R25 (postgres) | `SELECT order_id FROM orders WHERE CAST(order_id AS real) IN (SELECT DISTINCT qty FROM order_lines ORDER BY 1 OFFSET 1 ROWS)` | `SELECT order_id FROM orders WHERE order_id IN (SELECT DISTINCT qty FROM order_lines ORDER BY 1 OFFSET 1 ROWS)` |
| ORDER BY with a row limit after a set operation, under every parent but the statement and INSERT .. SELECT: SQL Server limits the rows of the last branch only | R25 | `SELECT CASE WHEN 9 <> ALL (SELECT 9 UNION SELECT 10 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) THEN 1 END AS v` | to limit the rows of all branches: `SELECT CASE WHEN 9 <> ALL (SELECT TOP 1 v FROM (SELECT 9 AS v UNION SELECT 10) u ORDER BY v) THEN 1 END AS v` |
| Oracle: a subquery that reads a text GROUP BY key of its outer query other than in an equality comparison | R25 (oracle) | `SELECT status, (SELECT status + '!') AS v FROM orders GROUP BY status` | `SELECT d.status, (SELECT d.status + '!') AS v FROM (SELECT status FROM orders GROUP BY status) d` |
| A scalar subquery whose body is a set operation: SQL Server types the value by every branch | R25 | `SELECT (SELECT NULL WHERE 1 = 0 UNION ALL SELECT 7) / 2 AS v` | `SELECT (SELECT MAX(u.v) FROM (SELECT 7 AS v) u) / 2 AS v` |
| A set-operation subquery of IN, ANY, SOME or ALL whose branch output converts to the compared type | R25 | `SELECT CASE WHEN 10 IN (SELECT '10' UNION SELECT '9') THEN 1 END AS v` | `SELECT CASE WHEN 10 IN (SELECT 10 UNION SELECT 9) THEN 1 END AS v` |
| `x IN (SELECT * FROM src)` where the one `*` column converts, or the columns of src are not known | R25 | `SELECT CASE WHEN 10 IN (SELECT * FROM (SELECT '10' AS c) AS t) THEN 1 END AS v` | `SELECT CASE WHEN 10 IN (SELECT t.c FROM (SELECT '10' AS c) AS t) THEN 1 END AS v` |
| A `*` of a source whose output columns the translator cannot read, in a DISTINCT, UNION, EXCEPT, INTERSECT or IN select | R25 | `SELECT city FROM customers UNION SELECT * FROM visits` | the columns in place of the `*` |
| Oracle: an aggregate of outer columns in a subquery, other than in the WHERE of `HAVING EXISTS (..)`, and a text group key of the outer query that a subquery reads outside `=` | R25 (oracle) | `SELECT o.status, (SELECT MAX(o.order_id)) AS b FROM orders o GROUP BY o.status` | `SELECT o.status, MAX(o.order_id) AS b FROM orders o GROUP BY o.status` |
| Oracle: an aggregate beside a subquery in the select list of a query without GROUP BY that reads a column of an outer query (ORA-00937), and such a subquery of a CROSS APPLY that reads a column of a derived table, a CTE or a view (Oracle gives NULL) | R25 (oracle) | `SELECT c.code, x.n, x.m FROM customers c CROSS APPLY (SELECT COUNT(*) AS n, (SELECT MAX(id) FROM m_source) AS m FROM orders o WHERE o.customer_id = c.customer_id) x` | the subquery in the outer query: `SELECT c.code, x.n, (SELECT MAX(id) FROM m_source) AS m FROM customers c CROSS APPLY (SELECT COUNT(*) AS n FROM orders o WHERE o.customer_id = c.customer_id) x` |
| GROUP BY ALL with a WHERE clause (it also shows each group whose rows all fail the WHERE) | R25 | `SELECT status, COUNT(*) AS n FROM orders WHERE order_id > 1 GROUP BY ALL status` | `SELECT status, COUNT(CASE WHEN order_id > 1 THEN 1 END) AS n FROM orders GROUP BY status` |
| PERCENTILE_DISC over a uniqueidentifier value, or over a text with a case-sensitive, a binary or another language's collation | R25 | `SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY city COLLATE Latin1_General_BIN2) OVER () AS v FROM customers` | ROW_NUMBER and COUNT in a derived table |
| LAG and LEAD .. IGNORE NULLS with an offset above 1 or an offset that is no constant, or with the offset 0 and a default (SQL Server does not count the values that are not NULL) | R25 | `SELECT LAG(discount_pct, 0, -1) IGNORE NULLS OVER (ORDER BY order_id) AS v FROM orders` | without the default: `SELECT COALESCE(LAG(discount_pct, 0) IGNORE NULLS OVER (ORDER BY order_id), -1) AS v FROM orders` |
| Oracle: LAG or LEAD of a text of more than 4,000 characters with a varchar(max) or nvarchar(max) default | R25 (oracle) | `SELECT LAG(REPLICATE(code, 5000), 1, CAST('none' AS varchar(max))) OVER (ORDER BY customer_id) AS v FROM customers` | a default that is no max type: `SELECT LAG(REPLICATE(code, 5000), 1, 'none') OVER (ORDER BY customer_id) AS v FROM customers` |
| A moving frame of a float SUM, AVG or variance: on Oracle each frame that does not start at UNBOUNDED PRECEDING, on PostgreSQL a frame that ends at UNBOUNDED FOLLOWING after a moving start | R25 | `SELECT SUM(rating) OVER (ORDER BY product_id ROWS BETWEEN 1 PRECEDING AND UNBOUNDED FOLLOWING) AS v FROM products` | a decimal value |
| Oracle: the same with a frame that ends at the current row | R25 (oracle) | `SELECT SUM(rating) OVER (ORDER BY product_id ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS v FROM products` | a decimal value |
| PostgreSQL: a FULL JOIN whose condition has no equality between the two sides | R25 (postgres) | `SELECT a.id FROM m_source a FULL JOIN m_target b ON a.qty > b.qty` | a LEFT JOIN, with the other rows by UNION ALL |
| A window function in a recursive member that reads more than one row of the level before (SQL Server computes the function for one row at a time) | R25 | `WITH r AS (SELECT id, grp, 1 AS n FROM loc_part UNION ALL SELECT l.id, l.grp, ROW_NUMBER() OVER (ORDER BY l.id) FROM r JOIN loc_part l ON l.grp = r.id) SELECT id FROM r` | the window function outside the CTE |
| Oracle: a recursive reference in a derived table or an APPLY of the recursive member (ORA-32042) | R25 (oracle) | `WITH r AS (SELECT id FROM loc_part UNION ALL SELECT d.id + 1 FROM (SELECT id FROM r) d WHERE d.id < 3) SELECT id FROM r` | `WITH r AS (SELECT id FROM loc_part UNION ALL SELECT r.id + 1 FROM r WHERE r.id < 3) SELECT id FROM r` |
| Oracle: a `*` with a row limit in a derived table, a CTE or a set operation, over sources that share a column name, when the columns are not known | R25 (oracle) | `SELECT x.a FROM (SELECT TOP 3 * FROM visits v JOIN stays s ON s.id = v.id) AS x(a, b)` | the columns in place of the `*`: `SELECT x.a FROM (SELECT TOP 3 v.id, s.id FROM visits v JOIN stays s ON s.id = v.id) AS x(a, b)` |
| Oracle: a derived table with a column list over a `*` of unknown columns that reads an outer column | R29 (oracle) | `SELECT c.customer_id FROM customers c CROSS APPLY (SELECT * FROM visits v WHERE v.id = c.customer_id) AS d(x)` | `SELECT c.customer_id FROM customers c CROSS APPLY (SELECT v.id FROM visits v WHERE v.id = c.customer_id) AS d(x)` |
| A column that the catalogue view of the target does not have, and a `*` over a view with fewer columns than on SQL Server | R32 | `SELECT name, max_length FROM sys.columns` | the columns that the target has: `SELECT name, column_id FROM sys.columns` |
| OBJECT_ID of an object type without a lookup on the target or of a name in another database; DB_ID with an argument | R25 | `SELECT OBJECT_ID('pk_orders', 'PK') AS v` | the name of a table or view: `SELECT OBJECT_ID('orders', 'U') AS v` |

### Writes and DDL

| Form | Code | Example | Write instead |
|---|---|---|---|
| UPDATE or DELETE whose target is a derived table of its FROM | R25 | `UPDATE x SET n = 1 FROM (SELECT n FROM t_kv) x` (write) | `WITH x AS (SELECT n FROM t_kv) UPDATE x SET n = 1` (write) |
| UPDATE or DELETE .. FROM a table without an alias that has the name of the target under another owner, when one of the two names has no owner | R25 (oracle), R19 (postgres) | `UPDATE t_kv SET n = 1 FROM other.t_kv WHERE n = 3` (write) | the owner of both, or an alias for the FROM table |
| PostgreSQL: a MERGE with a BY SOURCE clause and an INSERT clause whose ON has no equality between the target and the source | R25 (postgres) | `MERGE m_target AS t USING m_source AS s ON t.id = s.id OR (t.id IS NULL AND s.id IS NULL) WHEN NOT MATCHED THEN INSERT (id, qty) VALUES (s.id, s.qty) WHEN NOT MATCHED BY SOURCE THEN DELETE;` (write) | an UPDATE, a DELETE and an INSERT |
| Oracle: DEFAULT in a MERGE with more than one matched clause | R25 (oracle) | `MERGE t_def AS t USING m_source AS s ON t.id = s.id WHEN MATCHED AND s.qty > 1 THEN UPDATE SET a = DEFAULT WHEN MATCHED THEN DELETE;` (write) | the value of the default |
| Oracle: NEXT VALUE FOR beside a value of a joined table | R25 (oracle) | `UPDATE t SET qty = NEXT VALUE FOR dbo.sq + s.qty FROM m_target t JOIN m_source s ON s.id = t.id` (write) | two statements |
| An INSERT without a column list into a table with a computed column (a virtual column on Oracle) | R25 | `INSERT INTO prices VALUES (1, 2.5)` (write) | `INSERT INTO prices (price_id, net) VALUES (1, 2.5)` (write) |
| A hint of an INSERT target that changes the result | R25 | `INSERT INTO t_kv WITH (IGNORE_TRIGGERS) (k, v, n) VALUES ('a', 'b', 1)` (write) | no hint; a lock hint translates: `INSERT INTO t_kv WITH (TABLOCK) (k, v, n) VALUES ('a', 'b', 1)` (write) |
| Oracle: DDL, TRUNCATE and SELECT INTO on a linked database | R25 (oracle), R12 (postgres) | `DROP TABLE archive.dbo.visits` (write) | connect to that database |
| Oracle: a DROP of more than one object | R25 (oracle) | `DROP TABLE t_alt, t_trunc` (write) | one statement for each |
| Oracle: a DEFAULT that raises, which SQL Server checks only at an INSERT that uses it | R25 (oracle) | `CREATE TABLE t_new (a int DEFAULT 2147483648)` (write) | a value that the column can hold: `CREATE TABLE t_new (a int DEFAULT 5)` (write) |
| A DEFAULT of a bit column that is another text than a number, 'true' or 'false' | R25 | `CREATE TABLE t_new (a bit DEFAULT 'abc')` (write) | a value that the column can hold: `CREATE TABLE t_new (a bit DEFAULT 1)` (write) |
| A computed column over a real column (real arithmetic) | R25 | `CREATE TABLE t_new (a real, b int, c AS (a * b))` (write) | with a float column: `CREATE TABLE t_new (a float, b int, c AS (a * b))` (write) |
| Oracle: two computed columns with one expression (ORA-54015) | R25 (oracle) | `CREATE TABLE t_new (a int, b int, c AS (a * b), d AS (a * b))` (write) | one column for the two: `CREATE TABLE t_new (a int, b int, c AS (a * b))` (write) |
| A DEFAULT whose translation needs a subquery: RAND() | R25 | `CREATE TABLE t_new (a float DEFAULT RAND())` (write) | the value in the INSERT |
| PostgreSQL: a date DEFAULT of a computed text | R25 (postgres) | `CREATE TABLE t_new (a date DEFAULT LEFT('2024-01-01', 10))` (write) | `CREATE TABLE t_new (a date DEFAULT '2024-01-01')` (write) |
| Oracle: a new column that allows NULL and has a DEFAULT (SQL Server leaves the existing rows NULL) | R25 (oracle) | `ALTER TABLE t_alt ADD a int DEFAULT 5` (write) | to fill the rows: `ALTER TABLE t_alt ADD a int DEFAULT 5 WITH VALUES` (write) |
| Oracle: a text column changed to or from a max type | R25 (oracle) | `ALTER TABLE t_alt ALTER COLUMN v nvarchar(max)` (write) | a new column, and a copy of the values |
| Oracle: IF EXISTS in ALTER TABLE | R25 (oracle) | `ALTER TABLE t_alt DROP COLUMN IF EXISTS v` (write) | when the column exists: `ALTER TABLE t_alt DROP COLUMN v` (write) |
| PostgreSQL: a decimal IDENTITY column | R25 (postgres) | `CREATE TABLE t_new (id numeric(18,0) IDENTITY(1,1))` (write) | `CREATE TABLE t_new (id bigint IDENTITY(1,1))` (write) |
| PostgreSQL: a sequence whose range is over bigint | R25 (postgres) | `CREATE SEQUENCE sq_new AS decimal(38,0) START WITH 1` (write) | `CREATE SEQUENCE sq_new AS bigint START WITH 1` (write) |
| A filegroup other than [PRIMARY] or [default], and a partition scheme | R25 | `CREATE TABLE t_new (a int) ON fg2` (write) | `CREATE TABLE t_new (a int)` (write) |
| IGNORE_DUP_KEY = ON and DROP_EXISTING = ON | R25 | `CREATE UNIQUE INDEX ix_new ON t_kv (v) WITH (IGNORE_DUP_KEY = ON)` (write) | without the option, a second equal key is an error: `CREATE UNIQUE INDEX ix_new ON t_kv (v)` (write) |

## Refused because SQL Server raises

SQL Server raises an error for these forms; the target would run them and give rows. The refusal names the error.

| Form | Code | Example | SQL Server |
|---|---|---|---|
| A text that does not convert beside a date value in IN, BETWEEN or a comparison | R50 | `SELECT order_id FROM orders WHERE 'abc' BETWEEN order_date AND order_date` | Msg 241 |
| A constant that does not convert to the type of its variable, or that is out of its range | R25 | `DECLARE @n int = 'x'; SELECT @n AS v` | Msg 245, 8114 or 8115 |
| An ORDER BY that names one column or one expression twice | R25 | `SELECT TOP 3 order_id AS v FROM orders ORDER BY 1, order_id` | Msg 169 |
| A query ORDER BY key whose constant value raises | R25 | `SELECT order_id FROM orders ORDER BY SQRT(4) / 0` | Msg 8134 |
| ORDER BY of a bare variable, also in WITHIN GROUP | R25 | `DECLARE @a int = 1; SELECT STRING_AGG(name, ',') WITHIN GROUP (ORDER BY @a) AS v FROM customers` | Msg 1008 |
| DATEPART and DATENAME of the hour or a smaller part of a date column | R25 | `SELECT DATEPART(hour, cal_date) AS v FROM calendar` | Msg 9810 |
| A comparison, set operation or sort of text values with two collations | R30 | `SELECT c.customer_id FROM customers c JOIN (SELECT city COLLATE Latin1_General_BIN2 AS v FROM customers) d ON d.v = c.city` | Msg 468 for most of them (write one COLLATE for all) |
| A name that is no collation of SQL Server 2022 | R30 | `SELECT name FROM customers WHERE name = 'x' COLLATE Nonexistent_CI_AS` | Msg 448 |
| An aggregate of a column of an outer query together with another column | R25 | `SELECT (SELECT SUM(o.order_id + c.customer_id) FROM customers c) AS v FROM orders o` | Msg 8124 |
| A column outside the GROUP BY | R25 | `SELECT city FROM customers GROUP BY state` | Msg 8120 |
| DISTINCT, TOP, an outer join, GROUP BY or an aggregate in a recursive member, an aggregate also in a derived table of it | R25 | `WITH r AS (SELECT 1 AS n, 0 AS k UNION ALL SELECT r.n + 1, m.k FROM r CROSS JOIN (SELECT COUNT(*) AS k FROM m_source) AS m WHERE r.n < 3) SELECT n, k FROM r` | Msg 460, 461, 462 or 467 |
| A recursive CTE that counts from a constant past the limit of 100 levels or of its MAXRECURSION hint, in a statement that reads all its rows | R25 | `WITH n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 200) SELECT COUNT(*) AS c FROM n` | Msg 530 |
| An operator that the types do not have | R25 | `SELECT -is_active AS v FROM products` | Msg 8117 |
| COUNT, MAX, MIN, SUM, AVG or a variance of a column that holds only NULL without a type | R25 | `SELECT SUM(v.a) AS s FROM (VALUES (1, NULL), (2, NULL)) v(id, a)` | Msg 8117 |
| A text and an untyped NULL in one `-`, `*`, `/` or `%` | R25 | `SELECT '5' * NULL AS v` | Msg 402 |
| A text + a uniqueidentifier or bit value | R25 | `SELECT name + customer_guid AS v FROM customers` | Msg 402 |
| A date text that no reading makes a date, under the style that the statement names | R50 | `SELECT CONVERT(date, '2024/02/29', 11) AS v` | Msg 241 |
| TODATETIMEOFFSET with an offset text that has blanks, or that is outside -14:00 to +14:00 | R25 | `SELECT TODATETIMEOFFSET(ordered_at, ' +08:00 ') AS v FROM orders` | Msg 9812 |
| A written value whose type cannot become the type of the column | R25 | `INSERT INTO calendar (cal_date) SELECT unit_price FROM products` (write) | Msg 206 |
| A function that SQL Server does not have, or a wrong number of arguments | R25 | `SELECT NVL(city, 'x') AS v FROM customers` | Msg 195 or 174 |
| An ODBC `{ts ..}` escape with a T, or without the seconds | R25 | `SELECT {ts '2024-01-01 10:00'} AS v` | Msg 241 |
| A list of SET options with a value for each | R49 | `SET NOCOUNT ON, ARITHABORT ON; SELECT 1 AS v` | Msg 102 |
| The character U+0000 in the text of the statement | R25 | a string or a name that holds it (write `CHAR(0)` for the value) | Msg 105 |
| `x.*` where x is no table and no alias of the query, also the name of a table that has an alias | R25 | `SELECT orders.* FROM orders AS o` | Msg 107 |
| Two columns of a CREATE TABLE or an ALTER TABLE .. ADD with one name, without case | R25 | `CREATE TABLE t_new (id int, [ID] int)` (write) | Msg 2705 |
| An ORDER BY in a SELECT assignment without FROM | R25 | `DECLARE @a int; SELECT @a = 5 ORDER BY (SELECT 1); SELECT @a AS v` | Msg 156 |
| COUNT, MAX, MIN, SUM, AVG, STDEV, STDEVP, VAR and VARP of a NULL without a type | R25 | `SELECT COUNT(NULL) AS v FROM orders` | Msg 8117 |
| A text start or length of SUBSTRING and STUFF, a text start of CHARINDEX and a text number of digits of ROUND | R25 | `SELECT SUBSTRING(name, code, 2) AS v FROM customers` | Msg 8116 |
| A CTE that is a VALUES list | R25 | `WITH x (a) AS (VALUES (1)) SELECT a FROM x` | Msg 156 |
| A number as argument 1 of CHARINDEX, and as argument 2 or 3 of TRANSLATE | R25 | `SELECT CHARINDEX(5, sku) AS v FROM products` | Msg 8116 |
| STRING_SPLIT with a column list on its alias | R25 | `SELECT t.v FROM STRING_SPLIT('a,b', ',') AS t(v)` | Msg 195 |
| Text that is no T-SQL | R49 | `SELECT city FROM customers LIMIT 5` | Msg 102 or 156 |

## The form of an Oracle PL/SQL block

`Translation.sql` is ready for a driver: python-oracledb (or another driver) runs it as it is. A translation that
needs PL/SQL (for example `DROP TABLE IF EXISTS t` on Oracle) is one block that ends with `END;`, with no line `/`
after it. SQL*Plus and SQLcl need a line that holds only `/` after a PL/SQL block: a caller that sends the text to
one of them adds that line.

## Classes of the corpus

Each accepted difference of the engine corpus has a class (`expect.<target>.known` of `tests/tsql_corpus/*.json`);
a `KNOWN` line of the engine check names it. `tests/test_docs.py` checks that this table names every class of the
corpus and no other.

| Class | Meaning |
|---|---|
| `empty_vs_null` | Oracle stores '' as NULL (W01): the row shows NULL where SQL Server shows '' |
| `oracle_limit` | the same Oracle '' rule where no exact form exists (a comparison with '' also finds the NULL rows) |
| `by_design` | the value belongs to the target session or to the platform (environment values W07, the clock W08, RAND W23, the collation order W25, a character that SQL Server maps with its best-fit table); the rows are not pinned |
| `pg_precision` | PostgreSQL timestamp and time keep 6 fraction digits (W09), also a text read next to such a column |
| `real_as_double` | a client shows an Oracle BINARY_FLOAT or PostgreSQL real value with the digits of its double value |
| `nvarchar_in_varchar` | a Unicode text in a varchar target keeps its letters where SQL Server stores `?` |
| `fail closed` | the PARSE column class: the run-time parse raises for a form that it does not reproduce (LOUD) |
| `fixture` | the Oracle DATE twin of a datetime column of the test fixture keeps no fraction |
| `fixture_limit` | a difference of the test databases (the Oracle '' of a fixture row, the DATE twin), not of the translation |
| `W09` | the 7th fraction digit (W09) |
| `W10` | a text column with AM or PM (W10) |
| `W30` | the assignment that SQL Server stops on (W30) |

## Size limits

A statement that is too deeply nested, or whose translation is too long (more than 204,800 bytes), is refused (R51).
Some short forms reach the length, because their translation names each argument several times:
`SELECT ROUND(ROUND(ROUND(rating, 1), 1), 1) AS v FROM products` is refused, and two levels translate.
The conversion of a text column to a date or time type is long, because the target tests each form that SQL Server
reads. On Oracle a statement holds nine columns `TRY_CAST(code AS datetime)`, and three columns
`EOMONTH(CAST(code AS datetime), 1)`, which reads its date twice to check the range of the result.

The limit of the nesting depends on the Python stack that the caller already uses: about 42 nested function calls
translate from a script, about 29 below 300 frames of the caller and about 20 below 500 frames.
`sys.setrecursionlimit` moves it. The check of the translation time allows 300 ms per statement; two corpus cases with
1,000 branches have their own limits (500 ms and 400 ms, `CASE_LIMITS` of `tools/tsql_perf_lanes.py`).
