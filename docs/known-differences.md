# Known differences from SQL Server

The translator must give the SQL Server 2022 result on Oracle 19c and PostgreSQL 16, or refuse the statement with a
code ([codes.md](codes.md)). This file lists each class where that is not true. The checks measured each class on
SQL Server 2022, Oracle XE 18c and PostgreSQL 16 ([testing.md](testing.md)). There are three kinds:

- **known difference**: the target result differs from the SQL Server result. **LOUD**: the target raises an error
  where SQL Server gives a value (you see it; you never get a wrong value silently).
- **guarded**: the translation runs with a warning, or with a run-time check that raises where SQL Server raises.
- **refused**: the translator refuses a form that SQL Server runs. You get a code and a position, never a wrong
  value.

## Assumptions about the target session

- **Clock and time zone.** `GETDATE()`, `SYSDATETIME()` and the other clock functions read the clock of the target
  session: Oracle `SYSTIMESTAMP` of the database host, PostgreSQL `LOCALTIMESTAMP` in the session time zone (W08).
  For the SQL Server value, run the PostgreSQL session in the time zone of the SQL Server host (for example
  `SET TIME ZONE 'UTC'`).
- **Environment values.** `OBJECT_ID`, `DB_ID`, `DB_NAME`, `SCHEMA_NAME`, `HOST_NAME`, the login names,
  `@@VERSION` and `@@SERVERNAME` give the value of the target session (W07).
- **Text rules.** By default text comparisons follow the SQL Server rules (case-insensitive, trailing blanks
  ignored); the translation can then not use an index (W03). With `text_rules=False` in Read the comparisons
  are those of the target (W02).

## Known differences

