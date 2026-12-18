import aiosqlite
import os
from pathlib import Path

DEFAULT_COOLDOWN_DAYS = 14

DB_PATH = os.environ.get("DB_PATH", "vendor_ratings.db")

# These env vars override DB config so settings survive redeploys
_ENV_OVERRIDES = {
    "live_channel_id": "LIVE_CHANNEL_ID",
    "admin_channel_id": "ADMIN_CHANNEL_ID",
    "admin_role_id": "ADMIN_ROLE_ID",
    "cooldown_days": "COOLDOWN_DAYS",
}


class Database:
    def __init__(self):
        self.path = DB_PATH

    def connect(self):
        if os.getenv("RAILWAY_PROJECT_ID"):
            # mode=rw refuses to create a replacement even if a mount disappears after startup.
            return aiosqlite.connect(Path(self.path).as_uri() + "?mode=rw", uri=True)
        return aiosqlite.connect(self.path)

    async def init(self):
        if os.getenv("RAILWAY_PROJECT_ID"):
            path = Path(self.path)
            if (os.getenv("RAILWAY_VOLUME_MOUNT_PATH") != "/data"
                    or not os.path.ismount("/data") or path.resolve() != Path("/data/vendor_ratings.db")
                    or not path.is_file() or path.stat().st_size == 0):
                raise RuntimeError("Missing persistent vendor database. Refusing to create an empty replacement.")
            async with self.connect() as db:
                async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
                    if not {"vendors", "ratings", "config", "cooldowns"} <= {r[0] for r in await cur.fetchall()}:
                        raise RuntimeError("Vendor database is missing required tables.")
                async with db.execute("PRAGMA quick_check") as cur:
                    if (await cur.fetchone())[0] != "ok":
                        raise RuntimeError("Vendor database check failed.")
            print("Persistent vendor database verified.")
            return
        async with self.connect() as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS vendors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    name_lower TEXT NOT NULL,
                    guild_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    suggested_by INTEGER NOT NULL,
                    suggested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    approved_by INTEGER,
                    approved_at TIMESTAMP,
                    UNIQUE(name_lower, guild_id)
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS ratings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vendor_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    score INTEGER NOT NULL,
                    comment TEXT,
                    submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (vendor_id) REFERENCES vendors(id) ON DELETE CASCADE
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS cooldowns (
                    user_id INTEGER NOT NULL,
                    vendor_id INTEGER NOT NULL,
                    last_rating TIMESTAMP NOT NULL,
                    PRIMARY KEY (user_id, vendor_id)
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS config (
                    guild_id INTEGER NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT,
                    PRIMARY KEY (guild_id, key)
                )
            """)
            await db.commit()

    # ── Config ────────────────────────────────────────────────────────────────

    async def get_config(self, guild_id: int, key: str) -> str | None:
        env_key = _ENV_OVERRIDES.get(key)
        if env_key:
            val = os.environ.get(env_key)
            if val:
                return val
        async with self.connect() as db:
            async with db.execute(
                "SELECT value FROM config WHERE guild_id = ? AND key = ?",
                (guild_id, key),
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    async def cooldown_days(self, guild_id):
        configured = await self.get_config(guild_id, "cooldown_days")
        return DEFAULT_COOLDOWN_DAYS if configured is None else int(configured)

    async def set_config(self, guild_id: int, key: str, value: str):
        async with self.connect() as db:
            await db.execute(
                "INSERT OR REPLACE INTO config (guild_id, key, value) VALUES (?, ?, ?)",
                (guild_id, key, value),
            )
            await db.commit()

    # ── Vendors ───────────────────────────────────────────────────────────────

    async def suggest_vendor(self, name: str, suggested_by: int, guild_id: int) -> bool:
        """Returns False if vendor name already exists in this guild."""
        async with self.connect() as db:
            try:
                await db.execute(
                    "INSERT INTO vendors (name, name_lower, guild_id, suggested_by) VALUES (?, ?, ?, ?)",
                    (name.strip(), name.strip().lower(), guild_id, suggested_by),
                )
                await db.commit()
                return True
            except aiosqlite.IntegrityError:
                return False

    async def get_vendor_by_id(self, vendor_id: int):
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM vendors WHERE id = ?", (vendor_id,)
            ) as cur:
                return await cur.fetchone()

    async def get_vendor_by_name(self, name: str, guild_id: int):
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM vendors WHERE name_lower = ? AND guild_id = ?",
                (name.strip().lower(), guild_id),
            ) as cur:
                return await cur.fetchone()

    async def get_approved_vendors(self, guild_id: int) -> list:
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM vendors WHERE status = 'approved' AND guild_id = ? ORDER BY name ASC",
                (guild_id,),
            ) as cur:
                return await cur.fetchall()

    async def get_pending_vendors(self, guild_id: int) -> list:
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM vendors WHERE status = 'pending' AND guild_id = ? ORDER BY suggested_at ASC",
                (guild_id,),
            ) as cur:
                return await cur.fetchall()

    async def rename_vendor(self, vendor_id: int, new_name: str, update_name_lower: bool):
        new_name = new_name.strip()
        async with self.connect() as db:
            if update_name_lower:
                await db.execute(
                    "UPDATE vendors SET name = ?, name_lower = ? WHERE id = ?",
                    (new_name, new_name.lower(), vendor_id),
                )
            else:
                await db.execute(
                    "UPDATE vendors SET name = ? WHERE id = ?", (new_name, vendor_id)
                )
            await db.commit()

    async def merge_vendors(self, source_id: int, target_id: int):
        """Move ratings & cooldowns from source onto target, then delete source."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            async with db.execute("SELECT guild_id FROM vendors WHERE id IN (?, ?)", (source_id, target_id)) as cur:
                rows = await cur.fetchall()
                if len(rows) != 2 or rows[0][0] != rows[1][0]:
                    raise ValueError("Select two existing vendors in this server.")
            await db.execute(
                "UPDATE ratings SET vendor_id = ? WHERE vendor_id = ?",
                (target_id, source_id),
            )
            await db.execute(
                """INSERT INTO cooldowns (user_id, vendor_id, last_rating)
                   SELECT user_id, ?, last_rating FROM cooldowns WHERE vendor_id = ?
                   ON CONFLICT(user_id, vendor_id) DO UPDATE SET
                   last_rating = max(cooldowns.last_rating, excluded.last_rating)""",
                (target_id, source_id),
            )
            await db.execute("DELETE FROM cooldowns WHERE vendor_id = ?", (source_id,))
            await db.execute("DELETE FROM vendors WHERE id = ?", (source_id,))
            await db.commit()

    async def delete_vendor(self, vendor_id: int, guild_id: int):
        async with self.connect() as db:
            await db.execute(
                "DELETE FROM vendors WHERE id = ? AND guild_id = ?", (vendor_id, guild_id)
            )
            await db.commit()

    async def review_vendor(self, vendor_id, guild_id, status, admin_id, *, allow_rejected=False):
        if status not in ("approved", "rejected"):
            raise ValueError("Invalid vendor status.")
        async with self.connect() as db:
            change = await db.execute(
                """UPDATE vendors SET status = ?, approved_by = ?, approved_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND guild_id = ?
                   AND (status = 'pending' OR (? AND status = 'rejected'))""",
                (status, admin_id, vendor_id, guild_id, allow_rejected and status == "approved"),
            )
            await db.commit()
            return change.rowcount == 1

    async def add_rating(self, vendor_id: int, user_id: int, guild_id: int, score: int,
                         comment: str, cooldown_days: int) -> str:
        """Check eligibility and record the review under the same SQLite write lock."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            async with db.execute(
                "SELECT 1 FROM vendors WHERE id = ? AND guild_id = ? AND status = 'approved'",
                (vendor_id, guild_id),
            ) as cur:
                if not await cur.fetchone():
                    return "unavailable"
            if cooldown_days > 0:
                async with db.execute(
                    """SELECT 1 FROM cooldowns WHERE user_id = ? AND vendor_id = ?
                       AND datetime(last_rating, '+' || ? || ' days') > datetime('now')""",
                    (user_id, vendor_id, cooldown_days),
                ) as cur:
                    if await cur.fetchone():
                        return "cooldown"
            await db.execute(
                "INSERT INTO ratings (vendor_id, user_id, guild_id, score, comment) VALUES (?, ?, ?, ?, ?)",
                (vendor_id, user_id, guild_id, score, comment),
            )
            if cooldown_days > 0:
                await db.execute(
                    "INSERT OR REPLACE INTO cooldowns (user_id, vendor_id, last_rating) VALUES (?, ?, CURRENT_TIMESTAMP)",
                    (user_id, vendor_id),
                )
            await db.commit()
            return "saved"

    async def get_rating(self, rating_id: int, guild_id: int):
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM ratings WHERE id = ? AND guild_id = ?",
                (rating_id, guild_id),
            ) as cur:
                return await cur.fetchone()

    async def delete_rating(self, rating_id: int, guild_id: int):
        async with self.connect() as db:
            await db.execute("DELETE FROM ratings WHERE id = ? AND guild_id = ?", (rating_id, guild_id))
            await db.commit()

    async def cooldown_hours_remaining(self, user_id: int, vendor_id: int, cooldown_days: int) -> int:
        async with self.connect() as db:
            async with db.execute(
                """SELECT CAST(
                       (julianday(datetime(last_rating, '+' || ? || ' days')) - julianday('now')) * 24
                   AS INTEGER)
                   FROM cooldowns WHERE user_id = ? AND vendor_id = ?""",
                (cooldown_days, user_id, vendor_id),
            ) as cur:
                row = await cur.fetchone()
                return max(0, row[0]) if row and row[0] else 0

    async def get_vendor_reviews(self, vendor_id: int, guild_id: int) -> list:
        """Returns all ratings for a vendor, newest first."""
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """SELECT id, score, comment, submitted_at
                   FROM ratings
                   WHERE vendor_id = ? AND guild_id = ?
                   ORDER BY submitted_at DESC""",
                (vendor_id, guild_id),
            ) as cur:
                return await cur.fetchall()

    async def get_vendor_stats(self, guild_id: int) -> list:
        """Returns (id, name, avg_score, rating_count) for all approved vendors."""
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """SELECT v.id, v.name,
                          COALESCE(AVG(r.score), 0) AS avg_score,
                          COUNT(r.id) AS rating_count
                   FROM vendors v
                   LEFT JOIN ratings r ON v.id = r.vendor_id
                   WHERE v.status = 'approved' AND v.guild_id = ?
                   GROUP BY v.id
                   ORDER BY avg_score DESC, v.name ASC""",
                (guild_id,),
            ) as cur:
                return await cur.fetchall()
