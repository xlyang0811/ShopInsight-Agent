"""独立京东检索入口。复用教学版客户端和仓储，不修改其默认命名空间。"""

import asyncio
import hashlib
import json
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

import yaml
from sqlalchemy import text

from app.clients.mysql_client_manager import MySQLClientManager
from app.conf.app_config import app_config
from app.scripts.build_meta_knowledge import (
    ColumnQdrantRepository,
    DWMySQLRepository,
    MetaKnowledgeService,
    MetaMySQLRepository,
    MetricQdrantRepository,
    ValueESRepository,
)
from app.scripts.build_meta_knowledge import (
    embedding_client_manager as emb,
)
from app.scripts.build_meta_knowledge import (
    es_client_manager as es,
)
from app.scripts.build_meta_knowledge import (
    qdrant_client_manager as qd,
)

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "data/jd/knowledge"
CONF = ROOT / "conf/meta_config_jd.yaml"
CFG = yaml.safe_load(CONF.read_text(encoding="utf8"))
F, U, S = [t["name"] for t in CFG["tables"]]
COL = {t["name"] + "." + c["name"]: c for t in CFG["tables"] for c in t["columns"]}
MET = {m["name"]: m for m in CFG["metrics"]}
TABLES = ["table_info", "column_info", "metric_info", "column_metric"]


def save(name, obj):
    (OUT / name).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8"
    )


class JDSource(DWMySQLRepository):
    async def get_column_values(self, table_name, column_name, limit=10):
        # 不将用户及订单标识样例送入向量库，日期与金额转成可序列化文本。
        if column_name.endswith("_ID"):
            return []
        values = await super().get_column_values(table_name, column_name, limit)
        return [str(v) for v in values if v is not None]


def repos(prefix=""):
    col = ColumnQdrantRepository(qd.client)
    met = MetricQdrantRepository(qd.client)
    val = ValueESRepository(es.client)
    if prefix:
        col.collection_name = prefix + "_columns"
        met.collection_name = prefix + "_metrics"
        val.index_name = prefix + "_values"
    return col, met, val


async def counts(session, db, stores):
    result = {}
    for t in TABLES:
        result[t] = await session.scalar(text(f"SELECT COUNT(*) FROM {db}.{t}"))
    for repo in stores[:2]:
        result[repo.collection_name] = (
            await qd.client.count(repo.collection_name, exact=True)
        ).count
    idx = stores[2].index_name
    result[idx] = (await es.client.count(index=idx))["count"]
    return result


async def baseline(session):
    c, m, v = repos()
    result = await counts(session, "meta", (c, m, v))
    for word in ["销售额", "客单价", "订单数量", "地区"]:
        vec = await emb.client.aembed_query(word)
        result[word] = [
            sorted({x.id for x in await repo.search(vec)}) for repo in (c, m)
        ]
    result["华北"] = sorted(x.id for x in await v.search("华北"))
    result["教学订单"] = list(
        map(
            str,
            (
                await session.execute(
                    text("SELECT COUNT(*), SUM(order_amount) FROM dw.fact_order")
                )
            ).one(),
        )
    )
    return result


