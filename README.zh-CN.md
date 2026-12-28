# tsql-translator

把一条 T-SQL（Microsoft SQL Server）语句翻译成 **PostgreSQL 16** 或 **Oracle 19c** 的 SQL。

目标：翻译后的语句给出**和 SQL Server 2022 相同的结果；做不到时，就明确拒绝**，并给出代码、原因和出错位置。

这是 **alpha 阶段的软件**。请先看这些限制：

- 一次调用只翻译**一条语句**，不翻译脚本或存储过程
  （[可以和它一起出现的内容](#一条语句以及可以和它一起出现的内容)）。
- 很多写法会被**拒绝**，包括正确的 T-SQL（[不支持的内容](#不支持的内容)）。被拒绝的语句需要自己手工改写。
- 只有带 [schema](#可选的-schema) 的调用才符合这个目标：列的类型决定结果。没有 schema 时，
  int 列的 `SELECT order_id / 2 FROM orders` 在 3 上，Oracle 给出 1.5，SQL Server 给出 1。
- 仍有一些结果不同。[docs/known-differences.md](docs/known-differences.md) 列出我们知道的差异，并说明“相同的结果”
  比较哪些内容。没有人测试过的写法可能有清单以外的差异：使用之前，请用自己的数据测试每一条翻译。

[English](README.md)

## 安装

```bash
pip install .            # 在本仓库的目录里执行；需要 Python 3.11 或更高版本
pip install "git+https://github.com/jhchong0405/tsql-translator.git"    # 不需要克隆仓库
```

本包没有发布到 PyPI。

唯一的依赖是 `sqlglot==30.23.0`，版本固定：翻译器继承了 SQLGlot 的 T-SQL、Oracle 和 PostgreSQL 方言与解析器，
换一个 SQLGlot 版本可能改变解析结果。

## 例子

安装后的命令是 `tsql-translate`；`python -m tsql_translator` 是同一个命令。

```console
$ echo "SELECT TOP 5 ISNULL(nickname, name) AS who, CONVERT(varchar(10), created_at, 120) AS day
FROM customers ORDER BY customer_id" | tsql-translate --to postgres
warning W19: Column types are unknown: type rules are off for all tables. The result of these forms can differ from SQL Server: ORDER BY.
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
$ printf "SELECT name\nFROM customers\nWHERE PATINDEX(city, name) > 0" | tsql-translate --to postgres
refused R37 at line 3, column 7: PATINDEX needs a literal pattern here. Write the pattern as a string literal.
  WHERE PATINDEX(city, name) > 0
        ^^^^^^^^
```

改用字面量模式 `PATINDEX('%an%', name)` 后，这条语句可以翻译。

写操作需要 schema，也就是一个写明目标表的 JSON 文件。[docs/schema.md](docs/schema.md) 有从数据库生成它的查询：

```console
$ cat > shop.json <<'JSON'
{"kind": "postgres", "tables": [{"name": "orders",
  "keys": [{"type": "P", "columns": ["order_id"]}],
  "columns": [{"name": "order_id", "type": "integer", "not_null": true}, {"name": "note", "type": "varchar(10)"}]}]}
JSON
echo "UPDATE orders SET note = ISNULL(note, 'x') WHERE order_id = '3'" | tsql-translate --to postgres --mode write --schema shop.json
UPDATE orders SET note = COALESCE(note, 'x')
WHERE
  order_id = 3
```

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
`warnings`、`rules`、`returning`、`schema_state`），或者抛出 `Refused`。代码见 [docs/codes.md](docs/codes.md)，
`rules` 和 `Note.rule` 的编号见 [docs/rules.md](docs/rules.md)。参数错误时抛出 `ValueError`
（`company` 是大于 0 的 int，`lang` 只含字母、数字和 `_@.-`，开关是 True 或 False）。
`mode="write"` 翻译 INSERT、UPDATE、DELETE、MERGE、TRUNCATE、SELECT INTO 和这些 DDL：CREATE TABLE、VIEW、INDEX、SEQUENCE，CREATE OR
ALTER VIEW，ALTER TABLE，DROP TABLE、VIEW、SEQUENCE。schema 文档结构不对时抛出
`ValueError`，消息里写明出错的部分。如果安装的 SQLGlot 版本不对，`translate` 在做任何事之前就抛出
`tsql_translator.Unavailable`。`Translation.sql` 可以直接交给驱动执行（Oracle 的 PL/SQL 块以 `END;` 结尾；
SQL*Plus 需要在块后面再加一行 `/`）。

翻译器让调用方的设置保持原样。翻译进行的时候，`sqlglot` 日志器对象上有翻译器的一个过滤器和一个 `isEnabledFor`，
它们把正在翻译的线程的 SQLGlot 警告收进 `warnings`（其他线程照常记录日志，用调用方设置的级别）；SQLGlot `Expression` 的 `bfs`、`dfs`、`walk` 和 `find_all`
换成更快的函数，它们给出相同的节点和相同的顺序。最后一个正在进行的翻译结束后，这两项都撤掉，原来的内容恢复（调用方自己设置的 `isEnabledFor` 或遍历函数也恢复）；
SQLGlot 的其他类和设置都不改变。多个线程可以同时翻译。

命令行提供 `translate` 的全部参数：

```text
tsql-translate --to postgres|oracle [--schema FILE] [--mode read|write] [--profile odoo]
       [--no-text-rules] [--nchar-keep] [--charset NAME] [--icu-collations LIST] [--lang LANG] [--company N]
       [FILE | -]
```

`--nchar-keep` 和 `--charset` 描述 Oracle 数据库，`--icu-collations`（逗号分隔；空表示没有）描述 PostgreSQL 数据库，
`--lang` 和 `--company` 用于 Odoo 配置。文件、schema 文档和标准输入是 UTF-8 文本，或者带字节顺序标记的 UTF-16 文本；
在每种系统上，输出都是 UTF-8。退出码：0 翻译成功；1 输入错误（参数、文件、schema 文档或 SQLGlot 版本不对；
输出一行 `error:`）；2 拒绝。

## 嵌入到程序中

如果程序自己缓存构建好的 schema，并且需要引擎的完整结果（作为值返回的拒绝，带行号和结束列、第一个关键字、
翻译器文本、耗时），就使用 `tsql_translator.embed`。它还提供选项 `session_utc`（会话以 UTC 运行时的 W08 文本）
和 `enable_provenance()`（对整个进程打开运行时的归属检查）。名称、结果字段和 schema 缓存的用法见
[docs/embedding.md](docs/embedding.md)。

## 可选的 schema

`schema` 是目标数据库的目录文档：表、列、类型和键，一个普通的 dict（[docs/schema.md](docs/schema.md)，里面有为每个目标
生成它的一条查询）。有了它，规则知道每一列的类型：隐式转换、表达式的结果类型、文本比较规则、写操作改哪些行。

没有它，类型规则关闭（警告 W19，它列出这条语句里结果可能不同的写法）。更多转换会被拒绝，除 CREATE TABLE 和 DROP TABLE 以外的写操作都会被拒绝（R19），
因为无法像 SQL Server 那样确定要改的行。但是有些读语句**会翻译，而结果可能不同**：int 列的除法和 AVG，文本的 DISTINCT、
GROUP BY、MIN、MAX 和 ORDER BY，以及两个文本列的比较（[清单](docs/known-differences.md#without-a-schema)）。
结果必须准确时，请提供 schema。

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
- `SET` 选项，也可以写成列表（`SET ANSI_NULLS, QUOTED_IDENTIFIER ON`）。“去掉”表示翻译结果里没有这个选项，也没有警告；
  代码表示警告（W29）或拒绝：

  | 选项 | 读模式 | 写模式 |
  |---|---|---|
  | `NOCOUNT ON`、`NOCOUNT OFF`、`ARITHABORT ON`、`ARITHABORT OFF`、`LOCK_TIMEOUT 5000`、`TEXTSIZE -1`、`TEXTSIZE 2147483647` | 去掉 | 去掉 |
  | `TEXTSIZE 100` 和其他限制值，结果中没有 max 类型的列时（否则拒绝） | 去掉 | 去掉 |
  | `ANSI_NULLS ON`、`ANSI_PADDING ON`、`ANSI_WARNINGS ON`、`ANSI_NULL_DFLT_ON ON`、`CONCAT_NULL_YIELDS_NULL ON` | 去掉 | 去掉 |
  | `NOEXEC OFF`、`PARSEONLY OFF`、`FMTONLY OFF`、`SHOWPLAN_TEXT OFF`、`SHOWPLAN_ALL OFF`、`SHOWPLAN_XML OFF`、`IMPLICIT_TRANSACTIONS OFF` | 去掉 | 去掉 |
  | `TRANSACTION ISOLATION LEVEL READ UNCOMMITTED` 和其他级别：目标保持自己的级别 | 去掉 | 去掉 |
  | `DATEFORMAT dmy`、`DATEFIRST 1`、`LANGUAGE us_english`、`LANGUAGE british`、`QUOTED_IDENTIFIER OFF` | 改变语句的读法 | 改变语句的读法 |
  | `XACT_ABORT ON`、`XACT_ABORT OFF` | 去掉 | R09 |
  | `ROWCOUNT 10` | 限制行数 | R09 |
  | `STATISTICS IO ON`、`ANSI_WARNINGS OFF`、`NUMERIC_ROUNDABORT OFF`、`ARITHIGNORE ON`、`ARITHIGNORE OFF`、`DEADLOCK_PRIORITY LOW`、`CURSOR_CLOSE_ON_COMMIT OFF`、`FORCEPLAN OFF`、`QUERY_GOVERNOR_COST_LIMIT 0`、`CONTEXT_INFO 0x01` | 去掉，W29 | R24 |
  | `ANSI_NULLS OFF`、`CONCAT_NULL_YIELDS_NULL OFF` | R07 | R07 |
  | `LANGUAGE French` 和其他语言 | R08 | R08 |
  | `IDENTITY_INSERT t_ident ON` | R09 | R09 |
  | `ANSI_PADDING OFF`、`ANSI_NULL_DFLT_ON OFF`、`ANSI_DEFAULTS ON`、`NOEXEC ON`、`PARSEONLY ON`、`FMTONLY ON`、`SHOWPLAN_ALL ON`、`IMPLICIT_TRANSACTIONS ON`、`NUMERIC_ROUNDABORT ON`、`FORCEPLAN ON` 和不在本表中的选项 | R24 | R24 |

第二条语句会被拒绝（R01）。

## 不支持的内容

下面每一种都会以一个代码拒绝：

- 程序：存储过程、函数、触发器、EXEC 和动态 SQL、流程控制（IF、WHILE、TRY/CATCH）、游标、PRINT、ROLLBACK；
- 临时表、表变量、OUTPUT .. INTO，以及 MERGE 的 OUTPUT；
- JSON 函数和 FOR JSON，xml 方法，FOR XML（`STUFF((SELECT .. FOR XML PATH('')), ..)` 的文本列表除外），全文搜索，
  空间类型和 hierarchyid 类型，时态表，链接服务器；
- DDL：用 ALTER TABLE 增加主键、唯一键、检查约束和外键，CREATE TABLE 里的外键，带筛选条件的索引、列存储索引和全文索引，
  ALTER INDEX 和 DROP INDEX，ALTER VIEW，类型，同义词，schema，权限；
- 没有翻译的 SQL Server 函数，例如 `PARSENAME`、`STRING_ESCAPE` 和 `JSON_QUERY`。

完整的清单由代码生成：[函数](docs/codes.md#functions-without-a-translation)，
[语句、子句和 DDL](docs/codes.md#forms-without-a-translation)。有些写法只对某些类型或只在一个目标上被拒绝：
[清单](docs/known-differences.md#refused-forms-that-sql-server-runs)，里面也写了可以改用的写法。

## 如何验证

命令、环境和以前的结果见 [docs/testing.md](docs/testing.md)。

- **单元检查**（不需要数据库）：`python -m pytest` 为两个目标翻译语料里的每条语句，并比较文本或拒绝。
  每个 pull request 都在 GitHub 上用 Python 3.11 到 3.15 运行它们。
- **引擎语料**：语料里的语句在 SQL Server 2022、PostgreSQL 16 和 **Oracle XE 18c**（不是 19c）上执行，每个目标的结果都和
  SQL Server 的结果比较。结果行：24,118 PASS，376 KNOWN（已记录的差异），614 SKIP，20 FAIL。SKIP 里有 490 行需要本仓库
  没有构建的数据库。FAIL 里有十行是 SQL Server 的结果含有录制时的时钟、服务器名或存储过程；另外十行是五个“单词排序”用例
  （[docs/known-differences.md](docs/known-differences.md)）。
- 变量取值的**模糊测试**：2,400 个脚本，0 个静默差异。

这些运行用的数据库是合成的：表和行都是编造的。语料里只有我们想到的写法。它不能证明其他每一条语句都正确。

## 报告错误的结果

翻译的结果和 SQL Server 不同，或者目标数据库不接受翻译出来的 SQL，都是缺陷。请用
[CONTRIBUTING.md](CONTRIBUTING.md#report-a-wrong-result) 里写明的表单报告。安全问题请私下报告：[SECURITY.md](SECURITY.md)。

## 和 SQLGlot 的关系

SQLGlot 解析 T-SQL 文本并生成目标 SQL。本包加上得到 SQL Server 结果的规则：SQL Server 的类型、隐式转换、NULL 和
空字符串规则、日期时间规则、文本比较规则、舍入和溢出，以及各种拒绝。它不是 SQLGlot 的一部分，也没有得到
SQLGlot 作者的背书。

## 状态

0.3.0 版，alpha。API（`translate`、`Translation`、`Note`、`Refused`）和嵌入接口（`tsql_translator.embed`）刻意保持很小；
1.0 之前仍可能变化。
变更记录见 [CHANGELOG.md](CHANGELOG.md)。

## 许可证

MIT，见 [LICENSE](LICENSE)。SQLGlot 也是 MIT；时区名称是 Unicode CLDR 数据，采用 Unicode License V3：[THIRD-PARTY.md](THIRD-PARTY.md)。
