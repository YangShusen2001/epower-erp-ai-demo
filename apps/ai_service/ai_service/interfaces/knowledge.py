from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

KnowledgeCategory = Literal["工程SOP", "历史BOM案例", "常见驳回经验"]

_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-/]*")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")


class KnowledgeDocumentInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    category: KnowledgeCategory
    content: str = Field(min_length=1)
    source_name: str = Field(default="手工录入", max_length=200)
    tags: list[str] = Field(default_factory=list)


class KnowledgeDocument(BaseModel):
    doc_id: str
    title: str
    category: KnowledgeCategory
    source_name: str
    tags: list[str] = Field(default_factory=list)
    chunk_count: int
    char_count: int
    created_at: str


class KnowledgeChunkHit(BaseModel):
    source_id: str
    doc_id: str
    title: str
    category: KnowledgeCategory
    source_name: str
    chunk_index: int
    score: float
    snippet: str
    tags: list[str] = Field(default_factory=list)


@runtime_checkable
class KnowledgeRetriever(Protocol):
    """Pluggable RAG interface for unstructured engineering knowledge (Phase 1 local SQLite)."""

    def ingest_document(self, doc: KnowledgeDocumentInput) -> KnowledgeDocument: ...

    def list_documents(
        self,
        *,
        category: KnowledgeCategory | None = None,
    ) -> list[KnowledgeDocument]: ...

    def get_document(self, doc_id: str) -> KnowledgeDocument | None: ...

    def delete_document(self, doc_id: str) -> bool: ...

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        category: KnowledgeCategory | None = None,
    ) -> list[KnowledgeChunkHit]: ...


def tokenize_mixed_text(text: str) -> list[str]:
    """Tokenize mixed Chinese prose (unigrams + bigrams) and hardware codes/English words."""
    tokens: list[str] = []
    for match in _ASCII_TOKEN_RE.findall(text):
        lowered = match.lower()
        tokens.append(lowered)
        # Also index sub-parts split on hyphens/slashes so 'HW-LOCK-01' matches 'LOCK'
        for part in re.split(r"[-_/]", lowered):
            if len(part) >= 2 and part != lowered:
                tokens.append(part)

    for seq in _CJK_SEQ_RE.findall(text):
        for ch in seq:
            tokens.append(ch)
        for idx in range(len(seq) - 1):
            tokens.append(seq[idx : idx + 2])
    return tokens


def chunk_text(content: str, *, chunk_size: int = 500, overlap: int = 80) -> list[str]:
    cleaned = content.strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    chunks: list[str] = []
    step = max(1, chunk_size - overlap)
    start = 0
    while start < len(cleaned):
        end = min(len(cleaned), start + chunk_size)
        segment = cleaned[start:end].strip()
        if segment:
            chunks.append(segment)
        if end >= len(cleaned):
            break
        start += step
    return chunks