async def build(dw, prefix, stores):
    # 管理连接仅用于建立独立元数据库，线上检索不需要管理凭据。
    from app.scripts.jd.db_utils import root_password

    admin = MySQLClientManager(
        replace(app_config.db_meta, user="root", password=root_password())
    )
    admin.init()
    db = "meta_" + prefix
    c, m, v = stores
    source = JDSource(dw)
    values = set()
    for t in CFG["tables"]:
        types = await source.get_column_types(t["name"])
        for col in t["columns"]:
            key = col["name"]
            assert key in types
            if col["sync"]:
                for value in await source.get_column_values(t["name"], key, 100000):
                    values.add(f"{t['name']}.{key}.{value}")
    expected = [
        3,
        len(COL),
        len(MET),
        sum(len(x["relevant_columns"]) for x in MET.values()),
        *[sum(2 + len(x["alias"]) for x in group.values()) for group in (COL, MET)],
        len(values),
    ]
    try:
        async with admin.session_factory() as session:
            exists = await session.scalar(
                text(
                    "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=:db"
                ),
                {"db": db},
            )
            if not exists:
                assert not await es.client.indices.exists(index=v.index_name)
                for r in (c, m):
                    assert not await qd.client.collection_exists(r.collection_name)
                await session.execute(
                    text(f"CREATE DATABASE {db} CHARACTER SET utf8mb4")
                )
                for t in TABLES:
                    await session.execute(text(f"CREATE TABLE {db}.{t} LIKE meta.{t}"))
            if not await session.scalar(text(f"SELECT COUNT(*) FROM {db}.table_info")):
                await session.execute(text(f"USE {db}"))
                # 固定同一连接，确保 ORM 的无前缀表写入新库。
                conn = await session.connection()
                from sqlalchemy.ext.asyncio import AsyncSession

                async with AsyncSession(bind=conn) as target:
                    assert await conn.scalar(text("SELECT DATABASE()")) == db
                    svc = MetaKnowledgeService(
                        MetaMySQLRepository(target), source, c, emb.client, v, m
                    )
                    from omegaconf import OmegaConf

                    from app.conf.meta_config import MetaConfig

                    cfg = OmegaConf.to_object(
                        OmegaConf.merge(
                            OmegaConf.structured(MetaConfig), OmegaConf.load(CONF)
                        )
                    )
                    # 外部索引不随数据库事务回滚。完整集合跳过，部分集合拒绝重复追加。
                    columns = await svc._save_tables_to_meta_db(cfg)
                    metrics = await svc._save_metrics_to_meta_db(cfg)
                    for repo, items, write, size in [
                        (c, columns, svc._save_column_info_to_qdrant, expected[4]),
                        (m, metrics, svc._save_metrics_to_qdrant, expected[5]),
                    ]:
                        await repo.ensure_collection()
                        count = (
                            await qd.client.count(repo.collection_name, exact=True)
                        ).count
                        if not count:
                            await write(items)
                        elif count != size:
                            raise ValueError(
                                f"未完成的集合 {repo.collection_name}: {count}/{size}"
                            )
                    await svc._save_value_info_to_es(cfg, columns)
                await session.commit()
            await es.client.indices.refresh(index=v.index_name)
            actual = await counts(session, db, stores)
            assert list(actual.values()) == expected, (actual, expected)
            hits = await es.client.search(
                index=v.index_name, query={"match_all": {}}, size=100
            )
            assert {x["_id"] for x in hits["hits"]["hits"]} == values
            for r, group in [(c, COL), (m, MET)]:
                pts, _ = await qd.client.scroll(
                    r.collection_name, limit=200, with_payload=True
                )
                assert {p.payload["id"] for p in pts} == set(group)
            print(db, actual, "reuse", bool(exists))
            save(
                "knowledge.json",
                dict(database=db, counts=actual, values=sorted(values)),
            )
    finally:
        await admin.close()


def knowledge_prefix(batch):
    return (
        "jd_"
        + hashlib.sha256(
            CONF.read_bytes()
            + batch.encode()
            + app_config.embedding.model.encode()
        ).hexdigest()[:12]
    )


def published_repos(batch):
    prefix = knowledge_prefix(batch)
    published = json.loads(
        (OUT / "knowledge.json").read_text(encoding="utf8")
    )
    if published["database"] != "meta_" + prefix:
        raise RuntimeError("配置或发布批次已变更，请先执行 build")
    return repos(prefix)


async def main(mode, *args):
    OUT.mkdir(parents=True, exist_ok=True)
    dw = MySQLClientManager(replace(app_config.db_dw, database="shopkeeper_jd"))
    from qdrant_client import AsyncQdrantClient

    qd.client = AsyncQdrantClient(url=qd._get_url(), timeout=90)
    for client in (dw, es, emb):
        client.init()
    es.client = es.client.options(request_timeout=90)
    try:
        async with dw.session_factory() as session:
            batch = (await session.execute(text("SELECT * FROM jd_publish"))).one()[1]
            prefix = knowledge_prefix(batch)
            stores = repos(prefix)
            if mode in ("before", "after"):
                result = await baseline(session)
                save(mode + ".json", result)
                print(result)
                if mode == "after":
                    assert result == json.loads(
                        (OUT / "before.json").read_text(encoding="utf8")
                    )
            elif mode == "build":
                await build(session, prefix, stores)
            else:
                stores = published_repos(batch)
                await query(mode, args, stores)
    finally:
        for client in (dw, qd, es):
            await client.close()


# 仅对业务语境明确的枚举做转换，并用 ES 核实该字段存在这个值。
ENUM = {
    F + ".type": {"自营": "1", "1P": "1", "第三方": "2", "3P": "2"},
    F + ".gift_item": {"非赠品": "0", "赠品": "1"},
    U + ".user_level": {"企业用户": "10", "首单用户": "-1"},
    U + ".city_level": {x + "线城市": str(i) for i, x in enumerate("一二三四五", 1)},
}
KEYS = {U: "user_ID", S: "sku_ID"}


