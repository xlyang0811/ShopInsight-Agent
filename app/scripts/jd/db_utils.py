"""京东库连接与批次工具。凭据仅本地进程读取，不打印。"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import asyncmy

from app.scripts.jd.jd_common import ROOT, TARGET_DB, RAW, FILE_FOR_KIND, sha256_file

MAPPING_VERSION = "v1"
METRIC_VERSION = "v1"


def root_password() -> str:
    # Only the local data-loading commands need administrative credentials.
    import os
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    return os.environ["MYSQL_ROOT_PASSWORD"]


def compute_batch() -> tuple[str, dict]:
    """批次指纹 = 三文件 SHA-256 + 映射版本 + 口径版本。"""
    hashes = {k: sha256_file(RAW / FILE_FOR_KIND[k]) for k in ("order", "sku", "user")}
    payload = "|".join([hashes["order"], hashes["sku"], hashes["user"], MAPPING_VERSION, METRIC_VERSION])
    batch = "b" + hashlib.sha256(payload.encode()).hexdigest()[:12]
    return batch, hashes


class DB:
    def __init__(self, database: str | None = None, user: str | None = None,
                 password: str | None = None):
        self.database = database
        self.user = user or "root"
        self.password = password if password is not None else root_password()
        self.conn = None

    async def __aenter__(self):
        kw = dict(host="localhost", port=3306, user=self.user,
                  password=self.password, charset="utf8mb4", autocommit=False)
        if self.database:
            kw["database"] = self.database
        self.conn = await asyncmy.connect(**kw)
        return self

    async def __aexit__(self, *a):
        if self.conn:
            self.conn.close()

    async def execute(self, sql, args=None):
        async with self.conn.cursor() as cur:
            await cur.execute(sql, args)
            return cur.lastrowid

    async def executemany(self, sql, rows):
        async with self.conn.cursor() as cur:
            await cur.executemany(sql, rows)

    async def fetchall(self, sql, args=None):
        async with self.conn.cursor() as cur:
            await cur.execute(sql, args)
            return await cur.fetchall()

    async def fetchone(self, sql, args=None):
        async with self.conn.cursor() as cur:
            await cur.execute(sql, args)
            return await cur.fetchone()

    async def commit(self):
        await self.conn.commit()

    async def rollback(self):
        await self.conn.rollback()

    async def ensure_db(self):
        """建独立库并授权 didilili；不触碰其他库。"""
        await self.execute(
            f"CREATE DATABASE IF NOT EXISTS {TARGET_DB} DEFAULT CHARACTER SET utf8mb4 "
            "COLLATE utf8mb4_general_ci")
        await self.execute(f"GRANT SELECT ON {TARGET_DB}.* TO 'didilili'@'%'")
        await self.commit()

    async def apply_schema(self, batch: str):
        sql = (ROOT / "app" / "scripts" / "jd" / "schema_jd.sql").read_text(encoding="utf-8")
        sql = sql.replace("{db}", TARGET_DB).replace("{batch}", batch)
        # 逐句执行（DDL 含 COMMENT/IF NOT EXISTS，按分号切分足够）
        for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
            await self.execute(stmt)
        await self.commit()