| Class | Example (SQL Server / Oracle / PostgreSQL) |
|---|---|
| The last bit of COS, TAN, ATAN, ASIN, ACOS and COT on both targets, and of LOG10 on PostgreSQL (the maths library of the platform) | `SELECT COS(-1.0)`: 0.5403023058681397 / 0.5403023058681398 / 0.5403023058681398 |
| The order of a float sum: STDEV and VAR of a hash aggregate, and SUM, AVG and the variances inside a partition or a whole-partition frame | the last digits of `STDEV(rating)` |
| Oracle stores '' as NULL (W01): LEFT, RIGHT, REPLICATE and SPACE of a count of 0 (also a bit 0); LEN, ISNULL and CHARINDEX of a text column; SUBSTRING, LEFT, RIGHT, REPLICATE and STUFF of a max type that give '' | `SELECT LEFT(sku, 0)`: '' / NULL / '' |
| A datetime column whose Oracle table has the type DATE keeps no fraction of a second | 2024-02-02 23:59:59.997 / 2024-02-02 23:59:59 |
| W06: a text compared with a datetime or smalldatetime value keeps its literal value; SQL Server rounds the text into the type (a design choice; the subject of an IN list follows it) | `DECLARE @d datetime = '2024-01-31 13:45:10'; ... WHERE @d = '2024-01-31 13:45:10.001'`: true / false / false |
| W09: PostgreSQL timestamp and time keep 6 fraction digits, so a 7th digit is lost (also a datetime converted to datetime2(7) or time(7), and a datetimeoffset(7) value in CONVERT style 126 and 127, DATEPART(nanosecond) and a comparison) | `DECLARE @t time(0) = '13:45:10'; ... WHERE @t = '13:45:10.0000004'`: false / false / true |
| Unicode text with a hyphen or an apostrophe in a comparison or an ORDER BY: SQL Server compares nvarchar text with word sort, which ignores `-` and `'`; both targets compare every character. No warning yet: five corpus cases fail on both targets (`query/class_ws_*`) | `N'co-op' < N'coop'`: false / true / true; `ORDER BY n` of coop, co-op: coop, co-op / co-op, coop / co-op, coop |
| The display scale of an exact number: the value is equal, the digits after the point differ | a money literal 1.5 is 1.5000 on SQL Server and 1.50 on PostgreSQL; a decimal or money variable 5 is 5.0000 on SQL Server and 5 on Oracle |
| A decimal chain whose middle step overflows its type while a later step brings the value back | `CAST(9.5 AS decimal(38,37)) + CAST(0.5 AS decimal(38,37)) - CAST(1 AS decimal(38,37))`: Msg 8115 / 9 / 9 |
| LEAD with a bigint offset past the int range on Oracle | `LEAD(id, @b, -7)` with `@b bigint = 9223372036854775807` |
| LOUD: PostgreSQL CHAR(n) of a column that is 0 on one row (a PostgreSQL text holds no NUL; `CHAR(0)` of a constant is refused, R25) | SQL Server gives the NUL character; PostgreSQL raises "null character not permitted" |
| LOUD: Oracle ROUND(x, -d) with d over 108 of a run-time x near the NUMBER range | `ROUND(x, -308)` of 5E307: 1E308 on SQL Server, ORA-01426 on Oracle |
| LOUD: PARTITION BY a constant whose conversion fails | `PARTITION BY CAST('a' AS int)`: one partition / ORA-01722 / invalid input syntax |
| LOUD: TRY_CAST of a text with two time-zone offsets to date, datetime2(7) or time(7) | `TRY_CAST(CAST('2024-02-29 13:45:10 +08:00 +00:00' AS varchar(40)) AS date)`: NULL / ORA-01722 / invalid input syntax |
| The text of an error: where SQL Server raises a compile error, the target raises its own error | `10 IN (SELECT a, b FROM (SELECT 10 AS a, 1 AS b) AS t UNION SELECT 9, 2)`: Msg 116 / ORA-00913 / subquery has too many columns |
| A derived-table or CTE column that holds the shown text of a datetimeoffset value, sorted by a position or by an alias: both targets sort the text, SQL Server sorts the instant. `ORDER BY v`, `ORDER BY c.v`, a window ORDER BY and the ORDER BY of the set operation itself are refused (R25) | `WITH c AS (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS v UNION ALL SELECT CAST('2024-01-01 00:00:00 +00:00' AS datetimeoffset(0))) SELECT TOP 1 v FROM c ORDER BY 1`: 2024-01-01 01:00:00 +08:00 / 2024-01-01 00:00:00 +00:00 / 2024-01-01 00:00:00 +00:00 |
| `ISNULL` of a scalar subquery that selects an untyped NULL: SQL Server types the subquery as int and converts the second argument to int; both targets keep the text. `COALESCE((SELECT NULL), ..)` is refused (R25); `ISNULL(NULL, ..)` and a typed NULL translate as SQL Server | `SELECT ISNULL((SELECT NULL), '0007')`: 7 / '0007' / '0007' |
| A client shows an Oracle BINARY_FLOAT value (a real variable or real arithmetic) with the digits of its double value; SQL Server shows the shortest text of the real value. The value is equal | `DECLARE @r real = 1.1; SELECT @r`: 1.1 / 1.100000023841858 / 1.1 |
| `x AT TIME ZONE 'zone'` uses the time-zone rules of the target (IANA); SQL Server uses the Windows rules. They differ for a repeated local time at the end of daylight saving time, a local time before the current rule of a zone, a local time that does not exist (Oracle raises ORA-01878) and a UTC time before the year 1. A time in the current rule of a zone without daylight saving time is equal | `'1981-06-01 12:00:00'` at `'Singapore Standard Time'`: +08:00 / +07:30 / +07:30 |
| A Unicode text written into a varchar variable: SQL Server stores `?` for each character outside its code page; both targets keep the letters (`nvarchar_in_varchar`) | `DECLARE @n varchar(100) = (SELECT name FROM products WHERE product_id = 11); SELECT @n`: `Side Mirror ???` / `Side Mirror 后视镜` / `Side Mirror 后视镜` |
| LOUD: PARSE and TRY_PARSE of a text column: the run-time parse raises a conversion error for a text form that it does not reproduce, where SQL Server gives a value (`fail closed`) | `TRY_PARSE(s AS date)` of the column text `'3/2/24'`: 2024-03-02 / a conversion error / a conversion error |
| W30: SQL Server stops on the error of an assignment that the statement does not read; the translation reads only what the statement reads, and shows W30 | `DECLARE @a int, @b tinyint; SELECT @a = product_id, @b = qty_on_hand FROM products WHERE product_id = 12; SELECT @a AS a ..`: Msg 220 (tinyint overflow) / 12 / 12 |
| W10: a text column with AM or PM does not convert on the targets, where SQL Server reads it | `TRY_CAST(s AS datetime)` of the column text `'2024-02-10 09:30:00:12 PM'`: 2024-02-10 21:30:00.013 / NULL / NULL |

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

