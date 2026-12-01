"""studio blob-delete meeting a partner's store of the same key that is still in flight removes the new blob with
its chunks or leaves it whole, so no chunk is ever left without its parent row."""
import itertools
import types
from typing import Optional

import pytest

from hammer.vlsi import pd_store

KEY = "a" * 64
OTHER = "b" * 64


class FakePG:
    """pd_blobs and pd_blob_chunks under READ COMMITTED, where a delete statement picks its rows from what was
    committed when it started, waits on a row the in-flight store holds until that store commits, and then skips
    the row if the store deleted it or rechecks its filter on the store's version if the store updated it."""

    def __init__(self) -> None:
        self.ids = itertools.count(1)
        self.blobs: dict = {}
        self.chunks: dict = {}
        self.inflight: Optional[dict] = None
        self.hold_next_commit = False

    def land(self) -> None:
        txn, self.inflight = self.inflight, None
        if txn is not None:
            for op in txn["ops"]:
                op()

    def wait_for(self, blob_shas=(), chunk_ids=()) -> None:
        txn = self.inflight
        if txn is not None and (set(blob_shas) & txn["blobs"] or set(chunk_ids) & txn["chunks"]):
            self.land()

    def delete_chunks(self, ids) -> int:
        ids = list(ids)
        self.wait_for(chunk_ids=ids)
        gone = [i for i in ids if i in self.chunks]
        for i in gone:
            del self.chunks[i]
        return len(gone)

    def delete_parents(self, stage: str) -> list:
        picked = [(sha, row["id"]) for sha, row in self.blobs.items() if row["stage"] == stage]
        self.wait_for(blob_shas=[sha for sha, _ in picked])
        gone = []
        for sha, row_id in picked:
            row = self.blobs.get(sha)
            if row is not None and row["id"] == row_id and row["stage"] == stage:
                del self.blobs[sha]
                gone.append(sha)
        return gone


class FakeConn:
    def __init__(self, db: FakePG) -> None:
        self.db, self.autocommit = db, False
        self.txn = {"ops": [], "blobs": set(), "chunks": set()}

    def cursor(self, name=None) -> "FakeCursor":
        return FakeCursor(self)

    def commit(self) -> None:
        db, txn = self.db, self.txn
        self.txn = {"ops": [], "blobs": set(), "chunks": set()}
        if txn["ops"] and db.hold_next_commit:
            db.hold_next_commit, db.inflight = False, txn
        else:
            for op in txn["ops"]:
                op()

    def rollback(self) -> None:
        self.txn = {"ops": [], "blobs": set(), "chunks": set()}

    def close(self) -> None:
        pass


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn, self.rows, self.rowcount = conn, [], -1

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def execute(self, sql: str, params=()) -> None:
        db, txn, flat = self.conn.db, self.conn.txn, " ".join(sql.split())
        blob, chunk = pd_store.FQ_BLOB, pd_store.FQ_BLOB_CHUNK
        if flat.startswith(f"INSERT INTO {blob} ") and "ON CONFLICT (sha256) DO UPDATE" in flat:
            sha, stage, data, size = params[:4]
            row_id = db.blobs[sha]["id"] if sha in db.blobs else next(db.ids)
            txn["blobs"].add(sha)
            txn["ops"].append(lambda: db.blobs.__setitem__(
                sha, dict(id=row_id, stage=stage, data=bytes(data), size_bytes=size)))
        elif flat == f"DELETE FROM {chunk} WHERE sha256 = %s":
            ids = [i for i, (sha, _, _) in db.chunks.items() if sha == params[0]]
            txn["chunks"].update(ids)
            txn["ops"].append(lambda: [db.chunks.pop(i, None) for i in ids])
        elif flat.startswith(f"INSERT INTO {chunk} (sha256, seq, data)"):
            row_id, row = next(db.ids), (params[0], params[1], bytes(params[2]))
            txn["ops"].append(lambda: db.chunks.__setitem__(row_id, row))
        elif flat == f"DELETE FROM {chunk} WHERE sha256 IN (SELECT sha256 FROM {blob} WHERE stage = %s)":
            parents = {sha for sha, row in db.blobs.items() if row["stage"] == params[0]}
            self.rowcount = db.delete_chunks([i for i, (sha, _, _) in db.chunks.items() if sha in parents])
        elif flat == f"DELETE FROM {chunk} WHERE sha256 = ANY(%s)":
            shas = set(params[0])
            self.rowcount = db.delete_chunks([i for i, (sha, _, _) in db.chunks.items() if sha in shas])
        elif flat in (f"DELETE FROM {blob} WHERE stage = %s", f"DELETE FROM {blob} WHERE stage = %s RETURNING sha256"):
            gone = db.delete_parents(params[0])
            self.rowcount, self.rows = len(gone), [(sha,) for sha in gone]
        else:
            raise AssertionError(f"unexpected SQL: {flat[:100]}")

    def fetchall(self) -> list:
        return list(self.rows)


@pytest.fixture
def db(monkeypatch):
    fake = FakePG()
    monkeypatch.setattr(pd_store, "psycopg2", types.SimpleNamespace(Binary=bytes, Error=Exception))
    monkeypatch.setattr(pd_store, "_connect", lambda: FakeConn(fake))
    monkeypatch.setattr(pd_store, "_ensure_schema", lambda conn, quiet=False: None)
    monkeypatch.setattr(pd_store, "BLOB_CHUNK_BYTES", 4)
    return fake


def _orphans(db: FakePG) -> list:
    return sorted({sha for sha, _, _ in db.chunks.values() if sha not in db.blobs})


def test_a_delete_meeting_a_new_store_of_a_stored_key_removes_it_whole(db):
    pd_store.store_stage_blob("par", KEY, b"forty megabytes")
    db.hold_next_commit = True
    pd_store.store_stage_blob("par", KEY, b"sixty megabytes, stored again")
    assert db.inflight is not None

    deleted = pd_store.delete_blobs(stage="par")
    db.land()

    assert _orphans(db) == []
    assert deleted == 1 and db.blobs == {} and db.chunks == {}


def test_a_delete_leaves_a_new_key_stored_meanwhile_whole(db):
    pd_store.store_stage_blob("par", KEY, b"forty megabytes")
    db.hold_next_commit = True
    pd_store.store_stage_blob("par", OTHER, b"a new key, not yet committed")

    deleted = pd_store.delete_blobs(stage="par")
    db.land()

    assert _orphans(db) == []
    assert deleted == 1 and list(db.blobs) == [OTHER]
    assert b"".join(data for _, _, data in sorted(db.chunks.values())) == b"a new key, not yet committed"
