# -- refusals and warnings ---------------------------------------------------------------------------

REFUSALS = {
    "R01": "Only one statement runs per run (DECLARE/SET of constants and GO lines before it are allowed).",
    "R02": "GO with a repeat count is not supported.",
    "R03": "Control flow is not supported: only one query or one write (with DECLARE/SET of constants before it) "
           "runs.",
    "R04": "EXEC, sp_ procedures and dynamic SQL are not supported: there is no stored procedure translation.",
    "R05": "Temporary tables and table variables are not supported: use a CTE or a derived table.",
    "R06": "The value of {var} would come from an undefined row: add TOP 1 .. ORDER BY or an aggregate.",
    "R07": "SET {option} OFF is not supported.",
    "R08": "SET LANGUAGE '{language}' is not supported: names are always English. Only us_english and British are "
           "accepted.",
    "R09": "Write mode runs one statement. Session settings are not supported.",
    "R10": "Write mode commits one statement itself. Remove BEGIN TRAN / COMMIT / ROLLBACK / SAVE TRAN.",
    "R11": "Four-part names are not supported: write database.schema.table.",
    "R12": "PostgreSQL reads only the current database: remove the database name or connect to that database.",
    "R13": "Table {table} exists under several owners ({owners}) and has no synonym: write OWNER.{table}, or "
           "LINK.OWNER.{table}.",
    "R14": "Oracle has no empty binary value (an empty RAW is NULL).",
    "R15": "TOP .. WITH TIES needs ORDER BY.",
    "R16": "UPDATE/DELETE/INSERT/MERGE TOP (n) changes an arbitrary set of n rows on SQL Server. Use a WHERE on the "
           "key, or a CTE with SELECT TOP (n) .. ORDER BY <unique key>.",
    "R17": "The ORDER BY of TOP does not end with a unique key: SQL Server picks arbitrary rows among ties. Add the "
           "key to the ORDER BY.",
    "R18": "The join matches several source rows for one target row. SQL Server picks an arbitrary row. Join on a "
           "unique key or aggregate the source.",
    "R19": "The column types are unknown, so the rows to change cannot be matched as SQL Server matches them. Pass "
           "the schema of the target (its column types), or write the statement in the target SQL.",
    "R20": "Oracle returns only new values, and only from single-row INSERT VALUES, UPDATE and DELETE. Remove OUTPUT "
           "and run a SELECT after the change.",
    "R21": "NEXT VALUE FOR .. OVER (ORDER BY ..) is not supported.",
    "R22": "These need the same session as the INSERT. Use OUTPUT inserted.<id>, or a SELECT after the change.",
    "R23": "@@ variables are not supported. Read the affected row count from the database driver.",
    "R24": "This statement is not supported by the translator.",
    "R25": "This T-SQL construct is not supported by the translator: {detail}.",
    "R26": "This recursive CTE has more than one recursive part. Combine them into one recursive SELECT and run "
           "again.",
    "R27": "This LIKE pattern has an empty [] set or ends with the escape character. Change the pattern.",
    "R28": "Write the PIVOT source as a derived table with an explicit column list.",
    "R29": "List the columns in the APPLY subquery instead of SELECT *.",
    "R30": "This collation has no equivalent on Oracle/PostgreSQL. Remove COLLATE.",
    "R31": "FOR XML is supported only as STUFF((SELECT ',' + col .. FOR XML PATH('')), 1, 1, ''). Use STRING_AGG.",
    "R32": "This SQL Server catalog view is not available. Use INFORMATION_SCHEMA.",
    "R33": "OBJECT_ID needs a literal name, for example OBJECT_ID('dbo.orders').",
    "R34": "CHECKSUM is a SQL Server hash. Compare the columns.",
    "R35": "RAND with a seed cannot give the SQL Server numbers here. Use RAND() without a seed.",
    "R36": "FORMAT with culture '{culture}' is not supported; use FORMAT without a culture, or CONVERT with a style.",
    "R37": "PATINDEX needs a literal pattern here. Write the pattern as a string literal.",
    "R38": "QUOTENAME needs a literal quote character.",
    "R39": "CONVERT style 130/131 (Hijri) is not supported.",
    "R40": "TRY_PARSE/PARSE with culture '{culture}' is not supported; use TRY_CONVERT(type, x, style).",
    "R41": "TIME arithmetic is not supported on Oracle; convert to datetime2 first.",
    "R42": "PostgreSQL does not keep the offset of a datetimeoffset value: this form needs it.",
    "R43": "Operand type clash: datetime2 is incompatible with int. Use DATEADD(day, n, column).",
    "R44": "Column {column} is an Oracle LONG column: it can only be selected, not filtered, sorted, grouped or "
           "passed to a function.",
    "R45": "Column {column} is an Oracle spatial column with no T-SQL type.",
    "R46": "Column {column} is a PostgreSQL jsonb column: a write into it cannot give the SQL Server result.",
    "R47": "TRUNCATE would not reset the identity on Oracle in one statement. Use DELETE, or write it in Oracle SQL.",
    "R48": "Read runs a query only. Switch to Write for INSERT, UPDATE, DELETE, MERGE or DDL.",
    "R49": "T-SQL syntax error: {detail}.",
    "R50": "Conversion failed when converting date and/or time from character string: '{text}'.",
    "R51": "The statement is too deeply nested or its translation is too long.",
}

