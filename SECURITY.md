# Security

## Report a problem in private

Use the private vulnerability report of GitHub:
[Report a vulnerability](https://github.com/jhchong0405/tsql-translator/security/advisories/new) (the same button is on
the page "Security" of the repository). Only the maintainers see it. Do not open a public issue.

Give the T-SQL text, the target, the mode, the options, the smallest schema document that shows the problem, and the
output of `tsql-translate --version`. Replace private table, column and server names.

Fixes go into the newest version only.

## What is a security problem here

The translator reads SQL text that can come from a person whom you do not trust. These are security problems:

- the translation holds SQL that the T-SQL text does not hold: a string, a name or a value of the schema document
  leaves its quotes;
- `mode="read"` gives a statement that writes;
- a short text or a small schema document uses the processor or the memory without a limit, or stops the process.

A translation with another result than SQL Server is a defect, not a security problem, when none of the three is true.
Report it with the form
[Wrong result](https://github.com/jhchong0405/tsql-translator/issues/new?template=wrong-result.yml).

## What the translator does not do

The translator connects to no database and checks no rights. It translates a statement that reads or changes any table.
Run the translation with a database account that has only the rights that the task needs.
