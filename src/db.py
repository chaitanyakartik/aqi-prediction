"""PostgreSQL helpers: run SQL, read into pandas, bulk-load a DataFrame with COPY."""
import io
import json

import pandas as pd
import psycopg2

from src.config import SCHEMA_FILE, pg_params


def connect():
    return psycopg2.connect(**pg_params())


def execute(sql: str, params=None) -> None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)


def read(sql: str, params=None) -> pd.DataFrame:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


def init_schema() -> None:
    execute(SCHEMA_FILE.read_text())


def copy_df(df: pd.DataFrame, table: str, truncate: bool = False, delete_where: str | None = None, params=None) -> int:
    """Bulk-insert df into table (columns matched by name) in one transaction.
    truncate=True replaces the whole table; delete_where removes matching rows first (idempotent reruns)."""
    buf = io.StringIO()
    out = df.copy()
    for col in out.columns:
        if out[col].dtype == object and out[col].map(lambda v: isinstance(v, (dict, list))).any():
            out[col] = out[col].map(lambda v: json.dumps(v, default=str))
    out.to_csv(buf, index=False, header=False, na_rep="\\N")
    buf.seek(0)
    cols = ", ".join(df.columns)
    with connect() as conn, conn.cursor() as cur:
        if truncate:
            cur.execute(f"TRUNCATE {table}")
        if delete_where:
            cur.execute(f"DELETE FROM {table} WHERE {delete_where}", params)
        cur.copy_expert(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", buf)
    return len(df)


def log_ingest(run_id, source, entity, status, window=(None, None), http_status=None,
               row_count=0, raw_path=None, error=None) -> None:
    execute(
        """INSERT INTO meta.ingest_log (run_id, source, entity, window_from, window_to, status,
                                        http_status, row_count, raw_path, error)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (run_id, source, str(entity), window[0], window[1], status, http_status, row_count,
         str(raw_path) if raw_path else None, (error or "")[:1000] or None),
    )