REFUSAL_VARIANTS = {
    "R04_module": "{verb} {kind} is not supported: stored procedures, functions and triggers have no translation.",
    "R06_aggregate": "SELECT @variable = <aggregate> without GROUP BY has another source that reads a column of the "
                     "row, or a nested query whose columns the schema does not show: SQL Server raises Msg 8120 for a "
                     "column that is not in an aggregate; read that value in its own statement",
    "R06_own_read": "SELECT @a = .. reads {var}, a variable that the same SELECT assigns, over more than one row: SQL "
                    "Server assigns row by row (Microsoft documents the result of this form as undefined); compute "
                    "the value with an aggregate (SUM, COUNT, MAX), or read one row (TOP 1 .. ORDER BY a unique key, "
                    "or a unique-key filter)",
    "R06_ties": "the value of {var} comes from the last row of an order that is not unique, and the SELECT assigns "
                "more than one variable: SQL Server takes every variable from the same row, the target would pick the "
                "row for each variable on its own; order the rows by a unique key",
    "R06_write": "In Write, variables take constants only.",
    "R07_ANSI_NULLS": "SET ANSI_NULLS OFF is not supported: write IS NULL / IS NOT NULL.",
    "R07_CONCAT_NULL_YIELDS_NULL": "SET CONCAT_NULL_YIELDS_NULL OFF is not supported: wrap the operands in ISNULL(x, "
                                   "'').",
    "R13_columns": "Table {table} of the schema has columns whose names differ in case only ({names}). SQL Server "
                   "compares names without case and has no such table: write the statement in the target SQL.",
    "R13_tables": "The schema has tables whose names differ in case only ({names}), and SQL Server compares names "
                  "without case: write the exact name of one of them, and of one only.",
    "R19_ambiguous": "The column name {column} is in more than one table ({tables}), and SQL Server refuses it (Msg "
                     "209). Write the name of the table before it.",
    "R19_column": "The schema has no column {column} in {tables}, so its type is unknown and the rows to change "
                  "cannot be matched as SQL Server matches them. Correct the name, or add the column to the schema "
                  "document.",
    "R19_declared_type": 'Column {column} of {table} has {type}, which has no SQL Server type here, so the rows to '
                         'change cannot be matched as SQL Server matches them. Give the column a "tsql_type" in the '
                         'schema document, or write the statement in the target SQL.',
    "R19_table": "Table {table} is not in the schema, so its column types are unknown and the rows to change cannot "
                 "be matched as SQL Server matches them. Add the table to the schema document, or write the statement "
                 "in the target SQL.",
    "R19_text_rules": "The SQL Server text rules are switched off, so this write cannot be proved to change "
                      "exactly the rows that SQL Server changes. Write it in the target SQL.",
    "R19_type": "The type of {column} is not known here, so the rows to change cannot be matched as SQL Server "
                "matches them. CAST its source to its SQL Server type, or write the statement in the target SQL.",
    "R20_merge": "MERGE .. OUTPUT is not supported.",
    "R20_statement": "Oracle OUTPUT (RETURNING INTO) is not supported for this statement. Remove OUTPUT and run a "
                     "SELECT after the change.",
    "R24_ansi_defaults": "SET ANSI_DEFAULTS sets several options at once (IMPLICIT_TRANSACTIONS among them) and is "
                         "not supported. Set the options one by one.",
    "R24_default_only": "SET {setting} is not supported: only the SQL Server default (ON) is.",
    "R24_module": "{verb} {kind} is not supported: stored procedures, functions and triggers have no translation.",
    "R24_no_run": "SET {option} ON tells SQL Server not to run the statement (or not to commit it), but the "
                  "translation runs and commits it. Remove the SET.",
    "R24_set": "SET {setting} is not supported by the translator.",
    "R24_set_in_write": "SET {setting} is not supported by the translator. Write runs one statement without session "
                        "settings: remove the SET.",
    "R24_statement": "The statement {statement} is not supported by the translator.",
    "R24_textsize": "SET TEXTSIZE {value} is not supported for this result: SQL Server cuts the returned varchar(max), "
                    "nvarchar(max) and varbinary(max) values. Write -1 or 2147483647 (no limit), or CAST each such "
                    "column to a type with a size.",
    "R25_percentile_constant": "Input parameter of {function} function must be a constant.",
    "R25_percentile_range": "Input parameter of percentile function is outside of range [0, 1].",
    "R25_split": "Two statements follow each other on line {line} without ';' between them: end each statement with ;",
    "R29_outer": "List the columns of the derived table {name} instead of SELECT *: its column list needs their names "
                 "on Oracle, because the derived table reads the column {column} of an outer query.",
    "R30_case_order": "This collation has no equivalent on Oracle/PostgreSQL for an order (ORDER BY, <, >, BETWEEN, "
                      "MIN, MAX): case-sensitive collations sort 'a' before 'B'. Use a _BIN2 collation, or remove "
                      "COLLATE.",
    "R30_conflict": "The compared, sorted or merged values have different collations: SQL Server cannot resolve the "
                    "collation conflict (Msg 468). Write one COLLATE for all of them.",
    "R30_language_order": "This collation sorts by the rules of its language, and Oracle/PostgreSQL have no proved "
                          "equivalent for its order (ORDER BY, <, >, BETWEEN, MIN, MAX). Use a Latin1_General or a "
                          "_BIN2 collation, or remove COLLATE.",
    "R30_unknown": "{name} is not the name of a SQL Server 2022 collation (Msg 448). Correct the name, or remove "
                   "COLLATE.",
    "R31_aggregate": "FOR XML PATH('') of an aggregate or a window function is not supported. Compute it in a derived "
                     "table.",
    "R31_browse": "FOR BROWSE is not supported: remove it.",
    "R31_json": "FOR JSON is not supported: read the rows and write the JSON text in the program.",
    "R31_own_text": "FOR XML PATH('') of a {type} value writes the xml text of its type. CONVERT it to varchar.",
    "R31_value": "The value() method of FOR XML PATH('') is supported only with the path '.' or '(./text())[1]' and a "
                 "varchar or nvarchar type with a length or max.",
    "R32_information_schema": "INFORMATION_SCHEMA.{view} is not available here: use INFORMATION_SCHEMA.TABLES, "
                              "COLUMNS, VIEWS or ROUTINES.",
    "R32_information_schema_postgres": "INFORMATION_SCHEMA.{view} is not available here: use "
                                       "INFORMATION_SCHEMA.TABLES, COLUMNS, VIEWS or ROUTINES (on PostgreSQL also "
                                       "KEY_COLUMN_USAGE, TABLE_CONSTRAINTS, REFERENTIAL_CONSTRAINTS or "
                                       "CONSTRAINT_COLUMN_USAGE).",
    "R32_view_column": "The catalogue view {view} has no column {column} on this database. Its columns here are "
                       "{columns}.",
    "R32_view_star": "SELECT * over the catalogue view {view} does not show the columns of SQL Server on this "
                     "database. List the columns; here it has {columns}.",
    "R36_date": "This FORMAT date pattern is not supported: '{pattern}'.",
    "R36_date_literal": "FORMAT needs a literal date pattern here.",
    "R36_pattern": "This FORMAT pattern is not supported. Use N, F, D, C, P, X or a #,##0.00 pattern.",
    "R36_time": "FORMAT of a time value is not supported here. Use CONVERT(varchar(n), x, 108) or style 114.",
    "R41_postgres": "TIME arithmetic is not supported here; convert to datetime2 first.",
    "R42_output": "a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN, MAX or window value of datetimeoffset values, or a "
                  "datetimeoffset of a VALUES table, in an output column is not supported on Oracle: its TIMESTAMP "
                  "WITH TIME ZONE shows no offset, and SQL Server shows the offset of the value. Convert it to a text "
                  "with CONVERT(varchar(40), .., 127), or to datetime2.",
    "R42_read": "A datetimeoffset value that passed through COALESCE, ISNULL, CASE, IIF, CHOOSE, NULLIF, MIN, MAX, a "
                "window, a subquery, a derived table, a CTE, a VALUES table or a set operation has no offset on "
                "PostgreSQL (a timestamptz): its local date and time, its text and the functions that read them "
                "(DATEPART, DATENAME, YEAR, MONTH, DAY, EOMONTH, FORMAT, TODATETIMEOFFSET, CONVERT) would use the "
                "session time zone, not the offset of the value. Read the local parts of each value before it passes "
                "through; a comparison and DATEDIFF of the instants translate.",
    "R42_switchoffset": "SWITCHOFFSET is not supported: the offset of a datetimeoffset value cannot be changed here.",
    "R43_dates": "Operand type clash: {left} and {right} are incompatible in the {operator} operator. Use {function}.",
    "R43_number": "Operand type clash: {type} is incompatible with int. Use DATEADD(day, n, column).",
    "R46_odoo": "Column {column} holds Odoo JSON data: change it in Odoo.",
    "R48_write": "Write runs INSERT, UPDATE, DELETE, MERGE, TRUNCATE, SELECT INTO or DDL. Use Read for a query.",
    "R49_ambiguous": "Ambiguous column name '{column}'.",
    "R49_declared_twice": "The variable name {var} has already been declared. Variable names must be unique within a "
                          "query batch.",
    "R49_parser": "T-SQL syntax error, or a form that the translator does not read: {detail}.",
    "R49_variable": "Must declare the scalar variable {var}.",
    "R49_variable_in_declare": "Must declare the scalar variable {var}. (a DECLARE declares its variables when the "
                               "statement ends)",
    "R50_overflow": "Arithmetic overflow error converting expression to data type {type}.",
    "R50_parse": "Error converting string value '{text}' into data type {type} using culture '{culture}'.",
    "R50_parts": "Cannot construct data type {type}, some of the arguments have values which are not valid.",
    "R50_range": "The conversion of a varchar data type to a {type} data type resulted in an out-of-range value.",
    "R50_smalldatetime": "A .NET Framework error occurred during statement execution: System.InvalidCastException: "
                         "the text '{text}' is outside the smalldatetime range 1900-01-01 .. 2079-06-06 23:59 (SQL "
                         "Server Msg 6521, also in TRY_PARSE).",
    "R50_utc": "Msg 8114: Error converting data type varchar to datetimeoffset (the UTC time of '{text}' is outside "
               "0001-01-01 to 9999-12-31)",
    "R51_variable": "The translation of {what} would have about {size} KB (the limit is {limit} KB): each use of a "
                    "variable copies its value into the statement, and it holds {count} copies of the value of {var}. "
                    "Compute the value in one query, or let fewer variables read other variables.",
}

