"""向量库适配层：生产使用 Qdrant，测试使用 InMemoryVectorStore（12.3、12.5、附录 A.2）。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Protocol


class VectorStoreError(RuntimeError):
    """向量库访问失败（区别于“别名不存在”这类正常结果）。"""


class AliasQueryError(VectorStoreError):
    """查询活动别名失败；调用方不得当作别名缺失处理。"""


@dataclass
class VectorPoint:
    id: str
    vector: list[float]
    payload: dict[str, Any]


@dataclass
class ScoredPoint:
    id: str
    score: float
    payload: dict[str, Any]


class VectorStore(Protocol):
    def ensure_collection(self, collection: str, dimension: int) -> None: ...
    def collection_exists(self, collection: str) -> bool: ...
    def delete_collection(self, collection: str) -> None: ...
    def upsert(self, collection: str, points: list[VectorPoint]) -> None: ...
    def list_points(self, collection: str) -> list[VectorPoint]: ...
    def delete_document(self, collection: str, document_id: str) -> None: ...
    def delete_old_versions(self, collection: str, document_id: str, keep_version: int) -> None: ...
    def search(self, collection: str, vector: list[float], limit: int,
               query_filter: dict[str, Any]) -> list[ScoredPoint]: ...
    def switch_alias(self, alias: str, collection: str) -> None: ...
    def alias_collection(self, alias: str) -> str | None: ...


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _match_filter(payload: dict[str, Any], query_filter: dict[str, Any]) -> bool:
    for key, expected in query_filter.items():
        value = payload.get(key)
        if isinstance(expected, list):
            if value not in expected:
                return False
        elif value != expected:
            return False
    return True


@dataclass
class InMemoryVectorStore:
    collections: dict[str, dict[str, VectorPoint]] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)

    def ensure_collection(self, collection: str, dimension: int) -> None:
        self.collections.setdefault(collection, {})

    def collection_exists(self, collection: str) -> bool:
        return collection in self.collections

    def delete_collection(self, collection: str) -> None:
        self.collections.pop(collection, None)
        for alias, target in list(self.aliases.items()):
            if target == collection:
                del self.aliases[alias]

    def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        bucket = self.collections.setdefault(collection, {})
        for point in points:
            bucket[point.id] = point

    def list_points(self, collection: str) -> list[VectorPoint]:
        return list(self.collections.get(collection, {}).values())

    def delete_document(self, collection: str, document_id: str) -> None:
        bucket = self.collections.get(collection, {})
        for point_id in [pid for pid, p in bucket.items() if p.payload.get("documentId") == document_id]:
            del bucket[point_id]

    def delete_old_versions(self, collection: str, document_id: str, keep_version: int) -> None:
        bucket = self.collections.get(collection, {})
        for point_id in [
            pid
            for pid, p in bucket.items()
            if p.payload.get("documentId") == document_id and p.payload.get("documentVersion") != keep_version
        ]:
            del bucket[point_id]

    def search(self, collection: str, vector: list[float], limit: int,
               query_filter: dict[str, Any]) -> list[ScoredPoint]:
        bucket = self.collections.get(collection, {})
        scored = [
            ScoredPoint(point.id, _cosine(vector, point.vector), dict(point.payload))
            for point in bucket.values()
            if _match_filter(point.payload, query_filter)
        ]
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:limit]

    def switch_alias(self, alias: str, collection: str) -> None:
        self.aliases[alias] = collection

    def alias_collection(self, alias: str) -> str | None:
        return self.aliases.get(alias)


class QdrantVectorStore:
    def __init__(self, url: str, api_key: str = ""):
        from qdrant_client import QdrantClient

        self.client = QdrantClient(url=url, api_key=api_key or None, timeout=3.0, check_compatibility=False)

    def ensure_collection(self, collection: str, dimension: int) -> None:
        from qdrant_client import models

        if not self.client.collection_exists(collection):
            self.client.create_collection(
                collection_name=collection,
                vectors_config=models.VectorParams(size=dimension, distance=models.Distance.COSINE),
            )

    def collection_exists(self, collection: str) -> bool:
        return bool(self.client.collection_exists(collection))

    def delete_collection(self, collection: str) -> None:
        self.client.delete_collection(collection_name=collection)

    def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        from qdrant_client import models

        self.client.upsert(
            collection_name=collection,
            points=[
                models.PointStruct(id=p.id, vector=p.vector, payload=p.payload) for p in points
            ],
        )

    def list_points(self, collection: str) -> list[VectorPoint]:
        points: list[VectorPoint] = []
        offset: Any = None
        while True:
            records, next_offset = self.client.scroll(
                collection_name=collection,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for record in records:
                points.append(
                    VectorPoint(
                        id=str(record.id),
                        vector=[],
                        payload=dict(record.payload or {}),
                    )
                )
            if next_offset is None:
                break
            offset = next_offset
        return points

    def delete_document(self, collection: str, document_id: str) -> None:
        from qdrant_client import models

        self.client.delete(
            collection_name=collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[models.FieldCondition(key="documentId", match=models.MatchValue(value=document_id))]
                )
            ),
        )

    def delete_old_versions(self, collection: str, document_id: str, keep_version: int) -> None:
        from qdrant_client import models

        self.client.delete(
            collection_name=collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[models.FieldCondition(key="documentId", match=models.MatchValue(value=document_id))],
                    must_not=[
                        models.FieldCondition(
                            key="documentVersion", match=models.MatchValue(value=keep_version)
                        )
                    ],
                )
            ),
        )

    def search(self, collection: str, vector: list[float], limit: int,
               query_filter: dict[str, Any]) -> list[ScoredPoint]:
        from qdrant_client import models

        conditions = []
        for key, expected in query_filter.items():
            if isinstance(expected, list):
                conditions.append(
                    models.FieldCondition(key=key, match=models.MatchAny(any=list(expected)))
                )
            else:
                conditions.append(
                    models.FieldCondition(key=key, match=models.MatchValue(value=expected))
                )
        response = self.client.query_points(
            collection_name=collection,
            query=vector,
            limit=limit,
            query_filter=models.Filter(must=conditions) if conditions else None,
        )
        return [ScoredPoint(str(p.id), float(p.score), dict(p.payload or {})) for p in response.points]

    def switch_alias(self, alias: str, collection: str) -> None:
        """单次 update_collection_aliases 请求内完成删旧+建新（原子切换），避免别名空窗。"""
        from qdrant_client import models

        current = self.alias_collection(alias)
        if current == collection:
            return
        operations: list[Any] = []
        if current:
            operations.append(
                models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias))
            )
        operations.append(
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(collection_name=collection, alias_name=alias)
            )
        )
        self.client.update_collection_aliases(change_aliases_operations=operations)

    def alias_collection(self, alias: str) -> str | None:
        # get_collection_aliases 的参数是物理集合名，不能传别名；这里用全局 get_aliases 扫描。
        # 注意：查询异常必须抛出 AliasQueryError，不能返回 None（否则会被误判为“别名不存在”）。
        try:
            aliases = self.client.get_aliases()
        except Exception as exc:
            raise AliasQueryError(f"查询向量库别名失败: {alias}") from exc
        for description in getattr(aliases, "aliases", []) or []:
            if getattr(description, "alias_name", None) == alias:
                return getattr(description, "collection_name", None)
        return None
