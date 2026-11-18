# tsql-translator

把一条 T-SQL（Microsoft SQL Server）语句翻译成 **PostgreSQL 16** 或 **Oracle 19c** 的 SQL。

承诺：翻译后的语句给出**和 SQL Server 相同的结果；做不到时，就明确拒绝**，并给出代码、原因和出错位置。
少数已知例外列在 [docs/known-differences.md](docs/known-differences.md)。

[English](README.md)

## 安装

```bash
pip install .            # 在本仓库的目录里执行；需要 Python 3.10 或更高版本（已在 3.12 上测试）
```

唯一的依赖是 `sqlglot==30.23.0`，版本固定：翻译器继承了 SQLGlot 的 T-SQL、Oracle 和 PostgreSQL 方言与解析器，
换一个 SQLGlot 版本可能改变解析结果。

## 例子

```console
$ echo "SELECT TOP 5 ISNULL(nickname, name) AS who, CONVERT(varchar(10), created_at, 120) AS day
FROM customers ORDER BY customer_id" | python -m tsql_translator --to postgres
warning W19: Column types are unknown: type rules are off for all tables.
SELECT
  COALESCE(nickname, name) AS who,
  SUBSTR(TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI:SS'), 1, 10) AS "day"
FROM customers
ORDER BY
  customer_id NULLS FIRST
LIMIT 5
```

同一条语句用 `--to oracle` 时，结尾是 `FETCH FIRST 5 ROWS ONLY`，别名加双引号（`AS "who"`）。

不能证明结果相同的语句会被拒绝。命令把原因和位置写到 stderr，退出码是 2：

```console
$ printf "SELECT name\nFROM customers\nWHERE PATINDEX(city, name) > 0" | python -m tsql_translator --to postgres
refused R37 at line 3, column 7: PATINDEX needs a literal pattern here. Write the pattern as a string literal.
  WHERE PATINDEX(city, name) > 0
        ^^^^^^^^
```

改用字面量模式 `PATINDEX('%an%', name)` 后，这条语句可以翻译。

## API

```python
from tsql_translator import translate, Refused

try:
    result = translate("SELECT TOP 3 name FROM orders ORDER BY id", "postgres")
    print(result.sql)                                   # 要执行的语句
    for note in result.warnings:                        # Note(code, text, rule)
        print(note.code, note.text)
except Refused as refusal:                              # code, message, line, column, length
    print(refusal.code, refusal.line, refusal.column, refusal.message)
```

`translate(sql, target, *, schema=None, mode="read", profile=None, ...)` 返回 `Translation`（`sql`、`target`、`mode`、
`warnings`、`rules`、`returning`、`schema_state`），或者抛出 `Refused`。参数错误时抛出 `ValueError`。
`mode="write"` 翻译 INSERT、UPDATE、DELETE、MERGE、TRUNCATE、SELECT INTO 和 DDL。schema 文档结构不对时抛出
`ValueError`，消息里写明出错的部分。如果安装的 SQLGlot 版本不对，`translate` 在做任何事之前就抛出
`tsql_translator.tsql.Unavailable`。`Translation.sql` 可以直接交给驱动执行（Oracle 的 PL/SQL 块以 `END;` 结尾；
SQL*Plus 需要在块后面再加一行 `/`）。

翻译器让调用方的设置保持原样。翻译进行的时候，`sqlglot` 日志器对象上有翻译器的一个过滤器和一个 `isEnabledFor`，
它们把正在翻译的线程的 SQLGlot 警告收进 `warnings`（其他线程照常记录日志，用调用方设置的级别）；SQLGlot `Expression` 的 `bfs`、`dfs`、`walk` 和 `find_all`
换成更快的函数，它们给出相同的节点和相同的顺序。最后一个正在进行的翻译结束后，这两项都撤掉，原来的内容恢复（调用方自己设置的 `isEnabledFor` 或遍历函数也恢复）；
SQLGlot 的其他类和设置都不改变。多个线程可以同时翻译。

命令行提供 `translate` 的全部参数：

```text
python -m tsql_translator --to postgres|oracle [--schema FILE] [--mode read|write] [--profile odoo]
       [--no-text-rules] [--nchar-keep] [--charset NAME] [--icu-collations LIST] [--lang LANG] [--company N]
       [FILE | -]
```

`--nchar-keep` 和 `--charset` 描述 Oracle 数据库，`--icu-collations`（逗号分隔；空表示没有）描述 PostgreSQL 数据库，
`--lang` 和 `--company` 用于 Odoo 配置。退出码：0 翻译成功；1 输入错误（参数、文件、schema 文档或 SQLGlot 版本不对；
输出一行 `error:`）；2 拒绝。

## 嵌入到程序中

如果程序自己缓存构建好的 schema，并且需要引擎的完整结果（作为值返回的拒绝，带行号和结束列、第一个关键字、
翻译器文本、耗时），就使用 `tsql_translator.embed`。它还提供选项 `session_utc`（会话以 UTC 运行时的 W08 文本）
和 `enable_provenance()`（对整个进程打开运行时的归属检查）。名称、结果字段和 schema 缓存的用法见
[docs/embedding.md](docs/embedding.md)。

