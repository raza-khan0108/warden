"""Code-aware full text: chunks.tsv also indexes the whole and the parts of identifiers

The `simple` parser splits `parse_config` into `parse` + `config` and keeps `parseConfig` as one
lexeme, and it treats `search.py` / `app.services.search` as a single file/host token. The new
IMMUTABLE function `code_tsv(symbol, text)` returns the old vector plus, for every identifier
containing `_`, `.` or a camelCase hump: the joined whole (`parseconfig`) and the split parts
(`parse`, `config`). Query-side terms already include both forms (services/search.query_terms).

The generated column is dropped and re-added (a table rewrite; fast at this scale, the GIN index
is rebuilt). Downgrade restores the exact 0003 expression. No trigger, no application change to
ingest: the column stays GENERATED.

Revision ID: 0013
Revises: 0012
"""
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

OLD_EXPR = "to_tsvector('simple', coalesce(symbol,'') || ' ' || text)"
NEW_EXPR = "code_tsv(symbol, text)"

_FUNC = r"""
CREATE OR REPLACE FUNCTION code_tsv(sym text, body text) RETURNS tsvector
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT to_tsvector('simple', coalesce(sym, '') || ' ' || coalesce(body, ''))
      || to_tsvector('simple', coalesce((
           SELECT string_agg(
                    regexp_replace(m[1], '[._]', '', 'g') || ' ' ||
                    CASE WHEN m[1] ~ '[.]|[a-z0-9][A-Z]' THEN
                      regexp_replace(
                        regexp_replace(m[1], '([a-z0-9])([A-Z])', '\1 \2', 'g'),
                        '[._]+', ' ', 'g')
                    ELSE '' END,
                    ' ')
           FROM regexp_matches(
                  coalesce(sym, '') || ' ' || coalesce(body, ''),
                  '([A-Za-z0-9]*(?:[_.][A-Za-z0-9]+|[a-z0-9][A-Z])[A-Za-z0-9_.]*)', 'g') AS m
         ), ''))
$$
"""


def _swap(expr: str) -> None:
    op.execute("DROP INDEX IF EXISTS ix_chunks_tsv")
    op.execute("ALTER TABLE chunks DROP COLUMN tsv")
    op.execute(f"ALTER TABLE chunks ADD COLUMN tsv tsvector GENERATED ALWAYS AS ({expr}) STORED")
    op.execute("CREATE INDEX ix_chunks_tsv ON chunks USING gin (tsv)")


def upgrade() -> None:
    op.execute(_FUNC)
    _swap(NEW_EXPR)


def downgrade() -> None:
    _swap(OLD_EXPR)
    op.execute("DROP FUNCTION IF EXISTS code_tsv(text, text)")