def context(cols, metrics, values, status="ok"):
    cols = set(cols)
    for m in metrics:
        cols.update(MET[m]["relevant_columns"])
    joins = []
    for dim, key in KEYS.items():
        if any(x.startswith(dim + ".") for x in cols):
            cols.update([F + "." + key, dim + "." + key])
            joins.append(f"LEFT JOIN {dim} ON {F}.{key} = {dim}.{key}")
    tables = sorted({x.split(".")[0] for x in cols})
    return dict(
        status=status,
        tables=tables,
        columns={k: COL[k]["description"] for k in sorted(cols)},
        metrics={k: MET[k]["description"] for k in sorted(metrics)},
        joins=joins,
        values=values,
    )


def boundary(q):
    if re.search(
        "退款|退货|净销售|利润|成本|库存|广告|点击|转化率|流量|物流|运费|品牌名", q
    ):
        return "unsupported"
    if any(
        y != "2018" or int(m) != 3 for y, m in re.findall(r"(\d{4})[-/](\d{1,2})", q)
    ):
        return "unsupported"
    if any(int(m) != 3 for m in re.findall(r"(\d{1,2})月", q)) or any(
        y != "2018" for y in re.findall(r"(\d{4})年", q)
    ):
        return "unsupported"
    if re.search(
        "最好|最受欢迎|畅销|平均单价|客均|人均|每人平均|GMV|毛交易额", q, re.I
    ):
        return "clarify"


async def retrieve(question, stores, variant="C"):
    start = time.perf_counter()
    q = question.upper()
    if not q.strip():
        raise ValueError("请输入问题")
    c, m, v = stores
    trace = {}
    status = boundary(q) if variant == "C" else None
    if status:
        result = context([], [], {}, status)
    elif variant == "A":
        result = context(COL, MET, {})
    else:
        vec = await emb.client.aembed_query(question)

        # B 使用原仓储的默认阈值与 Top-20。保留分数用于错误归因。
        async def rank(repo):
            resp = await qd.client.query_points(
                collection_name=repo.collection_name,
                query=vec,
                limit=20,
                score_threshold=0.6,
            )
            scores = {}
            for point in resp.points:
                scores.setdefault(point.payload["id"], round(point.score, 5))
            return scores

        fields, indicators = await asyncio.gather(rank(c), rank(m))
        trace.update(fields=fields, indicators=indicators)
        values = {}
        if variant == "B":
            cols, metrics = set(fields), set(indicators)
        else:
            # 优先长业务词，避免「成交商品数」等复合指标重复命中短词。
            words = sorted(
                ((w.upper(), k) for k, d in MET.items() for w in [k, *d["alias"]]),
                key=lambda x: -len(x[0]),
            )
            # 人数与商品件数分开。先归一化计人数的量词，避免“客户数量”触发 quantity。
            rest = re.sub(
                r"(?:几|多少)(?:位|名|个)?(?:顾客|客户|买家|用户)|(?:顾客|客户|买家|用户)数量",
                "购买人数",
                q,
            )
            metrics = set()
            for word, k in words:
                if word in rest:
                    metrics.add(k)
                    rest = rest.replace(word, " ")
            if not metrics and indicators and max(indicators.values()) >= 0.68:
                metrics.add(next(iter(indicators)))
            cols = {
                k
                for k, d in COL.items()
                if d["role"] != "primary_key"
                and any(a.upper() in rest for a in [d["name"], *d["alias"]])
            }
            if re.search(r"月|日|按天|周|\d{4}-\d{2}", rest):
                cols.add(F + ".order_date")
            if S + ".type" in cols:
                cols.discard(F + ".type")
            for key, mapping in ENUM.items():
                codes = {
                    val
                    for word, val in mapping.items()
                    if word in rest and not (word == "赠品" and "非赠品" in rest)
                }
                if key == F + ".type" and S + ".type" in cols:
                    key = S + ".type"
                for code in sorted(codes):
                    hits = await v.search(code, score_threshold=0, limit=30)
                    if any(x.column_id == key and x.value == code for x in hits):
                        values.setdefault(key, []).append(code)
                        cols.add(key)
            if not cols and not metrics and fields and max(fields.values()) >= 0.68:
                cols.add(next(iter(fields)))
            trace["metric_source"] = (
                "alias" if rest != q else ("vector" if metrics else "none")
            )
            trace["remaining"] = rest
        result = context(cols, metrics, values, "ok" if metrics or cols else "clarify")
    return dict(
        result=result, trace=trace, ms=round((time.perf_counter() - start) * 1000, 2)
    )


async def query(mode, args, stores):
    if mode == "ask":
        print(json.dumps(await retrieve(args[0], stores), ensure_ascii=False, indent=2))
    else:
        raise ValueError("build | ask 问题")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