## 可选的 schema

`schema` 是目标数据库的目录文档：表、列、类型和键，一个普通的 dict（[docs/schema.md](docs/schema.md)）。
有了它，规则知道每一列的类型：隐式转换、表达式的结果类型、文本比较规则、写操作改哪些行，都是准确的。
没有它，类型规则关闭（警告 W19），更多语句会被拒绝，所有写操作都会被拒绝（R19），因为无法像 SQL Server
那样确定要改的行。

## 一条语句，以及可以和它一起出现的内容

一次调用翻译一条语句。下面这些内容可以出现在它前面或周围；翻译结果只有这一条语句：

- `GO` 行、分号和注释。`GO` 行只含 `GO`（后面可以有注释）；`GO 2` 被拒绝（R02），`GO` 后面有其他文字也被拒绝（R49）。
  下面各项也可以各占一行，不写 `;`。
- 紧挨在语句前的 `BEGIN TRAN`（或 `BEGIN TRANSACTION`）和紧挨在语句后的 `COMMIT`。放在别的位置、出现第二对、
  `ROLLBACK` 或 `SAVE TRAN` 都会被拒绝（R10）。
- 有 schema 时的 `USE db`：schema 所在的数据库会被去掉；在 Oracle 上，schema 通过数据库链接能到达的数据库，
  会让语句通过这个链接读取。其他名称，或者没有 schema 时的 `USE`，会被拒绝（R12、R25）。
- `DECLARE @v type [= value]` 和 `SET @v = value`：写模式下只能是常量（否则 R06）；读模式下值也可以来自查询，
  `SELECT @v = expr FROM ..` 也可以从查询赋值。翻译时把这些值写进语句里。
- `SET` 选项：`NOCOUNT`、`ARITHABORT`、`LOCK_TIMEOUT`、`TEXTSIZE`、`XACT_ABORT`（读模式）以及 `ANSI_NULLS`、
  `ANSI_PADDING`、`ANSI_WARNINGS`、`ANSI_NULL_DFLT_ON`、`CONCAT_NULL_YIELDS_NULL` 的默认值 `ON` 会被去掉；
  `DATEFORMAT`、`DATEFIRST`、`LANGUAGE`（us_english 或 british）和 `QUOTED_IDENTIFIER` 会改变语句的读法；
  读模式下 `ROWCOUNT n` 限制行数，`STATISTICS` 和其他不改变结果行的选项会被去掉（W29）。其他选项和取值会被拒绝
  （R07、R09、R24）。

第二条语句会被拒绝（R01）。

## 不支持的内容

存储过程、EXEC 和动态 SQL、流程控制（IF、WHILE、TRY/CATCH）、临时表和表变量、游标，以及 ROLLBACK。
每一种都会以一个代码拒绝：[docs/codes.md](docs/codes.md)。和 SQL Server 的已知差异见
[docs/known-differences.md](docs/known-differences.md)。

## 如何验证

以下数字是 2026-11-13 在本仓库上实测的（详情和命令：[docs/testing.md](docs/testing.md)）：

- 单元检查（不需要数据库；0.2.0 版，2026-11-18 重新实测）：在用 `pip install ".[test]"` 新建的虚拟环境里运行
  `python -m pytest`：360 项通过，6 项跳过，约 12 分钟（有一项已知的检查以警告报告；跳过的是需要数据库引擎的生成器）。
- 引擎语料：11,670 条语句（22,971 次翻译）在 SQL Server 2022、Oracle XE 18c 和 PostgreSQL 16 上执行，
  每个目标的结果都和 SQL Server 的结果比较：共 23,350 行结果：22,316 PASS，400 KNOWN（已记录的差异），
  614 SKIP，20 FAIL。其中 10 行 FAIL 是 SQL Server 参考结果里含有录制时的时钟、服务器名或存储过程；
  另外 10 行是 5 个“单词排序”用例（见 [docs/known-differences.md](docs/known-differences.md)）。
- 变量取值的差分模糊测试（新种子 1115）：2,400 个脚本，0 个静默差异（1,193 个相同，1,128 个被拒绝，
  75 个带有已记录的警告，4 个在目标引擎上报错而 SQL Server 返回了行或另一种错误）。

## 和 SQLGlot 的关系

SQLGlot 解析 T-SQL 文本并生成目标 SQL。本包加上让结果相同的规则：SQL Server 的类型、隐式转换、NULL 和
空字符串规则、日期时间规则、文本比较规则、舍入和溢出，以及各种拒绝。它不是 SQLGlot 的一部分，也没有得到
SQLGlot 作者的背书。

## 状态

0.2.0 版，alpha。API（`translate`、`Translation`、`Note`、`Refused`）和嵌入接口（`tsql_translator.embed`）刻意保持很小；
1.0 之前仍可能变化。
变更记录见 [CHANGELOG.md](CHANGELOG.md)。

## 许可证

MIT，见 [LICENSE](LICENSE)。SQLGlot 也是 MIT：[THIRD-PARTY.md](THIRD-PARTY.md)。
