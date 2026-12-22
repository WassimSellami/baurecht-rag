"""Report corpus coverage without asserting that source dates are correct."""

import json

import psycopg
from psycopg.rows import dict_row

from store.queries import database_conninfo


def coverage() -> list[dict]:
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        return connection.execute("""
            SELECT l.id AS law_id, l.short_name, pv.valid_from, pv.valid_to,
                   array_agg(DISTINCT pv.source_url ORDER BY pv.source_url) AS source_urls,
                   count(*) AS provisions,
                   count(*) FILTER (WHERE pv.effective_date_verified) AS verified_dates,
                   count(*) FILTER (WHERE pv.source_published_on IS NULL) AS missing_publication_dates
            FROM laws l
            JOIN provisions p ON p.law_id = l.id
            JOIN provision_versions pv ON pv.provision_id = p.id
            GROUP BY l.id, l.short_name, pv.valid_from, pv.valid_to
            ORDER BY l.id, pv.valid_from, pv.valid_to
        """).fetchall()


if __name__ == "__main__":
    print(json.dumps(coverage(), ensure_ascii=False, indent=2, default=str))
