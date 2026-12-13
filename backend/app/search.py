from dataclasses import dataclass

from sqlmodel import Session
from sqlalchemy import Float, Integer, select, text

from .modules.retrieval.indexes import refresh_indexes


@dataclass(frozen=True)
class SearchResult:
    ids: list[int]
    limited: bool
    limit: int | None


def rebuild_audio_search_index(session: Session, audio_id: int, commit: bool = True):
    """Immediate rebuild for maintenance scripts targeting this or older releases."""
    refresh_indexes(session, [audio_id])
    if commit:
        session.commit()


def _escape_fts5_phrase(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _build_safe_fts5_query(q: str) -> str:
    """
    将用户输入转换为相对安全的 FTS5 MATCH 查询。

    - 普通空格分词：foo bar -> "foo" AND "bar"
    - 中文或无空格文本：线性代数 -> "线性代数"
    - 引号、冒号、括号、减号等特殊字符被包进 phrase，避免 MATCH 语法错误
    """
    tokens = [x.strip() for x in q.strip().split() if x.strip()]
    if not tokens:
        return ""

    return " AND ".join(_escape_fts5_phrase(token) for token in tokens)


def _escape_like_query(value: str) -> str:
    """
    Escape LIKE wildcards.

    SQLite LIKE uses:
    - % as multi-character wildcard
    - _ as single-character wildcard

    We use backslash as ESCAPE char.
    """
    return (
        value
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def ranked_audio_matches(q: str):
    """One row per audio, independent of the number of matches.

    FTS5 scores are negative. Score zero keeps substring-only matches after
    ranked matches, including CJK text inside a larger tokenizer unit.
    """
    return (
        text(r"""
            SELECT audio_id, MIN(score) AS score
            FROM (
                SELECT audio_id, bm25(search_index, 0, 8, 5, 3, 4, 1) AS score
                FROM search_index WHERE search_index MATCH :fts
                UNION ALL
                SELECT audio_id, 0 AS score FROM search_index
                WHERE title LIKE :pattern ESCAPE '\'
                   OR author LIKE :pattern ESCAPE '\'
                   OR description LIKE :pattern ESCAPE '\'
                   OR tags LIKE :pattern ESCAPE '\'
                   OR transcript LIKE :pattern ESCAPE '\'
            )
            GROUP BY audio_id
        """)
        .bindparams(fts=_build_safe_fts5_query(q) or '""', pattern=f"%{_escape_like_query(q.strip())}%")
        .columns(audio_id=Integer, score=Float)
        .subquery("matches")
    )


def search_audio_ids_with_meta(
    session: Session, q: str, limit: int | None = None,
) -> SearchResult:
    if not q.strip():
        return SearchResult([], False, None)
    matches = ranked_audio_matches(q)
    statement = select(matches.c.audio_id).order_by(matches.c.score, matches.c.audio_id)
    if limit is not None:
        limit = max(1, limit)
        statement = statement.limit(limit + 1)
    ids = list(session.execute(statement).scalars())
    return SearchResult(ids[:limit], limit is not None and len(ids) > limit, limit)


def search_audio_ids(session: Session, q: str) -> list[int]:
    return search_audio_ids_with_meta(session, q).ids
