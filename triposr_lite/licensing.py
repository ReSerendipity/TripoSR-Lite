"""FAM-09：许可版本化与接受记录（TripoSR-Lite 接入层）。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Acceptance:
    product: str
    license_version: str
    eula_version: str
    matrix_hash: str
    user: str
    accepted_at: str


class LicenseStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "license_acceptances.sqlite3"
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS acceptances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product TEXT NOT NULL,
                    license_version TEXT NOT NULL,
                    eula_version TEXT NOT NULL,
                    matrix_hash TEXT NOT NULL,
                    user TEXT NOT NULL,
                    accepted_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_accept_product_time ON acceptances(product, accepted_at DESC)"
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def latest(self, product: str) -> Acceptance | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM acceptances WHERE product=? ORDER BY id DESC LIMIT 1", (product,)
            ).fetchone()
        return Acceptance(**{k: row[k] for k in row.keys() if k != "id"}) if row else None

    def needs_acceptance(self, product: dict[str, Any]) -> bool:
        latest = self.latest(product["id"])
        if latest is None:
            return True
        return (
            latest.license_version != product["license_version"]
            or latest.eula_version != product["eula_version"]
            or latest.matrix_hash != matrix_hash(product)
        )

    def accept(self, product: dict[str, Any], user: str = "local") -> Acceptance:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO acceptances(product, license_version, eula_version, matrix_hash, user)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    product["id"],
                    product["license_version"],
                    product["eula_version"],
                    matrix_hash(product),
                    user,
                ),
            )
            row = conn.execute("SELECT * FROM acceptances WHERE id=?", (cursor.lastrowid,)).fetchone()
        return Acceptance(**{k: row[k] for k in row.keys() if k != "id"})

    def history(self, product: str) -> list[Acceptance]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM acceptances WHERE product=? ORDER BY id DESC", (product,)
            ).fetchall()
        return [Acceptance(**{k: row[k] for k in row.keys() if k != "id"}) for row in rows]


def matrix_hash(product: dict[str, Any]) -> str:
    canonical = json.dumps(product, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_product(repo_root: Path) -> tuple[dict[str, Any], str]:
    payload = json.loads((repo_root / "LICENSES" / "model-licenses.json").read_text(encoding="utf-8"))
    return payload["product"], payload["matrix_version"]


def acceptance_payload(record: Acceptance | None) -> dict[str, Any] | None:
    return asdict(record) if record is not None else None