WARNINGS = {
    "W01": "Oracle stores empty text as NULL. Empty text shows as NULL, and a write of '' stores NULL.",
    "W02": "Text comparisons are case-sensitive and see trailing spaces (SQL Server text rules are off).",
    "W03": "SQL Server text rules: these comparisons cannot use an index (measured 2x to 117x slower on 200,000 "
           "rows); a merged group shows MIN() of its values.",
    "W04": "Hints were removed: {hints}. MAXRECURSION has no equivalent (Oracle stops a cycle with ORA-32044; "
           "PostgreSQL runs until the time-out).",
    "W05": "LIKE and PATINDEX ranges hold the accented letters of Latin-1 as SQL Server does ('[a-f]' matches 'é'); all "
           "other characters follow code-point order.",
    "W06": "'..23:59:59.999' keeps its value; SQL Server datetime rounds it to the next day.",
    "W07": "Metadata functions and INFORMATION_SCHEMA return the target's own names (schema, user, data types, "
           "version).",
    "W08": "GETDATE() reads the database host clock (Oracle SYSTIMESTAMP) / LOCALTIMESTAMP in the session time zone "
           "(PostgreSQL).",
    "W09": "PostgreSQL keeps microseconds: the 7th fraction digit is lost.",
    "W10": "Text with AM/PM, offsets or non-English month names does not convert (NULL or an error).",
    "W11": "ISNUMERIC: currency symbols other than $, vertical tabs, form feeds and no-break spaces are not modelled.",
    "W12": "Company-dependent values of company {company}; NULL where Odoo uses the default value (ir_default).",
    "W13": "Translated values in language {lang}.",
    "W14": "Oracle commits DDL and TRUNCATE at once: this cannot be rolled back.",
    "W15": "Unique keys on this database are case- and space-sensitive: 'A' and 'a' are two keys here (SQL Server "
           "refuses the second).",
    "W16": "LISTAGG output is limited to 4,000 bytes (ORA-01489).",
    "W17": "ORDER BY a CLOB uses its first 4,000 characters.",
    "W19": "Column types are unknown: type rules are off for {tables}.",
    "W20": "A name over 63 bytes is cut by PostgreSQL.",
    "W22": "FOR XML PATH('') keeps the &amp; &lt; &gt; entities, as SQL Server. Use STRING_AGG for plain text.",
    "W23": "RAND() gives one value per query through a scalar subquery; Oracle does not guarantee it.",
    "W24": "CHAR/ASCII above 127 use code page 1252 and can differ.",
    "W25": "MIN/MAX of text: punctuation order can differ from SQL Server.",
    "W26": "The value shows in the session time zone; the instant is correct.",
    "W27": "SQLGlot: {message}",
    "W28": "N'..' holds characters that a database character set of this statement ({charset}) may not store: the N "
           "is kept, but a client that sends the statement text in the database character set can still turn "
           "such a character into '?'. Next to a VARCHAR2 or CHAR value in CASE, COALESCE or UNION, Oracle raises "
           "ORA-12704.",
    "W29": "These SET options were removed: {options}. On SQL Server they change messages, statistics, plans and "
           "limits only, except ANSI_WARNINGS OFF (with ARITHABORT OFF), where a divide by zero or an overflow gives "
           "NULL; here it raises an error.",
    "W30": "{names}: the statement does not read the value, so the target does not compute it. SQL Server computes it "
           "at the assignment and stops there on its error (an overflow, a conversion error, or a subquery with more "
           "than one row); remove the variable, or read it.",
    "W31": "The window order of this write does not end with a unique key: SQL Server numbers tied rows in any order, "
           "so the target can change another one of the tied rows. Add the key to the ORDER BY of the window.",
    "W32": "Oracle does not compare the rows whose key columns are all NULL, so this unique key accepts more than one "
           "of them; SQL Server refuses the second one.",
}

