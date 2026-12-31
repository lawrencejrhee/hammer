"""The checkpoint table of a team database in memory, as psycopg2 shows it to each partner's role, and the par
rundirs the partners push their checkpoints from."""
import itertools
import os
import re
import types
from pathlib import Path

from hammer.vlsi import pd_store, substep_resume

KEY = "k" * 64

_ASSIGNMENT = re.compile(r"(\w+) = (?:EXCLUDED\.(\w+)|(current_user)|NOW\(\))")
_SELECT = re.compile(r"SELECT (.+?) FROM (\S+)(?: WHERE (.+?))? ORDER BY created_at DESC LIMIT (%s|1)")


class FakeCheckpointDB:
    """One row per (stage_key, step), owned by the role that inserted it; an insert of an existing pair updates only
    what its ON CONFLICT clause sets."""

    def __init__(self) -> None:
        self.user = "s1"
        self.rows: dict = {}
        self.clock = itertools.count(1)
        self.ids = itertools.count(1)

    def install(self, monkeypatch) -> "FakeCheckpointDB":
        driver = types.SimpleNamespace(Binary=bytes, Error=Exception,
                                       OperationalError=type("OperationalError", (Exception,), {}),
                                       InterfaceError=type("InterfaceError", (Exception,), {}))
        monkeypatch.setattr(pd_store, "psycopg2", driver)
        monkeypatch.setattr(pd_store, "_connect", lambda: FakeConn(self, self.user))
        monkeypatch.setattr(pd_store, "_ensure_schema", lambda conn, quiet=False: None)
        return self


class FakeConn:
    def __init__(self, db: FakeCheckpointDB, user: str) -> None:
        self.db, self.user = db, user

    def cursor(self, name=None) -> "FakeCursor":
        return FakeCursor(self)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn, self.rows, self.description = conn, [], None

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def execute(self, sql: str, params=()) -> None:
        db, flat, params = self.conn.db, " ".join(sql.split()), list(params)
        select = _SELECT.fullmatch(flat)
        delete = f"DELETE FROM {pd_store.FQ_CHECKPOINT} WHERE "
        if flat.startswith(f"INSERT INTO {pd_store.FQ_CHECKPOINT} "):
            cols = [c.strip() for c in flat[flat.index("(") + 1:flat.index(")")].split(",")]
            new = dict(zip(cols, params), id=next(db.ids), owner=self.conn.user, created_at=next(db.clock))
            key = (new["stage_key"], new["step"])
            if key not in db.rows:
                db.rows[key] = new
                return
            for assignment in flat.split(" DO UPDATE SET ", 1)[1].split(", "):
                m = _ASSIGNMENT.fullmatch(assignment)
                assert m, f"unexpected assignment: {assignment}"
                col, excluded, user = m.groups()
                db.rows[key][col] = new[excluded] if excluded else self.conn.user if user else next(db.clock)
        elif flat == f"DELETE FROM {pd_store.FQ_CHECKPOINT_CHUNK} WHERE stage_key = %s AND step = %s":
            pass
        elif flat.startswith(delete) and flat.endswith(" RETURNING stage_key, step"):
            where = flat[len(delete):-len(" RETURNING stage_key, step")]
            self.rows = [k for k, row in db.rows.items() if _matches(row, where, params)]
            for k in self.rows:
                del db.rows[k]
        elif select and select.group(2) == pd_store.FQ_CHECKPOINT:
            cols = [c.strip() for c in select.group(1).split(",")]
            limit = params.pop() if select.group(4) == "%s" else 1
            rows = sorted((r for r in db.rows.values() if _matches(r, select.group(3), params)),
                          key=lambda r: r["created_at"], reverse=True)[:limit]
            self.description = [(c,) for c in cols]
            self.rows = [tuple(r.get(c) for c in cols) for r in rows]
        else:
            raise AssertionError(f"unexpected SQL: {flat[:100]}")

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list:
        return list(self.rows)


def _matches(row: dict, where, params: list) -> bool:
    conds = where.split(" AND ") if where else []
    assert len(conds) == len(params) and all(re.fullmatch(r"\w+ = %s", c) for c in conds), where
    return all(row.get(c.split(" = ")[0]) == p for c, p in zip(conds, params))