class SQLiteHybridKnowledgeRetriever:
    """Zero-container embedded SQLite hybrid retriever (BM25 + TF-IDF cosine)."""

    def __init__(
        self,
        persist_dir: str | Path = "./data/rag",
        *,
        db_filename: str = "knowledge.sqlite3",
        chunk_size: int = 500,
        chunk_overlap: int = 80,
    ) -> None:
        self.chunk_size = max(120, chunk_size)
        self.chunk_overlap = min(chunk_overlap, self.chunk_size // 2)
        if str(persist_dir) == ":memory:":
            self.db_path = ":memory:"
            self._conn: sqlite3.Connection | None = sqlite3.connect(
                ":memory:", check_same_thread=False
            )
        else:
            root = Path(persist_dir)
            root.mkdir(parents=True, exist_ok=True)
            self.db_path = str(root / db_filename)
            self._conn = None

        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _close_if_ephemeral(self, conn: sqlite3.Connection) -> None:
        if self._conn is None:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE IF NOT EXISTS kb_documents (
                    doc_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    content TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    char_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kb_chunks (
                    source_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    token_count INTEGER NOT NULL,
                    tf_json TEXT NOT NULL,
                    FOREIGN KEY (doc_id) REFERENCES kb_documents(doc_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc_id ON kb_chunks(doc_id);
                """
            )
            conn.commit()
        finally:
            self._close_if_ephemeral(conn)

    def ingest_document(self, doc: KnowledgeDocumentInput) -> KnowledgeDocument:
        doc_id = uuid.uuid4().hex[:12]
        created_at = datetime.now(UTC).isoformat()
        chunks = chunk_text(
            doc.content, chunk_size=self.chunk_size, overlap=self.chunk_overlap
        )
        if not chunks:
            raise ValueError("知识库文档正文不能为空")

        tags = [t.strip() for t in doc.tags if t.strip()]
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(
                """
                INSERT INTO kb_documents (
                    doc_id, title, category, source_name, tags_json, content,
                    chunk_count, char_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    doc.title.strip(),
                    doc.category,
                    doc.source_name.strip() or "手工录入",
                    json.dumps(tags, ensure_ascii=False),
                    doc.content,
                    len(chunks),
                    len(doc.content),
                    created_at,
                ),
            )
            for idx, segment in enumerate(chunks):
                enriched = f"{doc.title} {' '.join(tags)} {segment}"
                tokens = tokenize_mixed_text(enriched)
                tf = dict(Counter(tokens))
                source_id = f"KB-{doc_id[:8]}-C{idx + 1}"
                conn.execute(
                    """
                    INSERT INTO kb_chunks (
                        source_id, doc_id, chunk_index, text, token_count, tf_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_id,
                        doc_id,
                        idx,
                        segment,
                        max(1, len(tokens)),
                        json.dumps(tf, ensure_ascii=False),
                    ),
                )
            conn.commit()
        finally:
            self._close_if_ephemeral(conn)

        return KnowledgeDocument(
            doc_id=doc_id,
            title=doc.title.strip(),
            category=doc.category,
            source_name=doc.source_name.strip() or "手工录入",
            tags=tags,
            chunk_count=len(chunks),
            char_count=len(doc.content),
            created_at=created_at,
        )

    def _row_to_doc(self, row: sqlite3.Row) -> KnowledgeDocument:
        raw_cat = str(row["category"])
        category: KnowledgeCategory
        if raw_cat == "工程SOP":
            category = "工程SOP"
        elif raw_cat == "历史BOM案例":
            category = "历史BOM案例"
        else:
            category = "常见驳回经验"
        tags_raw = json.loads(str(row["tags_json"]))
        tags = [str(t) for t in tags_raw] if isinstance(tags_raw, list) else []
        return KnowledgeDocument(
            doc_id=str(row["doc_id"]),
            title=str(row["title"]),
            category=category,
            source_name=str(row["source_name"]),
            tags=tags,
            chunk_count=int(row["chunk_count"]),
            char_count=int(row["char_count"]),
            created_at=str(row["created_at"]),
        )

    def list_documents(
        self,
        *,
        category: KnowledgeCategory | None = None,
    ) -> list[KnowledgeDocument]:
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            if category:
                rows = conn.execute(
                    "SELECT * FROM kb_documents WHERE category = ? ORDER BY created_at DESC",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM kb_documents ORDER BY created_at DESC"
                ).fetchall()
            return [self._row_to_doc(r) for r in rows]
        finally:
            self._close_if_ephemeral(conn)

    def get_document(self, doc_id: str) -> KnowledgeDocument | None:
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM kb_documents WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
            return self._row_to_doc(row) if row is not None else None
        finally:
            self._close_if_ephemeral(conn)

    def delete_document(self, doc_id: str) -> bool:
        conn = self._connect()
        try:
            conn.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))
            cur = conn.execute("DELETE FROM kb_documents WHERE doc_id = ?", (doc_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            self._close_if_ephemeral(conn)

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        category: KnowledgeCategory | None = None,
    ) -> list[KnowledgeChunkHit]:
        query_tokens = tokenize_mixed_text(query)
        if not query_tokens:
            return []
        query_tf = Counter(query_tokens)

        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            sql = """
                SELECT
                    c.source_id, c.doc_id, c.chunk_index, c.text, c.token_count, c.tf_json,
                    d.title, d.category, d.source_name, d.tags_json
                FROM kb_chunks c
                INNER JOIN kb_documents d ON d.doc_id = c.doc_id
            """
            params: tuple[Any, ...] = ()
            if category:
                sql += " WHERE d.category = ?"
                params = (category,)
            rows = conn.execute(sql, params).fetchall()
        finally:
            self._close_if_ephemeral(conn)

        if not rows:
            return []

        n_docs = len(rows)
        avg_dl = sum(int(r["token_count"]) for r in rows) / max(1, n_docs)

        parsed_rows: list[tuple[sqlite3.Row, dict[str, int]]] = []
        df: Counter[str] = Counter()
        for row in rows:
            tf_raw = json.loads(str(row["tf_json"]))
            tf_map = {str(k): int(v) for k, v in tf_raw.items()}
            parsed_rows.append((row, tf_map))
            for term in tf_map:
                df[term] += 1

        idf: dict[str, float] = {
            term: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

        query_vec: dict[str, float] = {
            term: (1.0 + math.log(freq)) * idf.get(term, math.log(1.0 + n_docs))
            for term, freq in query_tf.items()
            if term in idf
        }
        if not query_vec:
            return []
        query_norm = math.sqrt(sum(v * v for v in query_vec.values())) or 1.0

        k1 = 1.5
        b = 0.75
        raw_scores: list[tuple[sqlite3.Row, float, float]] = []

        for row, tf_map in parsed_rows:
            dl = max(1, int(row["token_count"]))
            bm25 = 0.0
            dot = 0.0
            doc_norm_sq = 0.0

            for term, freq in tf_map.items():
                term_idf = idf.get(term, 0.0)
                w_d = (1.0 + math.log(freq)) * term_idf if freq > 0 else 0.0
                doc_norm_sq += w_d * w_d
                if term in query_tf:
                    denom = freq + k1 * (1.0 - b + b * dl / max(1.0, avg_dl))
                    bm25 += term_idf * (freq * (k1 + 1.0)) / max(1e-9, denom)
                    dot += w_d * query_vec[term]

            cosine = dot / (math.sqrt(doc_norm_sq) * query_norm) if doc_norm_sq > 0 else 0.0
            if bm25 > 0.0 or cosine > 0.0:
                raw_scores.append((row, bm25, cosine))

        if not raw_scores:
            return []

        max_bm25 = max(item[1] for item in raw_scores) or 1.0
        scored: list[KnowledgeChunkHit] = []
        for row, bm25, cosine in raw_scores:
            hybrid = 0.55 * (bm25 / max_bm25) + 0.45 * cosine
            raw_cat = str(row["category"])
            hit_cat: KnowledgeCategory
            if raw_cat == "工程SOP":
                hit_cat = "工程SOP"
            elif raw_cat == "历史BOM案例":
                hit_cat = "历史BOM案例"
            else:
                hit_cat = "常见驳回经验"
            tags_raw = json.loads(str(row["tags_json"]))
            tags = [str(t) for t in tags_raw] if isinstance(tags_raw, list) else []
            scored.append(
                KnowledgeChunkHit(
                    source_id=str(row["source_id"]),
                    doc_id=str(row["doc_id"]),
                    title=str(row["title"]),
                    category=hit_cat,
                    source_name=str(row["source_name"]),
                    chunk_index=int(row["chunk_index"]),
                    score=round(hybrid, 4),
                    snippet=str(row["text"]),
                    tags=tags,
                )
            )

        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[: max(1, top_k)]
