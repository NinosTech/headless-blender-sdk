"""Append-only, project-local scene memory with optimistic concurrency."""

import hashlib
import secrets
import sqlite3
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .assets import AssetLibrary
from .editing import Operation, Record, apply_edits, diff
from .model import Scene


class Conflict(ValueError):
    """The client edited an older revision. Read the current scene and rebase explicitly."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"expected revision {expected}, current revision is {actual}")


@dataclass(frozen=True)
class Revision:
    number: int
    scene: Scene
    message: str
    created: str
    restored_from: int | None = None


@dataclass(frozen=True)
class Draft:
    number: str
    base: int
    scene: Scene
    message: str
    created: str


def _decode(row: sqlite3.Row, index: int | str) -> Scene:
    try:
        data = zlib.decompress(row["source"])
    except zlib.error as exc:
        raise ValueError(f"corrupt revision {index}") from exc
    if hashlib.sha256(data).hexdigest() != row["digest"]:
        raise ValueError(f"checksum mismatch in revision {index}")
    return Scene.model_validate_json(data)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
    revision INTEGER PRIMARY KEY,
    created TEXT NOT NULL,
    message TEXT NOT NULL,
    restored_from INTEGER REFERENCES revisions(revision),
    digest TEXT NOT NULL,
    source BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    base INTEGER NOT NULL REFERENCES revisions(revision),
    created TEXT NOT NULL,
    message TEXT NOT NULL,
    digest TEXT NOT NULL,
    source BLOB NOT NULL
);
"""


class Project:
    """All processes can open the same directory. Revision 0 denotes a new project."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.assets = AssetLibrary(self.directory / "assets")
        self.database = self.directory / "history.sqlite3"
        with self._connection() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _latest(db: sqlite3.Connection) -> int:
        return int(
            db.execute("SELECT coalesce(max(revision),0) FROM revisions").fetchone()[0]
        )

    @property
    def head(self) -> int:
        with self._connection() as db:
            return self._latest(db)

    def read(self, revision: int | None = None) -> Revision:
        with self._connection() as db:
            index = self._latest(db) if revision is None else revision
            row = db.execute(
                "SELECT * FROM revisions WHERE revision=?", (index,)
            ).fetchone()
        if row is None:
            if index == 0:
                raise ValueError("empty project, create a scene first")
            raise ValueError(f"unknown revision {index}")
        return Revision(
            row["revision"],
            _decode(row, index),
            row["message"],
            row["created"],
            row["restored_from"],
        )

    def history(self, *, limit: int = 20, before: int | None = None) -> list[Record]:
        if not 1 <= limit <= 200:
            raise ValueError("history limit must be 1..200")
        with self._connection() as db:
            rows = db.execute(
                """SELECT revision, created, message, restored_from, digest
            FROM revisions WHERE revision < ? ORDER BY revision DESC LIMIT ?""",
                (before if before is not None else self._latest(db) + 1, limit),
            )
            return [dict(row) for row in rows]

    def diff(self, start: int, end: int | None = None) -> Record:
        return diff(self.read(start).scene, self.read(end).scene)

    def commit(self, scene: Scene, *, base: int, message: str) -> Revision:
        """Append a snapshot if base is still current. Use base=0 once to initialize."""
        return self._commit(scene, base, message, None)

    def _commit(
        self, scene: Scene, base: int, message: str, restored_from: int | None
    ) -> Revision:
        if type(base) is not int or base < 0:
            raise ValueError("base must be a nonnegative revision number")
        if not message.strip() or len(message) > 2000:
            raise ValueError(
                "provide a nonempty commit message of up to 2000 characters"
            )
        scene = Scene.model_validate(scene)
        source = scene.to_json().encode()
        digest = hashlib.sha256(source).hexdigest()
        compressed = zlib.compress(source)
        with self._connection() as db:
            # Serialize only the compare-and-append. No writer lock while Blender runs.
            db.execute("BEGIN IMMEDIATE")
            head = self._latest(db)
            if head != base:
                raise Conflict(base, head)
            if (
                head
                and db.execute(
                    "SELECT digest FROM revisions WHERE revision=?", (head,)
                ).fetchone()[0]
                == digest
            ):
                raise ValueError("no changes to commit")
            created = datetime.now(UTC).isoformat()
            db.execute(
                "INSERT INTO revisions(revision,created,message,restored_from,digest,source) VALUES(?,?,?,?,?,?)",
                (head + 1, created, message, restored_from, digest, compressed),
            )
        return Revision(head + 1, scene, message, created, restored_from)

    def edit(
        self, edits: Sequence[Operation | Record], *, base: int, message: str
    ) -> Revision:
        current = self.read()
        if current.number != base:
            raise Conflict(base, current.number)
        return self.commit(
            apply_edits(current.scene, edits), base=base, message=message
        )

    def restore(
        self, revision: int, *, base: int, message: str | None = None
    ) -> Revision:
        """Undo or redo by appending the chosen state. Never erase later work."""
        return self._commit(
            self.read(revision).scene,
            base,
            message if message is not None else f"Restore revision {revision}",
            revision,
        )

    def stage(self, scene: Scene, *, base: int, message: str) -> Draft:
        """Persist a candidate without moving the project head."""
        if type(base) is not int or base <= 0:
            raise ValueError("a draft requires an existing base revision")
        if not message.strip() or len(message) > 2000:
            raise ValueError("provide a nonempty draft message up to 2000 characters")
        scene = Scene.model_validate(scene)
        key = "d_" + secrets.token_hex(12)
        data = scene.to_json().encode()
        source = zlib.compress(data)
        created = datetime.now(UTC).isoformat()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            head = self._latest(db)
            if head != base:
                raise Conflict(base, head)
            db.execute(
                "INSERT INTO drafts(id,base,created,message,digest,source) VALUES(?,?,?,?,?,?)",
                (key, base, created, message, hashlib.sha256(data).hexdigest(), source),
            )
        return Draft(key, base, scene, message, created)

    def get(self, revision: int | str | None = None) -> Revision | Draft:
        if not isinstance(revision, str):
            return self.read(revision)
        with self._connection() as db:
            row = db.execute("SELECT * FROM drafts WHERE id=?", (revision,)).fetchone()
        if row is None:
            raise ValueError(f"unknown draft {revision!r}")
        return Draft(
            row["id"],
            row["base"],
            _decode(row, revision),
            row["message"],
            row["created"],
        )

    def drafts(self, base: int | None = None, *, limit: int = 20) -> list[Record]:
        if not 1 <= limit <= 200:
            raise ValueError("draft limit must be 1..200")
        with self._connection() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id, base, created, message, digest FROM drafts WHERE base=? ORDER BY created DESC LIMIT ?",
                    (self._latest(db) if base is None else base, limit),
                )
            ]

    def accept(self, draft: str, *, base: int, message: str | None = None) -> Revision:
        candidate = self.get(draft)
        if not isinstance(candidate, Draft) or candidate.base != base:
            raise ValueError("draft must come from the specified base")
        return self.commit(
            candidate.scene,
            base=base,
            message=message if message is not None else candidate.message,
        )