def resume_env(monkeypatch) -> FakeCheckpointDB:
    """Sub-step resume and database checkpoints on, every stage keyed KEY, and an empty team database."""
    monkeypatch.setenv("HAMMER_SUBSTEP_RESUME", "1")
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "1")
    for name in ("HAMMER_PD_PROJECT", "HAMMER_AIRFLOW_TRIGGERING_USER", "HAMMER_AIRFLOW_DAG_ID",
                 "HAMMER_AIRFLOW_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: KEY)
    return FakeCheckpointDB().install(monkeypatch)


def driver(warnings: list):
    return types.SimpleNamespace(log=types.SimpleNamespace(info=lambda msg: None, warning=warnings.append))


def library(root: Path) -> Path:
    """A library outside every clone, as /library is on the course machines."""
    lib = root / "library"
    lib.mkdir(exist_ok=True)
    (lib / "sky130_scl_9T.lef").write_text("VERSION 5.8 ;\n")
    return lib


def clone(home: Path) -> Path:
    """A partner's clone whose build dir holds a tech cache and a syn result; returns its par rundir."""
    work = home / "teamproj"
    obj = work / "build"
    (obj / "tech-sky130-cache").mkdir(parents=True)
    (obj / "tech-sky130-cache" / "sky130_scl_9T.tlef").write_text(f"VERSION 5.8 ; # {home.name}\n")
    (obj / "syn-rundir").mkdir()
    (obj / "syn-rundir" / "riscv_top.mapped.sdc").write_text(f"create_clock -period 10 clock # {home.name}\n")
    (work / "srams").mkdir()
    (work / "srams" / "sram.lef").write_text(f"MACRO sram # {home.name}\n")
    (obj / "par-rundir").mkdir()
    (obj / "par-rundir" / "clock_constraints_fragment.sdc").write_text(f"create_clock clock # {home.name}\n")
    return obj / "par-rundir"


def as_partner(monkeypatch, db: FakeCheckpointDB, user: str, rundir: Path, workspace: bool = True,
               design: bool = True) -> None:
    """Run as user's role from the clone holding rundir, with the workspace and design a DAG run names."""
    db.user = user
    for name, value, named in (("HAMMER_AIRFLOW_WORKSPACE", str(rundir.parent.parent), workspace),
                               ("HAMMER_AIRFLOW_DESIGN", rundir.parent.name, design)):
        if named:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(rundir.parent.parent)


def innovus_writes(rundir: Path, step: str, lib: Path, t: float) -> None:
    """What write_db pre_<step> leaves: a db dir whose libs are links into the build dir, the clone and the
    library, a log line announcing the write, and latest pointing at it."""
    obj, work = rundir.parent, rundir.parent.parent
    ck = rundir / f"pre_{step}"
    lef, mmmc = ck / "libs" / "lef", ck / "libs" / "mmmc"
    lef.mkdir(parents=True)
    mmmc.mkdir()
    (ck / "riscv_top.enc.dat").write_text(f"{step} written in {rundir}\n")
    (lef / "sky130_scl_9T.tlef").symlink_to(obj / "tech-sky130-cache" / "sky130_scl_9T.tlef")
    (lef / "sky130_scl_9T.lef").symlink_to(lib / "sky130_scl_9T.lef")
    (lef / "sram.lef").symlink_to(work / "srams" / "sram.lef")
    (lef / "tech.lef").symlink_to("sky130_scl_9T.tlef")
    (lef / "dotdot.lef").symlink_to(f"{obj}/syn-rundir/../tech-sky130-cache/sky130_scl_9T.tlef")
    (mmmc / "riscv_top.mapped.sdc").symlink_to(obj / "syn-rundir" / "riscv_top.mapped.sdc")
    (mmmc / "clock.sdc").symlink_to(rundir / "clock_constraints_fragment.sdc")
    os.utime(ck / "riscv_top.enc.dat", (t, t))
    os.utime(ck, (t, t))
    with open(rundir / "innovus.log", "a") as f:
        f.write(f"Writing Binary DB to pre_{step}/ in single-threaded mode...\n")
    os.utime(rundir / "innovus.log", (t + 1, t + 1))
    latest = rundir / "latest"
    if os.path.lexists(latest):
        latest.unlink()
    latest.symlink_to(f"pre_{step}")
    os.utime(latest, (t + 1, t + 1), follow_symlinks=False)


def push(monkeypatch, db: FakeCheckpointDB, user: str, rundir: Path, lib: Path, **named: bool) -> None:
    """user's par writes two checkpoints and pushes the newer one, as the checkpoint streamer does."""
    as_partner(monkeypatch, db, user, rundir, **named)
    log = driver([])
    substep_resume.record_attempt(log, "par", str(rundir), None, log_name="innovus.log")
    innovus_writes(rundir, "floorplan_design", lib, 1000)
    innovus_writes(rundir, "place_opt_design", lib, 2000)
    assert substep_resume.push_checkpoint_db(log, "par", str(rundir), "innovus.log") == "place_opt_design"


def links(root: Path) -> dict:
    out = {}
    for top, dirs, names in os.walk(root):
        for name in dirs + names:
            path = Path(top) / name
            if path.is_symlink():
                out[path.relative_to(root).as_posix()] = os.readlink(path)
    return out


def files(root: Path) -> dict:
    out = {}
    for top, _, names in os.walk(root):
        for name in names:
            path = Path(top) / name
            if not path.is_symlink():
                out[path.relative_to(root).as_posix()] = path.read_bytes()
    return out
