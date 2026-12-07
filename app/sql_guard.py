'''
SQL guardrails for LLM-generated queries.

Defence in depth: a query must pass ALL checks before it reaches BigQuery.
  1. Clean-up: strip markdown fences, leading 'sql' tags and trailing semicolons.
  2. Must start with SELECT or WITH.
  3. Keyword blocklist (DDL/DML/scripting) on the query with string literals and comments removed.
  4. Parse with sqlglot (BigQuery dialect): exactly one statement, and it must be a read-only query.
  5. No write/DDL nodes anywhere in the parse tree (catches anything hidden inside CTEs or subqueries).
  6. Table allowlist: the only real table referenced is the analytical table.
The Cloud Run service account is also read-only (bigquery.dataViewer + jobUser), so even a bypass cannot write.
'''

from dataclasses import dataclass
import re

import sqlglot
from sqlglot import exp

# Required by the brief, plus scripting/export statements that could also do damage or exfiltrate data.
BLOCKED_KEYWORDS = [
    'INSERT', 'UPDATE', 'DELETE', 'DROP', 'CREATE', 'ALTER', 'MERGE', 'TRUNCATE', 'GRANT', 'REVOKE',
    'EXPORT', 'LOAD', 'CALL', 'EXECUTE', 'DECLARE', 'SET', 'BEGIN', 'COMMIT', 'ROLLBACK',
]
# REPLACE is deliberately not blocked: REPLACE() is a common string function, and CREATE OR REPLACE is already caught by CREATE.
_BLOCKED_RE = re.compile(r'\b(' + '|'.join(BLOCKED_KEYWORDS) + r')\b', re.IGNORECASE)

_FENCE_RE = re.compile(r'```(?:sql|googlesql|bigquery)?\s*(.*?)```', re.IGNORECASE | re.DOTALL)
_STRING_RE = re.compile(r'\'(?:[^\'\\]|\\.)*\'|"(?:[^"\\]|\\.)*"')
_COMMENT_RE = re.compile(r'--[^\n]*|#[^\n]*|/\*.*?\*/', re.DOTALL)

# Node types from sqlglot that must never appear in a read-only query.
_WRITE_NODES = tuple(
    getattr(exp, name)
    for name in ['Insert', 'Update', 'Delete', 'Merge', 'Create', 'Drop', 'Alter', 'TruncateTable', 'Grant', 'Command', 'Set']
    if hasattr(exp, name)
)

@dataclass
class GuardResult:
    ok: bool
    sql: str
    reason: str = ''

def clean_sql(raw: str) -> str:

    '''Strip markdown fences, a leading 'sql' tag, whitespace and trailing semicolons.'''

    text = (raw or '').strip()
    fenced = _FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    # Stray single backticks wrapped around the whole query. Only strip when the text STARTS with one,
    # because a real query never does; otherwise we would eat the closing backtick of a quoted table name.
    if text.startswith('`') and text.endswith('`'):
        text = text[1:-1].strip()
    if text.lower().startswith('sql\n'):
        text = text[4:].strip()

    return text.rstrip().rstrip(';').rstrip()

def _strip_literals_and_comments(sql: str) -> str:

    '''Remove comments and string literals so that 'DROP' inside a zone name or a comment does not matter.'''

    return _STRING_RE.sub("''", _COMMENT_RE.sub(' ', sql))

def _table_matches(table: exp.Table, allowed_fqn: str) -> bool:

    '''Accept project.dataset.table, dataset.table or the bare table name, if they match the allowed table.'''

    allowed_parts = allowed_fqn.lower().split('.')
    parts = [p.lower() for p in (table.catalog, table.db, table.name) if p]

    return len(parts) >= 1 and parts == allowed_parts[-len(parts):]

def validate_sql(raw: str, allowed_table_fqn: str) -> GuardResult:

    '''Return GuardResult(ok, cleaned_sql, reason). The reason is user-facing when ok is False.'''

    sql = clean_sql(raw)

    if not sql:
        return GuardResult(False, sql, 'The model returned an empty query.')

    # Check 2: must start with SELECT or WITH.
    first_word = _strip_literals_and_comments(sql).lstrip().split(None, 1)[0].upper()
    if first_word not in ('SELECT', 'WITH'):
        return GuardResult(False, sql, "Only SELECT queries are allowed; this query starts with '{}'.".format(first_word))

    # Check 3: keyword blocklist.
    hit = _BLOCKED_RE.search(_strip_literals_and_comments(sql))
    if hit:
        return GuardResult(False, sql, 'Blocked keyword found: {}. Only read-only SELECT queries are allowed.'.format(hit.group(1).upper()))

    # Check 4: parse, and allow exactly one read-only statement.
    try:
        statements = [s for s in sqlglot.parse(sql, read='bigquery') if s is not None]
    except Exception as e:  # Raised by sqlglot as ParseError or TokenError.
        return GuardResult(False, sql, 'The query could not be parsed as BigQuery SQL: {}'.format(str(e).splitlines()[0]))
    if len(statements) != 1:
        return GuardResult(False, sql, 'Exactly one statement is allowed; found {}.'.format(len(statements)))
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        return GuardResult(False, sql, 'Only SELECT queries are allowed; parsed statement type is {}.'.format(type(tree).__name__))

    # Check 5: no write/DDL nodes anywhere in the tree.
    bad = next(tree.find_all(*_WRITE_NODES), None) if _WRITE_NODES else None
    if bad is not None:
        return GuardResult(False, sql, 'The query contains a non-read operation ({}).'.format(type(bad).__name__))

    # Check 6: table allowlist (CTE names are not real tables, so they are skipped).
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if not table.db and table.name.lower() in cte_names:
            continue
        if not _table_matches(table, allowed_table_fqn):
            shown = '.'.join(p for p in (table.catalog, table.db, table.name) if p)

            return GuardResult(False, sql, 'Only `{}` may be queried; found `{}`.'.format(allowed_table_fqn, shown))

    return GuardResult(True, sql)
