import os
import sqlite3
import dotenv
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

dotenv.load_dotenv()
DATABASE_URL = os.getenv("dburl", "").strip()
IS_SQLITE = not bool(DATABASE_URL)

if not IS_SQLITE:
    # Fix SQLAlchemy asyncmy pool_pre_ping missing argument bug
    try:
        from sqlalchemy.dialects.mysql.asyncmy import AsyncAdapt_asyncmy_connection
        _orig_ping = AsyncAdapt_asyncmy_connection.ping
        def _safe_ping(self, reconnect: bool = False):
            return _orig_ping(self, False)
        AsyncAdapt_asyncmy_connection.ping = _safe_ping
    except Exception:
        pass

    engine = create_async_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_timeout=10,
        pool_recycle=1800
    )
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def get_db():
        async with async_session() as session:
            yield session
else:
    SQLITE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "yellowdot.db")
    engine = None

    class _SQLiteRow:
        """SQLAlchemy Row와 유사하게 인덱스 접근 및 ._mapping 제공"""
        def __init__(self, row: sqlite3.Row):
            self._row = row
            self._mapping = dict(row)

        def __getitem__(self, idx):
            if isinstance(idx, str):
                return self._mapping[idx]
            return self._row[idx]

        def __len__(self):
            return len(self._row)

    class _SQLiteResult:
        def __init__(self, cursor: sqlite3.Cursor):
            self._cursor = cursor
            self.lastrowid = cursor.lastrowid

        def fetchall(self):
            return [_SQLiteRow(r) for r in self._cursor.fetchall()]

        def fetchone(self):
            r = self._cursor.fetchone()
            return _SQLiteRow(r) if r else None

        def scalar_one(self):
            r = self._cursor.fetchone()
            return r[0] if r else None

        def scalar_one_or_none(self):
            r = self._cursor.fetchone()
            return r[0] if r else None

    class SQLiteAsyncSession:
        """표준 sqlite3를 FastAPI AsyncSession 인터페이스와 호환되도록 래핑"""
        def __init__(self, db_path: str):
            self.conn = sqlite3.connect(db_path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON;")

        async def execute(self, statement, params=None):
            sql = statement.text if hasattr(statement, "text") else str(statement)
            cursor = self.conn.execute(sql, params or {})
            return _SQLiteResult(cursor)

        async def commit(self):
            self.conn.commit()

        async def rollback(self):
            self.conn.rollback()

        async def close(self):
            self.conn.close()

    async def get_db():
        session = SQLiteAsyncSession(SQLITE_PATH)
        try:
            yield session
        finally:
            await session.close()
