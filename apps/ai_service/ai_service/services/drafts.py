"""Persistent draft bindings. ERP commits its own receipt with the business document."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from ai_service.interfaces.erp import ERPAdapterError


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class DraftStore:
    def __init__(self, directory: str) -> None:
        self.path = Path(directory) / "conversion_drafts.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS drafts (
                id TEXT PRIMARY KEY, kind TEXT, principal TEXT, target TEXT,
                request_hash TEXT, result TEXT)""")

    def issue(self, key: str, kind: str, auth: str | None, **target: Any) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO drafts(id,kind,principal,target) VALUES(?,?,?,?)",
                (key, kind, _digest(auth), json.dumps(target)),
            )

    def confirm(
        self,
        key: str,
        kind: str,
        auth: str | None,
        body: dict[str, Any],
        write: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        fingerprint = _digest(body)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            # Persist the first confirmed payload hash before crossing the HTTP boundary.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT kind,principal,target,request_hash,result FROM drafts WHERE id=?", (key,)
            ).fetchone()
            if not row or row[0] != kind:
                raise ERPAdapterError(409, "草案不存在或类型不匹配，请重新生成")
            if row[1] != _digest(auth):
                raise ERPAdapterError(403, "无权确认此草案")
            if row[3] and row[3] != fingerprint:
                raise ERPAdapterError(409, "草案已确认，不能修改后重复提交")
            if row[4]:
                return dict(json.loads(row[4]))
            target = json.loads(row[2])
            if any(
                body.get(k) != target[k]
                for k in ("tracker_name", "finished_item_code")
                if k in target
            ):
                raise ERPAdapterError(409, "追踪行或成品与原草案不一致")
            db.execute("UPDATE drafts SET request_hash=? WHERE id=?", (fingerprint, key))
        # The ERP receipt also handles a lost response, process restarts and parallel workers.
        result = write(target)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE drafts SET result=? WHERE id=?", (json.dumps(result), key))
        return result