WARNING_VARIANTS = {
    "W01_computed": "Oracle stores empty text as NULL: {column} is not a stored column, so where it is '' on SQL "
                    "Server it is NULL here, and the comparison with '' does not find that row.",
    "W01_untyped": "Oracle stores empty text as NULL: {column} is a column of a table that is not in the schema, so "
                   "where it is '' on SQL Server it is NULL here, and the comparison with '' does not find that row.",
    "W04_recursion": "SQL Server stops a recursive CTE without a MAXRECURSION hint after 100 levels (Msg 530). Oracle "
                     "stops only a cycle (ORA-32044): more levels give rows here.",
    "W04_recursion_postgres": "SQL Server stops a recursive CTE without a MAXRECURSION hint after 100 levels (Msg "
                              "530). PostgreSQL has no limit: more levels give rows here.",
    "W05_column": "A LIKE pattern from a column runs with the target LIKE: [ ] sets are not supported there.",
    "W05_column_blanks": "A LIKE pattern from a column with an ESCAPE character runs with the target LIKE: [ ] sets "
                         "are not supported there. The trailing blanks of a varchar value count there; SQL Server "
                         "ignores them.",
    "W08_postgres": "GETDATE() and the other clock functions read the clock in the time zone of the PostgreSQL "
                    "session (LOCALTIMESTAMP): set the session time zone of the SQL Server host (for example SET TIME "
                    "ZONE 'UTC').",
    "W08_session_utc": "The session runs in UTC, so GETDATE() and the other clock functions read the clock in UTC: "
                       "the times are UTC.",
    "W19_forms": "Column types are unknown: type rules are off for {tables}. The result of these forms can differ from "
                 "SQL Server: {forms}.",
    "W20_quote": "A double quote in an Oracle name is replaced by '.",
    "W25_letters": "Unicode text: SQL Server compares full-width and half-width letters, hiragana and katakana, and "
                   "letters such as N'ß' and N'ss' as equal; the target compares the characters, so other rows can "
                   "match.",
    "W25_order": "Text order (ORDER BY, <, >, BETWEEN, MIN/MAX) follows the code points of the lower-case text here: "
                 "the database has no und-x-icu collation, so accented letters and punctuation can sort differently "
                 "from SQL Server.",
    "W25_ordered_window": "MIN/MAX of text in a window with ORDER BY compares case-sensitively on Oracle (no KEEP "
                          "there).",
    "W25_window": "MIN/MAX of text in a window compares case-sensitively here: the database has no en-US-x-icu "
                  "collation.",
}