| Form | Code | Example (and what to write instead) |
|---|---|---|
| An IN, ANY, SOME or ALL subquery with a row limit whose output converts to the compared type, with DISTINCT, an ORDER BY position or an ORDER BY key that names the output alias | R25 | `CAST(16777216 AS real) = ANY (SELECT DISTINCT n FROM t ORDER BY 1 OFFSET 1 ROWS)` on PostgreSQL |
| ORDER BY with a row limit after a set operation, under every parent but the statement and INSERT .. SELECT | R25 | `9 <> ALL (SELECT 9 UNION SELECT 10 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY)` |
| A scalar subquery whose body is a set operation: SQL Server types the value by every branch | R25 | `SELECT (SELECT NULL WHERE 1 = 0 UNION ALL SELECT 7) / 2 AS v` (write the value as one SELECT) |
| An ORDER BY that names one column twice (SQL Server raises Msg 169); also a constant item named twice, which SQL Server runs | R25 | `SELECT TOP 3 order_id AS v FROM orders ORDER BY 1, order_id` |
| A set-operation subquery of IN, ANY, SOME or ALL whose branch output converts to the compared type | R25 | `10 IN (SELECT '10' UNION SELECT '9')` |
| `x IN (SELECT * FROM src)` where the one `*` column converts, or the columns of src are not known | R25 | `10 IN (SELECT * FROM (SELECT '10' AS c) AS t)` (name the column) |
| A text subject of IN or BETWEEN, or a text compared with a datetimeoffset value, that SQL Server cannot convert (Msg 241 or 8114) | R50 | correct refusals |
| A money literal on the line of a real variable | R25 | `DECLARE @r real = $10;` (write the literal on another line) |
| The conversion table: Oracle decimal to real; float, decimal and money into an Oracle DATE column; Oracle real into bit; a pair without measured cells | R25 | `CAST(unit_price AS real)` on Oracle |
| A varchar literal with characters outside code page 1252 | R25 | `'后视镜'` (write N'..') |
| ODBC escapes of CHAR, CONCAT of a literal, COT of a column, LTRIM, RTRIM, SPACE and SUBSTRING | R25 | `{fn LTRIM(' a')}` |
| A window or query ORDER BY key whose constant fold raises | R25 | `ORDER BY SQRT(4) / 0` |
| ISDATE of a decimal, money, float or bit value; FORMAT of a float; DATETIMEOFFSETFROMPARTS; STRING_AGG .. WITHIN GROUP (ORDER BY @a); Oracle STDEV and VAR with DISTINCT; a nested ROUND over the size limit (R51); STR over 63 | R25, R51 | `SELECT ISDATE(1.5)` |
| Oracle moving frames of a float SUM, AVG or variance | R25 | `SUM(rating) OVER (ORDER BY id ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)` on Oracle |
| A DEFAULT that SQL Server checks only at an INSERT that uses it (Oracle), a bit DEFAULT of a text (PostgreSQL), a DEFAULT of a column without a known type | R25, R19 | `CREATE TABLE t (a int DEFAULT 2147483648)` on Oracle |
| An implicit conversion of a datetimeoffset value that is not a literal: a comparison with a datetime2, date or smalldatetime value that is not a literal, and a COALESCE, ISNULL, CASE or IIF result with such a value | R25 | `order_date AT TIME ZONE 'UTC' > SYSUTCDATETIME()` (CAST one side to the type of the other) |
| A COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF with a datetimeoffset result type and a text, another date or time type or a nested such function among its results | R25 | convert each result to datetimeoffset(n) with CAST first |
| PostgreSQL: a read of the local date or time of a datetimeoffset value that passed through COALESCE, ISNULL, CASE, IIF, CHOOSE, NULLIF, MIN, MAX, a window, a derived table, a CTE, a VALUES table or a set operation | R42 | `DATEPART(hour, COALESCE(CAST(NULL AS datetimeoffset(0)), CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0))))` |
| A datetimeoffset that a derived table, a CTE or a scalar subquery shows as text, read by anything but the output, IS NULL and COUNT | R25 | `WITH c AS (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS x) SELECT DATEPART(hour, c.x) AS v FROM c` |
| A set-operation column with a datetimeoffset value in one branch and a date, datetime2 or typed NULL in another | R25 | convert every branch to datetimeoffset |
| An output column of a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN, MAX or window value of datetimeoffset values, or of a datetimeoffset of a VALUES table | R42 | show it with `CONVERT(varchar(40), .., 126)` |
| DATETRUNC of a datetimeoffset value | R25 | truncate the value converted to datetime2, then TODATETIMEOFFSET |
| DATEPART, DATENAME, YEAR, MONTH, DAY, DATEDIFF, EOMONTH, DATETRUNC and DATEADD of a text value that is not a literal | R25 | convert the text with CAST first (a literal and a varchar variable translate) |
| DATEPART and DATENAME of hour, minute, second or a fraction of a date value (SQL Server raises Msg 9810, or gives NULL for NULL) | R25 | `DATEPART(hour, CAST(NULL AS date))` |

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

A statement that is too deeply nested, or whose translation is too long, is refused (R51). The check of the
translation time allows 300 ms per statement; two corpus cases with 1,000 branches have their own limits (500 ms and
400 ms, `CASE_LIMITS` of `tools/tsql_perf_lanes.py`).
