# Changelog

## 0.3.0 (2026-12-29)

### Before you upgrade from 0.2.0

A statement that 0.2.0 translated can now have another result or a refusal. Translate the statements that you stored
again, and read the refusals. The numbers here come from 2,931 statements that ran with both versions on SQL Server
2022, Oracle XE 18c and PostgreSQL 16 ([docs/testing.md](docs/testing.md#results-of-version-030)). They were written to
test suspected faults, so they show which forms change and not how often your statements do.

**The order of a minus sign with `*`, `/` and `%` changes the most values.** SQL Server computes the factors after a
sign before the sign: `10 * -1 / 2` is `10 * -(1 / 2)`. 0.2.0 computed from left to right, on both targets and without
an error or a warning: 66 of 82 statements with such a sign gave another value or no error in 0.2.0, and none in 0.3.0.
A form is concerned when a minus or a plus sign stands right after `*`, `/` or `%`, and another `*`, `/` or `%` comes
after its operand. The operand can be a constant, a column, a variable, a function call, a subquery or an expression in
parentheses. A sign before the first factor (`-qty / 2 * 3`), one factor after the sign (`qty * -1`) and products only
(`2 * -3 * 4`) keep their values. Parentheses around the sign end it: `10 * (-1) / 2` is -5 in both versions.

| Expression | SQL Server and 0.3.0 | 0.2.0 |
|---|---|---|
| `10 * -1 / 2` | 0 | -5 |
| `7 / -2 * 3` | -1 | -9 |
| `17 % -5 * 2` | 7 | 4 |
| `7 / +2 * 3` | 1 | 9 |
| `-100.0 / -100.0 * 10.0` | 0.1 | 10 |
| `10 * (-1) / 2` | -5 | -5 |

Other results that change:

| Form | SQL Server and 0.3.0 | 0.2.0 |
|---|---|---|
| `ISNULL(s, '') <> 'x'`, NOT IN, LIKE, GROUP BY and ORDER BY over a NULL, on Oracle | the row counts as `''` | the row was lost or a group of its own |
| `CAST(200000 AS smallmoney) * 2`, and other sums and products past the range of money, smallmoney, smallint, tinyint or int | an error (Msg 8115) | 400000 |
| `ROUND(2.567, 1, NULL)` | 2.6 | 2.5 |
| `ROUND('2.675', 2)`: a text argument computes in float | 2.67 | 2.68 |
| `ISNULL(SUBSTRING(CAST(NULL AS varchar(10)), 1, 2), 'none')` | no | none |
| `ISNULL(REPLACE(CAST(NULL AS varchar(3)), 'a', 'b'), 'unknown')` | unknown | unk |
| `GREATEST($5, 2) / 3` | 1.6666 | 1 on Oracle, 1.6666666666666667 on PostgreSQL |
| `CAST(0xFF AS int)` | 255 | -1 |
| `CONVERT(varchar(20), unit_price, @s)` with a NULL style | NULL | 15.50 |
| `LEN(CONCAT(REPLICATE('a', 5000), REPLICATE('b', 5000)))` | 8000 | 10000 on PostgreSQL |
| `PATINDEX('%[A-Z]%', N'é')` | 1 | 0 |
| `SELECT 'Total' 'Label'` | the text Total with the name Label | the text TotalLabel |

The sections below give each change.

**Refused now, with a right result before.** These forms had the SQL Server result in 0.2.0, at least for the rows of
the test. Some of them were right by the data only:

- Many signs in one product (`1 * -1 * -1 ..`): each sign opens a pair of parentheses, so about 100 of them reach the
  limit of the nesting (R51); it was about 320.
- A variable whose value compares a text with the dates of a set operation, before a later SET DATEFORMAT (R25,
  PostgreSQL).
- A SELECT assignment with an OFFSET over a UNION of random values (R25, Oracle).
- A letter range of PATINDEX under a `_CI_` collation of another language (`Finnish_Swedish_CI_AS`), and the ORDER BY of
  a set operation whose later branch has a case-sensitive collation (R30).
- PERCENTILE_DISC of a text that has a binary collation in a derived table (R25, PostgreSQL).
- SUM of a float over a moving frame that stands behind a window name (R25, Oracle).
- UPDATE .. FROM a grouped derived table or CTE that gives its key another name, when the join column is not the key
  (R18, PostgreSQL).
- A computed column over a column of the type `[real]` in brackets (`real` without brackets was refused before), and
  IGNORE_DUP_KEY = ON, which was left out without a warning (R25).
- DROP FUNCTION IF EXISTS (R24, PostgreSQL).
- Statements that raise an error on SQL Server and raised one on the target too: the refusal names the error before the
  statement runs (`CAST(('2024-02-30') AS date)`, `ABS('abc')`, `5 % ISNULL(CAST(2 AS float), 2)`, a value for an
  identity column on Oracle).

**Refused now, with another result or an error on the target before.** The largest groups:

- Text that SQL Server rejects: the forms of the list "Text that SQL Server rejects" below.
- Constants that SQL Server compares as equal and the target does not: Unicode texts that differ in width, kana type or
  an expansion, and binary values that differ in 0x00 bytes at the end.
- SET TEXTSIZE with a limit for a max text, and a variable whose value depends on a DATEFIRST, DATEFORMAT or LANGUAGE
  that a later SET changes.
- An order, a letter range or a comparison under the collation of another language, and a letter range under a
  case-sensitive collation.
- An ISNULL whose default can be longer than a first value of unknown length, and a binary argument of text functions
  such as LOWER, RTRIM and, on Oracle, SUBSTRING.
- FORMAT of a time value and FORMAT patterns without a proved result, FOR XML PATH('') of a money, float or date item or
  of an aggregate, FOR JSON, and JSON_VALUE and JSON_QUERY of a value that is not constant.
- GROUP BY ALL with a WHERE clause, a window function in a recursive member that reads several rows of the level before,
  a FULL JOIN without an equality (PostgreSQL), and an aggregate beside a subquery that reads an outer derived table
  (Oracle).
- An untyped NULL in an aggregate, `ALTER TABLE .. ADD a int DEFAULT 5` on Oracle, which fills the existing rows, a
  DEFAULT that needs a subquery (`RAND()`), and ALTER VIEW, CREATE SCHEMA and other DDL that the target got as written.

[docs/known-differences.md](docs/known-differences.md#refused-forms-that-sql-server-runs) has each refused form with the
form to write instead.

### All changes

Changes that a caller can see:

- Python 3.11 or later: Python 3.10 is no longer supported.
- An option is checked in one place for `translate` and `embed.Options`, and a bad value is a `ValueError`: `company` is
  an int above 0 (the text `"2"` was accepted), `lang` holds letters, digits and `_@.-` (an empty `lang` was read as
  `en_US`), the flags are True or False, and `icu_collations` is a list or a tuple of texts.
- A catalogue document holds JSON values only; another value (a `datetime`, a set) is a `ValueError`. It was written as
  text before. A name in `sequences` and `links` is a text: a number as a name is a `ValueError`.
- `tsql_translator.Unavailable` is a public name. `tsql_translator.tsql.Unavailable` stays the same class.
- A `Refused` survives `pickle` and `copy`, so a refusal in a worker process no longer breaks the process pool.
- The command line reads UTF-8, and UTF-16 with a byte order mark, and writes UTF-8 on every system. A file keeps its
  line ends: CR LF in a string literal was read as LF. The usage and error lines name `tsql-translate`.
- The message of R49 is `T-SQL syntax error: ..` without a position: a program that shows only the message must show
  `line` and `column` too. It is `T-SQL syntax error, or a form that the translator does not read: ..` where the parser
  stops without a known cause. The refusals of the @@ variables and of an unfinished string, name or comment have a
  position.
- Valid T-SQL that the parser cannot read is R25 with the name of the form, not a syntax error: WITH XMLNAMESPACES,
  OPENROWSET(BULK ..), WHERE CURRENT OF, `SET @x.modify(..)` and the column properties SPARSE, COLUMN_SET, ROWGUIDCOL,
  FILESTREAM, MASKED and ENCRYPTED. FOR JSON and FOR BROWSE have their own text under R31.
- W31 and W32 are new, and R34, R42 and W05 have corrected texts.
- W19 names the forms of the statement whose result can differ without the column types (`/`, AVG, DISTINCT, GROUP BY,
  ORDER BY ..). A statement that reads no table has no W19 without a schema.
- The `returning` names of an Oracle OUTPUT: an expression without an alias has the name "", and a float value has the
  type BINARY_DOUBLE, also for a DOUBLE PRECISION or REAL column (a NUMBER bind gives 1E-300 as 0).
- A value that a SET option does not take (`SET NOCOUNT 5`, `SET LOCK_TIMEOUT ON`) is refused.
- A write into a PostgreSQL column of the type `money` is R25 when the value can have more than two decimals. PostgreSQL
  rounds it to two, and SQL Server keeps four.
- The logger is `tsql_translator`; an internal error logs its class and its frames, not the text of the error.
- The second and later calls with one catalogue document of 1,000 tables are about three times faster (measured).
- The size of a translation is known before its text is written. A short statement with nested or chained conversions
  whose translation is too long is refused (R51) at once, with little memory; `CAST(CAST(x AS float) AS datetime)`
  nested four times could take all the memory of the computer before.
- The time for a long CASE, COALESCE, `+`, AND or OR chain, and for a statement without a schema, grows with the length
  of the text; it grew with its square.
- A refusal of a conversion names the types as T-SQL writes them (`int`, not `integer`).
- A message names the form that the statement holds (`PARSENAME`, `the operator =`, `ADD CONSTRAINT pk PRIMARY KEY`) and
  no rule, step or table of the translator. A conversion without a measurement says "this conversion has no tested
  translation". [docs/codes.md](docs/codes.md) shows every text of a code, also the texts that depend on the form.
- The internal modules are split by subject ([docs/testing.md](docs/testing.md#the-modules)). A program that imports a
  name from another module than `tsql_translator` and `tsql_translator.embed` can find it in a new module.

Schema:

- A column type without a SQL Server type (a missing type, a spelling error, an alias type, an enum, a domain, `xml`,
  `json` ..) is no longer read as text. Read gives W19 for each use that needs the type, Write refuses it (R19)
  ([docs/schema.md](docs/schema.md#types)). `sysname`, `rowversion`, PostgreSQL `money`, the ANSI names of Oracle and a
  size in `data_type` (`NUMBER(10,2)`) have their types, within the limits of SQL Server (38 digits, 7 digits of a
  fraction, 8000 bytes).
- A PostgreSQL `real` and an Oracle `BINARY_FLOAT` column compares and computes in real: `r = 1.1` found no row on
  PostgreSQL, and SUM added in real.
- Two tables or columns whose names differ in case only are no longer one. The exact spelling selects the table, every
  other reference is refused (R13). DROP and ALTER write the name of the catalogue.
- A PostgreSQL table with a `schema` other than `public` or `dbo` raises `ValueError`. The `db` of a synonym and the
  database of its target are optional.
- CREATE TABLE and DROP TABLE need no schema. R19 names the table or the column that the schema does not hold.
- Oracle: a LONG column is refused (R44) in DISTINCT, subqueries, derived tables and set operations.

Text that SQL Server rejects is refused at its token, with the T-SQL form to write; it ran on the target before:

- A JOIN without ON (a DELETE or an UPDATE with it changed every row), `||`, `::`, `==`, LIMIT, ILIKE, USING, NATURAL
  JOIN, NULLS LAST, IN without parentheses, a ranking function or OFFSET without ORDER BY, `(a, b) IN (..)`, a column
  outside the GROUP BY, CREATE TABLE .. AS SELECT, the old outer join `*=`, a comparison as a select item, a variable
  assignment beside a column, an empty name `[]` or alias `''`, a delimited type name that is not one word, and a string
  in the place of a table or column name.
- A common table expression that holds a statement and not a query (`WITH x AS (DELETE FROM t ..) SELECT ..`):
  PostgreSQL ran the statement, also in Read, and Oracle lost it.
- SUM, AVG, STDEV and VAR of a text, date or uniqueidentifier, `- * / %` of two texts and the minus of a text, NULL as a
  condition, a window frame without an ORDER BY, of a ranking function or with an offset that is no integer literal,
  RANGE with an offset, FOR XML and FOR JSON after a set operation, and a table function without a rule.
- A SELECT without a select list, a type with a size that SQL Server does not have (`decimal(39,10)`, `int(5)`), a CASE,
  IIF, COALESCE or NULLIF of the NULL constant only, and a column beside a ROLLUP, CUBE or GROUPING SETS of others.
- GRANT, DBCC, KILL, OPEN and CREATE PROCEDURE are named in their refusal, in Read and in Write. Write accepts CREATE
  TABLE, VIEW, INDEX and SEQUENCE, CREATE OR ALTER VIEW, ALTER TABLE, and DROP TABLE, VIEW and SEQUENCE.

Refused now, because the target got the form as it was written or the cause was wrong:

- The methods `query`, `value`, `exist`, `nodes` and `modify` of an xml value, each method of an expression, and
  `SET column.WRITE(..)`, another method or a variable in the SET list of an UPDATE (R25).

Batch text and SET statements:

- Two strings side by side are not joined: in a select list the second one is the column alias, and at any other place
  it is a syntax error.
- `1e1-7/2` is `1e1 - 7 / 2`; it was read as `(1e1 - 7) / 2`. A money literal can stand on the line of a `real` type.
- A float constant can have an empty exponent (`1E` and `1E+` are 1), and a `$`, blanks and a signed number are one
  constant (`2 * $ -5` is -10). A character U+0000 in the statement is refused: SQL Server reads the text up to it
  (Msg 105).
- A compound assignment (`+=`) and ADD CONSTRAINT .. DEFAULT keep the other rewrites of their expression: line
  continuation, `"..."` under QUOTED_IDENTIFIER OFF, `real`, DATEPART(w, ..) and table hints.
- `{ts '..'}` and `{d '..'}` are a CAST to datetime: the value is rounded to 1/300 second and its range is checked.
- `SET a, b ON` is read as one SET for each option; `SET a ON, b ON` is a syntax error. SET TEXTSIZE with a limit is
  refused (R24) for a result with a column of a max type, which SQL Server cuts, or of a type that is not known, also as
  an operand of CONCAT: it was removed without a warning. The lock and logging hints of an INSERT target (`INSERT INTO t
  WITH (TABLOCK)`) are removed with W04.
- SET ROWCOUNT limits a SELECT assignment and a query in parentheses.

Variables:

- A variable whose value depends on DATEFORMAT, DATEFIRST or LANGUAGE is refused when a later SET changes it before the
  read. A query in a variable reads the database of its own USE, also when a later USE names another one. USE of the
  home database ends the link. OBJECT_ID, OBJECT_NAME, SCHEMA_NAME, DB_NAME, DB_ID and USER_NAME after USE of another
  database are refused: they read the home database. A table that the catalogue holds in the home database and not in
  the linked one is refused there on Oracle (Msg 208).
- `SELECT @found = 1 FROM t WHERE ..` translates. An aggregate assignment beside a query, a false HAVING, TOP of a
  variable that can be 0 and TOP (0) keep or replace the earlier value as SQL Server does, and so do OFFSET and FETCH:
  the last row that they leave gives the value. An assignment with ROLLUP, CUBE or GROUPING SETS over a pinned key, one
  with DISTINCT and OFFSET, and one with ORDER BY and without FROM, is refused.
- `WITH .. SELECT @a = ..`: the value of the variable keeps the CTEs of its statement, and a table of a later statement
  that has the name of a CTE is the table. A random condition (`WHERE RAND() < 0.5`), WITH TIES without ORDER BY and a
  PERCENT outside 0 to 100 are refused. A text key is pinned only by a text constant: `k = 1` compares as a number.
- PostgreSQL: a sum of tinyint or smallint variables stays an integer, so `(@t + @b) / 2` is an integer division.
- A date value goes into a datetime or smalldatetime variable with the range check of the type (Msg 242).
- W30 also names a datetime or smalldatetime variable that takes a date from one of more rows (SQL Server can stop on
  another row), and the new value of a variable whose old value another variable holds.
- A decimal count of TOP or FETCH in a SELECT assignment is refused (Msg 1060), and so is a random row that UNION or
  DISTINCT merges before an OFFSET. The copies of a variable that make a translation too long stop it early (R51).
- An int or text variable reads a binary literal as a CAST does (`DECLARE @a int = 0xFF` is 255).
- The copy of a date variable has the bounds and the rounding of a CAST. GETDATE(), DATEADD, CONVERT with a style and
  FORMAT go into a variable, and so does a money text with a sign or commas.
- `3000000000 / 7` and `-2147483648 / 3` are numeric. A constant decimal or money overflow is refused.
- `& | ^ ~` accept ISNULL, COALESCE, IIF, NULLIF, ROUND, SIGN, POWER, DATALENGTH, ROW_NUMBER, a column declared integer
  and a binary mask (`@flags & 0x0F`). A chain of `|` does not double on Oracle.

Names:

- A name is found in the query that it stands in, then in the queries around it. One alias in two queries, an ORDER BY
  of a grouped derived table on Oracle, a bracketed column of a MERGE or DELETE source, a column of an APPLY, a VALUES
  table or a PIVOT, and a name that a `*` shows have the spelling of their own definition.
- `x.*` of a name that the query does not have (`SELECT orders.* FROM orders AS o`) and a column that stands two times
  in a CREATE TABLE are refused: SQL Server raises Msg 107 and Msg 2705.
- `SELECT *` beside another item is written as `t.*` for each source on Oracle, which has no bare `*` there.
- Oracle quotes a table alias that is a join word (`left`, `full`): it was read as an outer join, also for a table of a
  linked database without an alias. PostgreSQL quotes a column called `system_user`: it was read as the function.
- A set operation in parentheses keeps the spelling of its column names, and an ORDER BY name that two of its columns
  have is refused (R49).
- OBJECT_ID refuses a name with a server (R11). On Oracle it reads the owner of the table that a synonym names; a
  synonym of a table in a linked database is refused (R25).
- PostgreSQL: OBJECT_NAME of the OBJECT_ID of a procedure or function gives its name.
- A CTE is not visible to the CTEs before it, and `dbo.orders` beside a CTE `orders` reads the table: the target read
  the CTE. Oracle reads the CTE for `OWNER.ORDERS` too, so there the CTE gets another name (`orders_cte`). Two tables of
  one name that the columns tell apart only by the owner or the database are refused until they have an alias.
- A name inside an ORDER BY expression has the type of the source column, not of the select-list alias of that name.
  PostgreSQL: a query that sorts by a bare name writes the alias `"?column?"` for an item without a name, so that the
  name reads the source column.
- A name of the user that a rewrite writes again (the columns of PIVOT and UNPIVOT, a UNION branch with TOP, the anchors
  of a recursive CTE, a percentile window) is one quoted name. `[1+1]`, `[a--b]`, `[user]` or `[upper('x')]` reached the
  SQL as an expression, a comment or a function; a name that a rule would write without its quotes is refused (R25).
- `"` in the name of a column definition, a constraint, an index, a sequence or a function becomes `'` on Oracle (W20),
  and two names that become one are refused.

Types and set operations:

- LAG, LEAD, FIRST_VALUE, LAST_VALUE, PERCENTILE_DISC, GREATEST, LEAST, a PIVOT cell, a number function of a text and a
  smallmoney total have their SQL Server types: `GREATEST(a, b) + c` of tinyint values raises past 255. LEN, DATALENGTH,
  CHARINDEX and PATINDEX of a max text are bigint.
- An item beside a `*` (`SELECT *, AVG(n) OVER () AS a FROM t` in a derived table) has the type of its expression:
  `x.a / 2` was a float division. A comparison of such a text item translates, and a random item keeps one value on
  Oracle, also behind a `*` under the column list of a CTE. A member of a recursive CTE reads the columns that a `*` of
  the anchor shows.
- A NULL column of a CTE, a derived table, EXCEPT, INTERSECT or SELECT .. INTO is an int, or has the type of the other
  branch; a typed NULL of another type family keeps its type.
- An aggregate of a column that holds only NULL without a type (Msg 8117; also COUNT) and `'5' * NULL` (Msg 402) are
  refused; they gave NULL or 0.
- STUFF and REPLICATE with literal numbers have the length of SQL Server, which cuts the default of an ISNULL:
  `ISNULL(REPLICATE(code, 2), 'a long default')`. A default that is too long for a length that is not known is refused.
  A text variable has its declared length there, also when its value is shorter: `ISNULL(STUFF(@list, 1, 1, ''),
  'None')`. On Oracle the default is also cut at a length of more than 4,000 characters.
  The default after a REPLACE keeps its length through STUFF, NULLIF, SUBSTRING, LEFT, RIGHT, MAX, MIN, a window
  function and a scalar subquery: `ISNULL(NULLIF(REPLACE(code, ' ', ''), ''), 'a long default')`.
- STUFF and TRANSLATE are nvarchar when the inserted text is Unicode: DATALENGTH counts two bytes for a character.
  DATALENGTH of a TRANSLATE is refused when its second argument alone is Unicode.
- On Oracle a set operation with an ORDER BY whose first two branches are NULL in a number or date column is sorted
  outside (ORA-00904).
- A text beside a number is read with the number grammar of its type. The values of a char column keep their blanks in a
  set operation on PostgreSQL.
- Refused now (R25): a binary value beside another type family in a set operation, and on PostgreSQL a VALUES or
  set-operation column of only NULL beside a number.

Conversions and numbers:

- A text converted to smallint or bigint keeps its type on PostgreSQL; `CAST(NULL AS t)` has its type for
  uniqueidentifier, binary, nvarchar(max) and real; TRY_CAST reads a constant CAST to varchar; `RAND()` converts to each
  int type that holds its range; an integer literal past int is a decimal through CASE, a derived table and VALUES.
- CONVERT with a NULL value or a NULL style is NULL. A style that is a column is refused where SQL Server does not read
  the style, because the style can be NULL. Refused too: a NULL of image, sql_variant and (Oracle) xml, and a NULL of a
  type that SQL Server does not convert to the target type (Msg 529: int to uniqueidentifier, date to int).
- NTILE is a bigint on PostgreSQL and takes a bigint count there.
- A query without GROUP BY whose only aggregate stands in a NULL result (`MAX(name) + NULL`, `REPLACE(MAX(name), 'a',
  NULL)`, a NULL style) returns one row; it returned one row for each row of its source.
- CONVERT styles 0, 1, 2, 3, 21, 120, 126 and 128 of a money value, and PARSE to real, translate.
- The factors after a minus or a plus sign are computed before the sign, as SQL Server does: `7 / -2 * 3` is `7 / -(2 *
  3)`. Oracle gets `-(-3)` for `- -3` (ORA-00936). The sign of `$-4` is a part of the constant: `10 / $-4 * 2` is `10 /
  (-4) * 2`. `~-1 * 2` is refused.
- A money literal has the type money: `$5 / 2.0` has the scale of SQL Server, and `$2147483647 * 2` leaves the range of
  int on PostgreSQL. One past the money range is refused also as the value of a variable (Msg 151). smallint + bit is a
  smallint and raises past its range, and so does the minus of a smallint variable of -32768. POWER of a bigint has the
  digits of a float from 2^53, on PostgreSQL also with a decimal exponent.
- Each step of a `+` chain has the type of its operands, also with a blank text. A bit has the type of the other operand
  in decimal arithmetic, which gives the scale of a division. AVG of a large int, decimal or money total is exact on
  PostgreSQL.
- `+ - * /` of money and int values raise past money, and of smallmoney and int values past smallmoney, as SQL Server
  does (Msg 8115): `CAST(200000 AS smallmoney) * 2` was 400000. The result of smallmoney with an int is a smallmoney.
- Oracle: an int step inside a GROUP BY key (`GROUP BY ROUND(n + 1, -1)`) has one form in the key and in the select
  list; the statement raised ORA-00979.
- SUM and AVG of money and of decimal(29) and more raise past their type, as SQL Server does (Msg 8115). SUM, COUNT,
  ISNULL and ABS in an int step raise past int on PostgreSQL. CONVERT, STDEV, VAR and SIGN of a float, LOG in a view or
  a DEFAULT, and POWER that underflows (PostgreSQL) raise or give the value of SQL Server.
- SQRT, EXP, LOG, LOG10, the trigonometric functions, SQUARE and a text x of POWER compute in float, also for a text
  argument; SQUARE of an exact number is a float (`SQUARE(0.1) = 0.01` is false).
- DEGREES, RADIANS, COT and `LOG(x, b)` after a division sign, ROUND with a function argument, a bit in IN and in a
  simple CASE, a real in NULLIF and in a simple CASE, and CUME_DIST and PERCENT_RANK as a float on Oracle are correct.
- ROUND with a NULL function argument rounds, as with 0; it truncated. ROUND of a bit takes each function argument.
- A text argument of LEFT, RIGHT, SPACE, REPLICATE, CHAR, NCHAR, CHOOSE, LAG, LEAD and the FROMPARTS functions converts
  to int, and a text argument of ROUND, CEILING, FLOOR, ABS and SIGN and a text exponent of POWER to float. A text start
  or length of SUBSTRING and STUFF, a text start of CHARINDEX and text digits of ROUND are refused (Msg 8116).
  PostgreSQL gets an int for a COUNT or SUM argument of these int parameters.
- Oracle: a text that ends with a line feed is no number (`'5' + CHAR(10)` was 5), a `''` of a CASE, IIF, COALESCE or
  ISNULL converts to a number or a bit as on SQL Server (it was NULL), and a NULL of a max or binary type runs.
- Refused on both targets because SQL Server raises: a CTE that is a VALUES list (Msg 156), and COUNT, MAX, MIN, SUM,
  AVG, STDEV, STDEVP, VAR and VARP of a NULL without a type (Msg 8117).

Text comparison, collation, ORDER BY, grouping and constants:

- Oracle: `ISNULL(x, '')`, `COALESCE(x, '')`, `CONCAT(..)` and a CASE with a `''` result compare as SQL Server does with
  `=`, `<>`, `<`, IN, NOT IN, BETWEEN, LIKE and NOT LIKE, as a key of GROUP BY and ORDER BY, and in UPDATE, DELETE and
  MERGE. A row with NULL was lost. These comparisons no longer give W01.
- A blank constant in parentheses, CAST, TRIM, UPPER or LOWER (`status <> ('')`) is the `''` that it is, also beside
  ANY, SOME and ALL and in `'' IN (a, b)` over columns. NULLIF of a blank constant has the type of its first argument.
- The length of an nvarchar constant counts UTF-16 units, as SQL Server does. A CAST that cuts a character past U+FFFF
  in two halves is refused (R25).
- ORDER BY by a position, an output name or an item of a merged query sorts the value that the query shows, with the
  text rules: also a position of a `*`, a name that a column of the source has too, and an ORDER BY after a query in
  parentheses. `ORDER BY (NEWID())` translates on Oracle.
- `COLLATE`: a column of a derived table, a CTE or a set operation keeps the collation of the output that it reads.
  CHARINDEX, REPLACE, PATINDEX, TRIM, TRANSLATE and STRING_SPLIT compare by the collation of an argument, a subquery of
  IN, ANY and ALL by its explicit COLLATE, and the values of a PIVOT by the collation of the FOR column. The subject and
  the conditions of a CASE, and a number argument of a function, give no collation to the result. Two collations in one
  comparison are refused (R30, Msg 468), and so are an order under a `_CI_` collation of another language, a Turkish or
  Azeri `_CI_` collation, a German phone book collation (`ä` = `ae`) and a name that is no collation (Msg 448).
  PostgreSQL uses the binary collation for `<`, `>`, MIN and MAX of `_BIN` text, and for a range of constants.
- GROUP BY: a key in parentheses or in GROUPING SETS, `DISTINCT` over GROUP BY, a key inside a window function, and a
  key that a subquery reads have the merged value. Oracle refuses an aggregate of outer columns in a subquery other than
  in the WHERE of `HAVING EXISTS (..)`, and a subquery that reads a text key of its outer query other than in an
  equality comparison (R25), with and without the name of the table before the column. An aggregate of an outer column
  together with another column is refused on both targets (R25, Msg 8124). GROUP BY ALL translates without a WHERE
  clause and is refused with one, because SQL Server also shows the empty groups.
- `DISTINCT` with a window function that has WITHIN GROUP, IGNORE NULLS or RESPECT NULLS merges its rows.
- `SELECT *` of a merging query is written out through any number of derived tables, CTEs and joins in parentheses. It
  is refused when the translator cannot read the columns of a source over tables of the schema (R25).
- Oracle: a CLOB column, and LEFT, UPPER, ISNULL and the other text functions of it, compares, sorts, groups and merges
  as text (ORA-00932 before). An IN list of more than 1,000 items is split. A text literal over 4,000 bytes is written
  in parts as a whole value, else refused (R25).
- Binary literals: `0xABC` has the bytes `0A BC`, and `CAST(0xFF AS int)` is 255. Arithmetic with an integer reads the
  literal as that integer, other arithmetic is refused (R25), and so are constants that differ only in 0x00 bytes at the
  end.
- Unicode constants that differ only in width, kana type or an expansion (`N'ß' = N'ss'`) are refused (R25), also in one
  column of constants under DISTINCT, GROUP BY or UNION; against a column they give W25.
- Oracle: `x IS DISTINCT FROM y` of a DATE and a TIMESTAMP compares both as TIMESTAMP.
- APPROX_COUNT_DISTINCT of text counts `'a'` and `'A'` as one value on Oracle too, and ignores trailing blanks. On
  PostgreSQL it counts '' apart from a text of blanks, as SQL Server does.

Text functions, patterns and number formats:

- String `+` on Oracle is NULL when an operand is NULL also for the inner side of an outer join in a group, an UPDATE, a
  DELETE or a MERGE, for the keys of ROLLUP, CUBE and GROUPING SETS, and for an aggregate. On PostgreSQL string `+`,
  CONCAT and CONCAT_WS cut their result at 8,000 (varchar) characters or 4,000 (nvarchar) UTF-16 units, but not when an
  operand is a max text: a varchar(max) variable, a literal over that limit, a column without a length.
- PostgreSQL: a char(n) value keeps its blanks in CHOOSE, QUOTENAME, REPLACE, TRANSLATE, STUFF, PATINDEX, LIKE,
  STRING_SPLIT and a trim with a character set. A typed NULL takes part in the length of a char(n) result of CASE,
  COALESCE, IIF and CHOOSE.
- LIKE: the ESCAPE character has its meaning inside a `[ ]` set; `[a-Z]`, `[A-z]`, `[[:]` and `[\-a]` are valid regular
  expressions on both targets; the trailing blanks of a varchar value count when the pattern is Unicode; a pattern that
  is not a constant has no escape character on PostgreSQL (a backslash was one), and ignores the trailing blanks of a
  varchar value: it is a regular expression there. With an ESCAPE character they count, and W05 says so.
- PATINDEX reads its pattern as LIKE does: `[^a]`, an unclosed `[`, ranges, `'%' + 'abc' + '%'` and a variable. `[^]`
  matches each character. A range of letters holds the accented letters between its ends in LIKE and PATINDEX: `[d-f]`
  matches `é`, `[a-e]` does not, and `[a-z]` matches `ß`; W05 shows for a range that is not all letters. A `[ ]` set
  with more than one hyphen or `]`, or with a range from or to a hyphen, is a valid regular expression. A range of
  letters is refused (R30) under a `_CI_` collation of another language, and in LIKE under a case-sensitive one.
- Oracle: a line feed at the end of a value counts in LIKE and PATINDEX (`'a' + CHAR(10)` matched `[ab]`), and a pattern
  whose regular expression has more than 512 bytes is refused (R25); it raised ORA-12733.
- ISNUMERIC takes a tab or a line feed before a number and not after it, and a line feed alone is 1. After a money
  form (`$5`, `5,`, `- 5`) a tab or a line feed is allowed, before it is not.
- LEN and DATALENGTH of nvarchar text are one operand (`LEN(x) / 2`, `100 / DATALENGTH(x)`); DATALENGTH of a time or
  datetimeoffset value is its SQL Server size, and an unknown or binary type is refused (R25), as is a varchar text
  under a UTF-8 collation, also in a CAST to a varchar(n) that can cut it: SQL Server counts its bytes.
- Oracle: REPLACE that can give more than 4,000 bytes works in a CLOB. LEN of the result is exact, and a longer text
  raises ORA-22835; Oracle left out the replacements that did not fit.
- REPLACE, REVERSE, TRANSLATE, STUFF, CHARINDEX and CONCAT_WS take the SQL Server text of a number, bit, date, time or
  datetimeoffset argument, and STRING_AGG that of a time or datetimeoffset value. A number as argument 1 of CHARINDEX
  and as argument 2 or 3 of TRANSLATE is refused (R25, Msg 8116). CHARINDEX, REPLACE, STUFF, REVERSE,
  ASCII, UNICODE, CONCAT and CONCAT_WS read a binary literal as its text; another binary argument, and an argument type
  without a proved text, are refused (R25).
- CHARINDEX and REPLACE with an empty pattern give NULL for a NULL argument. REPLACE is nvarchar when one argument is.
- FORMAT of a number: a comma at the end of the integer part divides by 1,000; the mask has the digits of the type
  (values of 19 and more digits gave `#`); a value that rounds to 0 has no sign; a pattern with a blank or with a 0
  after a `#` is refused (R36). FORMAT of a float raises an overflow from 1E18 (it gave `#`), and of a constant float it
  has the digits of the value. FORMAT of a text, bit or uniqueidentifier value is refused (R25).
- NCHAR outside 0 to 65,535 is NULL, and NCHAR(high) + NCHAR(low) of a constant surrogate pair is the character.
  UNICODE of a character above U+FFFF is its first UTF-16 unit. Under a collation with supplementary characters (`_SC`,
  version 140) it is the code point, and LEN counts such a character one time.
- DATALENGTH of ntext counts two bytes for a character. On Oracle REPLICATE of a max text with a count over 4,000 is
  refused (R25), and a count that is not a constant raises an error there: Oracle cut the result without an error. With
  a smaller count the result is a CLOB, which holds all copies.
- FOR XML PATH(''): the path and the type of `.value()` are read, a carriage return is `&#x0D;`, the last blank of an
  item of blanks is `&#x20;`, an empty list is NULL on PostgreSQL, and a nested query keeps its ORDER BY there; a money,
  float or date item without a CONVERT and an aggregate are refused (R31). A time item has no zero fraction, and
  another fraction raises an error.
- Oracle: STRING_SPLIT keeps a line feed at the end of the last value.
- STRING_SPLIT keeps the join that is nested on it; a column list on its alias (Msg 195), a separator that is not one
  character and an `enable_ordinal` other than 0 or 1 are refused (R25).
- JSON_VALUE of a constant text with a constant path of plain keys is its text, its whole number or NULL. Every other
  JSON_VALUE and JSON_QUERY is refused on PostgreSQL as on Oracle (R25), and so is an empty text on Oracle.
- PostgreSQL: LEN, LEFT, RIGHT, CONCAT and CONCAT_WS of a translated or company column of Odoo without the Odoo profile
  are refused (R25): they read the JSON object.
- Oracle: REVERSE in a grouped query is refused (R25), a text beside a CLOB result is a CLOB, and the output name of a
  grouped CLOB column keeps its quotes.

Dates and times:

- A date text that SQL Server reads and the parser did not is read in a literal (`29-Feb-24`, `Feb 2024`, `2024 29 Feb`,
  `240229`, a two-digit year under the styles 2 and 11, a numeric date under style 0). In a text column the month forms
  raise; TRY_CAST gave NULL. A numeric date with a year of one digit (`2/3/4`) is refused (R25), as is a numeric date
  that can have the day first under a CONVERT style whose reading was not measured (6 to 9, 12 to 14, 107, 108, 113,
  114); another numeric date under these styles, 100 and 109 is no date, as a two-digit year under the styles 20, 21
  and 23.
- A date text with a `T` and a blank or a tab before it or before its offset (`2024-02-29T13:45:10 Z`) is no
  datetimeoffset, and neither is one with a `z`. A tab after the offset is a blank.
- A date text with a part of a month name (`Sept 3 2024`), a line feed or a carriage return is no date. A tab is a blank
  for date, time, datetime2 and datetimeoffset, and no part of a datetime. The styles 2 and 11 read no four-digit year.
- The fraction of a datetime is that of its 1/300 s tick in DATEDIFF, DATEPART and DATENAME (`.007` has 6 milliseconds
  and 6666 microseconds), and DATEADD(millisecond) adds whole ticks.
- EOMONTH with a NULL offset moves no month. smalldatetime - smalldatetime raises outside the range of smalldatetime.
- CONVERT of a money value between -0.005 and 0 to text is `-0.00`.
- A text + a uniqueidentifier value is refused (R25), as SQL Server does (Msg 402).
- A text next to a date or time value converts to the type of that value also as the subject of a simple CASE and on
  either side of IN, ANY and ALL with a subquery.
- `+` and `-` with a date or time side: a text literal beside a datetime value (`order_date + '1'` added one second on
  PostgreSQL), datetime + datetime and number - datetime are computed as datetime values from 1900-01-01; another text
  is refused (R25), and each pair with a date, datetime2, time or datetimeoffset value is R43.
- A fraction of a day that is added to a datetime is rounded to 1/300 second first. A date text without a time beside a
  smalldatetime value no longer gives W06.
- datetime - datetime is on the 1/300 s grid, and a result outside the years 1753 to 9999 raises. DATEADD of a
  smalldatetime, EOMONTH with an offset and DATETRUNC(week) raise outside the range of their type.
- PostgreSQL: the text of a datetime2(7), time(7) or datetimeoffset(7) constant keeps the 7th digit of its fraction
  (`.1234567`; it was shown as `.1234560`).
- CAST of a datetime to float counts whole ticks of 1/300 s. PostgreSQL rounds a datetime half up into datetime2(0) to
  datetime2(2), also before the year 2000.
- A datetime compared with a datetimeoffset value is read at +00:00, not in the time zone of the session, also in
  BETWEEN; a date or datetime2 bound of such a BETWEEN is refused (R25), as in a comparison. A time with an offset
  (`13:45 +08:00`) is its local time for date, time and datetime2, and a date with an offset and without a time
  (`2024-02-29 +08:00`) does not convert, as on SQL Server. A text with an offset in DATEDIFF counts in UTC: the offset
  was dropped.
- TODATETIMEOFFSET takes a text literal, a style or text in parentheses and a whole number of minutes; that of a date is
  the midnight of the date on PostgreSQL. A text column is read as datetime2. An offset outside -14:00 to +14:00 or with
  blanks and a time are refused. AT TIME ZONE of a date, a time, a text or a number is refused (R25), and each of the
  139 Windows time zone names of the Unicode CLDR data translates ([THIRD-PARTY.md](THIRD-PARTY.md)).
- The FROMPARTS functions check the range of each run-time argument (`TIMEFROMPARTS(25, 30, 0, 0, 0)` with a run-time
  hour gave the text 25:30:00 on Oracle) and of the fraction of TIMEFROMPARTS.
- CONVERT with a style cuts the text of a time value to its type and pads a char type.
- DATEDIFF of datetimeoffset values on PostgreSQL counts in UTC in each session time zone; DATEDIFF(hour) is an int and
  DATEDIFF_BIG a bigint there. DATEPART(tzoffset) of a NULL value is NULL.
- FORMAT of a time value is refused (R36); without a schema `FORMAT(x, 'D5')` is a number format; the .NET escapes of a
  date pattern are read, and its other texts are quoted for Oracle. The pattern can be a variable: the name of the
  variable was read as the pattern (`FORMAT(d, @s)` showed the date and the time). Another pattern that is no literal,
  such as a column, is refused (R36).
- A text written to a datetimeoffset column is the datetimeoffset value, and a wrong text is refused (R50): the target
  read the text with its own rules. INSERT .. SELECT writes a datetimeoffset value and not its shown text; from a
  derived table or a CTE, and into the new table of SELECT INTO, it is refused (R25).
- PostgreSQL: a window value read as the text of a date (`TRY_CAST(LAG(s) OVER (ORDER BY id) AS date)`, ISDATE) is
  refused (R25). The window was computed over one row, so the result was NULL or the value of the same row.
- ISDATE, and a conversion of a constant to datetime, read a time text with a field of three digits or with a Z
  (`013:45`, `13:45Z`); a conversion of a column raises for it (W10).
  ISDATE is 0 from 9999-12-31 23:59:59.999. One column value `0000` no longer stops a TRY_CAST, a
  TRY_CONVERT or an ISDATE on PostgreSQL.
- Forms that translate now: `DATEADD(dd, 0, DATEDIFF(dd, 0, x))` and each other integer value as the date of a date
  function; DATEDIFF of two time values by the hour and the smaller parts; DATENAME(tzoffset); DATETRUNC of a time
  value; CONVERT styles 21, 25 and 121 of a time or datetimeoffset value.

Query structure:

- A FROM source that a rewrite replaces (a VALUES list, a catalogue view, PIVOT, UNPIVOT) keeps the join that is nested
  on it; the join was dropped.
- Named windows: `OVER (w ..)` adds to the definition, a definition can use a later one, IGNORE NULLS and the percentile
  functions read the named window, and a wrong name, a cycle or a part that is there twice is refused.
- PERCENTILE_CONT and PERCENTILE_DISC group and sort text with the SQL Server rules, and translate next to other window
  functions and subqueries. PERCENTILE_DISC of a text gives the text itself in the SQL Server order, and that of a
  uniqueidentifier value is refused. Its row is `P * N` in float, rounded up, as SQL Server computes it: with 0.55 and
  100 rows it is the row 56; Oracle gave the row 55.
- LAG and LEAD .. IGNORE NULLS with the offset 0 give the nearest value from the current row on that is not NULL, as SQL
  Server does. An offset above 1, an offset that is no constant, and the offset 0 with a default are refused.
- PIVOT reads the column types of a CTE, a `*`, a column list and a set operation. A date value is a date literal, in
  the date format of the session. The PIVOT and UNPIVOT clauses of one source run from left to right, each on the result
  of the clause before it. `COUNT(*)` as the aggregate is refused.
- A constant row count that SQL Server rejects (a negative or NULL TOP, a percentage above 100, `FETCH NEXT 0`) is
  refused in each clause, and a run-time count raises. FETCH with a variable or a subquery of 0 gives no row, as on SQL
  Server. A TOP PERCENT in a TOP PERCENT counts the rows that the inner one leaves.
- Recursive CTEs: the anchor and the member have one target type, two types in one column and the member forms that SQL
  Server rejects are refused, also an aggregate in a derived table of the member (Msg 467), and W04 says that the limit
  of 100 levels is gone. A CTE that counts from a constant past its limit is refused (Msg 530). A window function in the
  member after an anchor with TOP (n) PERCENT is refused: the target computes it over all rows of the level before.
- `ISNULL(d, x)` of a CTE or derived column `NULL AS d` has the type and the value of `x`.
- Oracle: a row limit over a select list that holds one name twice runs (it raised ORA-00918), a derived table with a
  column list stays in its place, and an ORDER BY key reads the source column and not the new name.
- Oracle: an aggregate beside a subquery in one select list runs (it raised ORA-00937; a query that reads a column of an
  outer query there is refused), and so do an APPLY without FROM and a CROSS JOIN in a recursive member (ORA-32044).
  The first branch of a UNION with TOP keeps the spelling of its column names.
- PostgreSQL: a FULL JOIN without an equality between the two sides is refused; the server raises an error for it.
- Catalogue views have the SQL Server columns in their order, `schema_id` on Oracle, and NULL for the character length
  of a column that is no text. A column that the target does not have is refused, and so is `*` over a view with fewer
  columns.
- `OBJECT_ID` splits a name with its brackets, writes an unknown name as FROM does, and refuses another database and an
  object type without a lookup. PostgreSQL looks up a procedure and a function (P, FN, IF, TF) too. `DB_ID('x')` is
  refused.

INSERT, UPDATE, DELETE, MERGE and DDL:

- Written values: `CAST(NULL AS t)` takes part in the type of the rows of an INSERT; a text beside a number converts to
  the number type before a bit column (`VALUES ('true'), (1)` raises, as on SQL Server); a text expression converts to a
  bit; a value whose type the translator does not know (a user function) is refused; a uniqueidentifier that Oracle
  holds in RAW(16) is refused where it meets text, and `(NEWID())` into such a column is `SYS_GUID()`; Oracle drops the
  blanks over the length of a text column; a column with the name `[default]` converts as each other column does;
  `(SELECT NULL)` into a number, bit or datetime column runs on PostgreSQL.
- INSERT: a number in parentheses in VALUES has the type of the number; the text of a number column is read as SQL
  Server reads it (a tab is an error, `'$12'` is money, `'1d2'` is float) and is checked against the range of the
  column. An INSERT without a column list into a table with an identity column gets the list. A value for an identity
  column is refused on Oracle too. The refusal names the column that the table does not have, or the Oracle virtual
  column that needs a column list. VALUES with a scalar subquery on another table translates.
- DEFAULT values: PostgreSQL takes each number expression as the DEFAULT of a bit column (`CAST(1 AS bit)`,
  `(CONVERT([bit],(0)))`, `'true'`, a CASE); a DEFAULT whose translation needs a subquery (`RAND()`) and a date DEFAULT
  of a bit column are refused. Oracle refuses a constant DEFAULT whose SQRT, LOG or LOG10 raises.
- UPDATE and DELETE .. FROM: the target binds to the FROM item of the same table, not of the same name; a join nested in
  another join stays in the statement; the proof of one source row reads the position of a GROUP BY or DISTINCT column,
  a source with one row by its form (TOP 1, an aggregate without GROUP BY, VALUES of one row), a text key and the
  PARTITION BY columns of a ROW_NUMBER; DEFAULT and NULL stay in the SET list. On Oracle a SET list that reads only the
  target changes each row one time when the source has several rows (ORA-30926 before).
- UPDATE .. OUTPUT deleted on PostgreSQL gives a bare column of the target inside a subquery its row.
- Writes through a CTE: ORDER BY a position names the column of the CTE; a computed column of the CTE and a sequence
  value can be the new value; W31 says that the order of the numbered rows is not unique. A derived table as the target
  is refused by its cause.
- MERGE: made names never hide a name of the statement; a bare column binds to its side; an Oracle value has the
  character set of its column; a recursive CTE before a MERGE runs on PostgreSQL; a BY SOURCE clause beside an INSERT
  clause with an ON without an equality is refused on PostgreSQL; a join in parentheses can be the source on Oracle, and
  on both targets also with a BY SOURCE clause.
- `SELECT .. INTO`: an empty text column has a type on Oracle, the query can be a set operation, and a bit value that a
  `*` shows is a bit column of the new table.
- CREATE TABLE and ALTER TABLE: `real` after each column name and in brackets; IDENTITY without arguments, with a start
  below 1 and with a negative step (on Oracle it ends at the largest value of its int type); `ADD a int DEFAULT 5`
  leaves the existing rows NULL; WITH VALUES; lists of added and dropped columns; the storage clauses of the usual table
  script (`WITH (PAD_INDEX = OFF, ..) ON [PRIMARY]`, TEXTIMAGE_ON); a CHECK of a column of the same statement; a unique
  key takes NULL one time (NULLS NOT DISTINCT on PostgreSQL; on Oracle a unique index ends with the constant 0 when all
  its columns allow NULL, and a UNIQUE constraint or an index of 32 such columns gives W32); an integer or money
  computed column raises its overflow on Oracle, and two computed columns with one expression are refused there; keys
  and indexes without a null order that the target cannot read; a key, a CHECK and a computed column that name a column
  in another case than its definition (`Limit int, UNIQUE (limit)`).
- Refused, as on SQL Server: a second IDENTITY column (Msg 2744), IDENTITY with NULL (Msg 8147), NULL on a
  PRIMARY KEY column (Msg 8111), an ORDER BY position outside the select list of a CTE that a write names (Msg 108), and
  a storage option with a value that it does not take.
- Refused (R25), because the translation adds a column of that name: `rid_` and `tid_` in a CTE that a write names, and
  `src_`, `act_`, `rid_` and `tid_` in the source of a MERGE. PostgreSQL: NEXT VALUE FOR beside a join that can give a
  target row several source rows is R18.
- CREATE SEQUENCE: NO CACHE, NO CYCLE, NO MINVALUE, NO MAXVALUE and CACHE without a number.

Odoo profile:

- A PIVOT directly over a table with Odoo jsonb columns reads and groups by their values.
- OUTPUT columns, columns of an outer query and columns of a join in parentheses show the value, not the JSON object. A
  `*` shows the Odoo values also when a source is a derived table, an APPLY, a VALUES table or a CTE.
- An INSERT of a NULL into a NOT NULL column fails its constraint, `DEFAULT` stays in an INSERT, and `SET col = DEFAULT`
  is refused. An INSERT .. SELECT with 1,000 branches translates, and so does INSERT .. DEFAULT VALUES.
- UPDATE .. FROM and MERGE read the old value of the target, also when a source has a column of the same name, and a
  column named as a word of PostgreSQL keeps its quotes: PostgreSQL refused both.
- A bit, a number or a number text (`SET price = '12.5'`) is converted to the type of a company-dependent column; it was
  refused.

Documents:

- The README files say what the package promises and what it does not: one statement for each call, the forms that are
  refused, the need for a schema, and a table of the SET options in Read and in Write.
- [docs/known-differences.md](docs/known-differences.md) says what "the same result" compares, which session settings
  the target needs (`NLS_NUMERIC_CHARACTERS` on Oracle) and what can differ without a schema. Each refused form has its
  code, a statement and the form to write instead. The forms that SQL Server rejects have their own table.
- [docs/codes.md](docs/codes.md) lists the functions, statements, clauses and DDL without a translation, and
  [docs/rules.md](docs/rules.md) the rule ids of `Translation.rules` and `Note.rule`. Both are generated.
- [docs/schema.md](docs/schema.md#make-the-document-from-your-database) has a query for each target that makes the
  schema document. No engine ran them yet.

## 0.2.0 (2026-11-18)

The first tagged release.

- `tsql_translator.embed`: the supported surface for a program that embeds the engine with its own cache of built
  schemas: `Context`, `Options`, `translate` (the whole result: `ok`, `sql`, `keyword`, `source_keyword`, `rules`,
  `warnings`, `refusal` with `line` and the end column `col`, `returning`, `schema_state`, `schema_signature`,
  `translator`, `elapsed_ms`), `status`, `write_problem`, `problem`, `VERSION`, `PACKAGE_VERSION`, `AVAILABLE`,
  `Unavailable`, `build_schema`, `schema_signature`, `TsqlSchema` (also the schema of a catalogue that could not be
  built: `schema_state` "failed"), `PROFILES` and `enable_provenance()`: [docs/embedding.md](docs/embedding.md).
  Importing it never fails for a missing or other SQLGlot version.
- `translate(text, context)` of the engine raises `ValueError` for a schema whose `kind` is not the target of the
  context (a schema of the other target, or a catalogue document in place of a built schema), as the public
  `translate` does for a catalogue document of the other target.
- A built schema does not read the catalogue document after the build: for a document with Odoo flags it keeps a
  copy, and the schema without the flags (a translation with `profile=None`) is built from that copy. A program
  that changes its document after the build no longer gets a schema of the changed document under the old
  signature.
- A SQLGlot that is installed but does not load (its import raises an ImportError other than SQLGlot not found) is no
  longer reported as not installed: `problem()` says `sqlglot does not load (<class>: <text>)`.
- `enable_provenance()` turns the run-time provenance on for the process, the same as
  `TSQL_TRANSLATOR_PROVENANCE=1`; a second call changes nothing.
- `Options.session_utc` (default False): on PostgreSQL, W08 says that the session runs in UTC instead of the advice
  to set the session time zone. It changes no SQL.
- The translator text of a result and of `status()` names the package version: `tsql-translator 0.2.0; sqlglot
  30.23.0; schema <12 hex>` (0.1.0 wrote `tsql 1; ..`). `tsql.VERSION` stays "1"; `tsql.PACKAGE_VERSION` is the
  version of the package.
- `tools/tsql_corpus_from_probe.py` no longer copies the synthetic rows of the schemas probe into
  `tests/tsql_fixture/`: no check reads them.

## 0.1.0 (2026-11-12)

0.1.0 was never tagged; 0.2.0 is the first tagged release. The changes below were made up to 2026-11-13 under the
version number 0.1.0.

- `translate(sql, target, ...)` translates one T-SQL statement (with GO lines, DECLARE, SET, USE or BEGIN TRAN ..
  COMMIT around it) to PostgreSQL 16 or Oracle 19c, in Read or Write mode, and returns a `Translation`; a statement
  without a proved equal result raises `Refused` with a code, a message and the position of the token.
- Command line: `python -m tsql_translator --to postgres|oracle [--schema FILE] [FILE | -]` (also installed as
  `tsql-translate`); exit 2 for a refusal.
- An optional schema (catalogue document) of the target gives the column types: [docs/schema.md](docs/schema.md).
- The optional Odoo profile (`profile="odoo"`), off by default: [docs/odoo.md](docs/odoo.md).
- 51 refusal codes and 28 warning codes: [docs/codes.md](docs/codes.md).
- Checks: the unit checks with pytest, and the engine checks of the corpus on SQL Server 2022, Oracle XE 18c and
  PostgreSQL 16 with Docker: [docs/testing.md](docs/testing.md).
- One runtime dependency: `sqlglot==30.23.0`.
- `translate` raises `tsql_translator.tsql.Unavailable` before any other work when another SQLGlot version is
  installed, and `ValueError` (naming the bad part) for a schema document with a wrong structure.
- The translator leaves the logging configuration of the caller and the SQLGlot classes as they are.
- An Oracle `DROP .. IF EXISTS` is a PL/SQL block that a driver runs as it is (no SQL*Plus `/` line); a quoted name
  keeps its spaces.
- A refusal names the line and column of the text as written, also after the edits of the pre-pass.
- The command line gives every argument of `translate` (`--nchar-keep`, `--charset`, `--icu-collations`, `--lang`,
  `--company`); exit 1 for bad input.
- A schema document with a wrong nested value (a `field.ttype` that is not a string, a flag that is not true or
  false, a table without columns) raises `ValueError` that names the bad part, not another exception.
- Refusal positions: right in a later GO batch and for a refused DECLARE value after a joined string line; a
  refusal never names a position in a text that the translator wrote itself (it has no position then).
- GO lines after a statement that ends with `;` end their batches (`DECLARE @x int = 1;`, `GO`, `SELECT ..`, `GO`).
- The column and length of a refusal are found in the batch of the refusal only: a statement that SQLGlot reads
  as a command (`PRINT`, `FETCH`, `CALL`, ..) never takes the text of the next batch, and blanks at the end of a
  batch do not move the position.
- A time measurement of the tests is a warning with the numbers in the default run and a failure only with
  `TSQL_TRANSLATOR_TIMING=1` (`tests/time_limits.py`); `tests/test_linear.py` measures the CPU time of the thread.
- A `real` column of CREATE TABLE is `float(24)` also after a DECLARE (a computed column of real arithmetic is
  refused there as everywhere).
- Threads: a WARNING of another thread never reaches the caller's handlers while translations start and end (the
  level of the `sqlglot` logger never changes), and a translation keeps the provenance mode of its start.
- The pre-pass does linear work for many joined string lines, money literals, `+=` assignments and
  `CAST(.. AS real)`.
- The fast tree walks replace SQLGlot's `Expression` walks only while a translation runs, and the dialect names of
  the translator do not stay in SQLGlot's dialect registry.
- A `GO` line ends a batch only when it holds `GO` alone (a comment may follow it), wherever the line is; `GO 2`
  is refused (R02) and other text after `GO` too (R49). One pass over the text finds the GO lines.
- While translations run, another thread gets the answer of the `isEnabledFor` that was in force before (a
  method of a Logger subclass, or a function on the logger object), also while the last translation ends.
- After the last translation, the logger and the walks of `Expression` are as they were before the first one,
  also when the caller had put its own function there.
- The generators of `tools/` write the data files that the repository holds; `tests/test_generators.py` compares
  them. Comments, docstrings and corpus notes describe the behaviour in plain words.
