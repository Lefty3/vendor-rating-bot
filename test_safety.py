import asyncio
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from db import Database
from bot import COGS, VendorBot
from cogs.ratings import RatingModal
from utils.access import is_admin


class Safety(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.db = Database()
        self.db.path = str(Path(folder.name) / "synthetic.db")
        await self.db.init()
        await self.db.suggest_vendor("Example", 3, 1)
        self.assertTrue(await self.db.review_vendor(1, 1, "approved", 3))

    async def rate(self, user=1, vendor=1, guild=1, days=14):
        return await self.db.add_rating(vendor, user, guild, 7, "A synthetic comment for the test.", days)

    async def test_duplicate_submissions(self):
        result = await asyncio.gather(*(self.rate() for _ in range(6)))
        self.assertEqual(result.count("saved"), 1)
        self.assertEqual(result.count("cooldown"), 5)
        self.assertEqual(await self.rate(user=2), "saved")
        self.assertEqual(len(await self.db.get_vendor_reviews(1, 1)), 2)

    async def test_approval_scope(self):
        await self.db.suggest_vendor("Another", 3, 1)
        self.assertFalse(await self.db.review_vendor(2, 2, "approved", 3))
        self.assertEqual(await self.rate(vendor=2), "unavailable")
        self.assertTrue(await self.db.review_vendor(2, 1, "rejected", 3))
        self.assertFalse(await self.db.review_vendor(2, 1, "approved", 4))
        self.assertEqual(await self.rate(guild=2), "unavailable")
        self.assertEqual(await self.rate(vendor=42), "unavailable")

    async def test_cooldown_config(self):
        self.assertEqual(await self.db.cooldown_days(1), 14)
        await self.db.set_config(1, "cooldown_days", "0")
        self.assertEqual(await self.db.cooldown_days(1), 0)
        os.environ["COOLDOWN_DAYS"]="14"
        self.assertEqual(await self.db.cooldown_days(1), 14)

    async def test_older_ratings_and_merge(self):
        await self.rate()
        await self.db.suggest_vendor("Example two", 3, 1)
        await self.db.review_vendor(2, 1, "approved", 3)
        await self.rate(vendor=2)
        async with self.db.connect() as db:
            await db.execute("UPDATE cooldowns SET last_rating='2000-01-01' WHERE vendor_id=2")
            await db.commit()
        await self.db.merge_vendors(1,2)
        self.assertEqual(await self.rate(vendor=2), "cooldown")
        self.assertEqual(len(await self.db.get_vendor_reviews(2,1)),2)
        await self.db.delete_rating(1, 2)
        self.assertIsNotNone(await self.db.get_rating(1, 1))
        with self.assertRaises(ValueError):
            await self.db.merge_vendors(2,2)

    async def test_missing_railway_volume(self):
        os.environ["RAILWAY_PROJECT_ID"]="test"
        self.db.path += ".missing"
        with self.assertRaises(RuntimeError):
            await self.db.init()
        with self.assertRaises(sqlite3.OperationalError):
            await self.db.get_vendor_by_id(1)
        self.assertFalse(Path(self.db.path).exists())

    async def test_railway_check_preserves_rows(self):
        await self.rate()
        before=Path(self.db.path).read_bytes()
        with patch.dict(os.environ, RAILWAY_PROJECT_ID="x", RAILWAY_VOLUME_MOUNT_PATH="/data"), \
             patch("os.path.ismount",return_value=True), patch.object(Path,"resolve",return_value=Path("/data/vendor_ratings.db")):
            await self.db.init()
        self.assertEqual(before, Path(self.db.path).read_bytes())

    async def test_modal_scope(self):
        modal = RatingModal(1, "Example", 1, 1)
        i=Obj(user=Obj(id=3), guild_id=1, response=AsyncMock())
        await modal.on_submit(i)
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        self.assertEqual(len(await self.db.get_vendor_reviews(1,1)),0)

    async def test_admin_role(self):
        role=Obj(is_default=lambda:True)
        i=Obj(guild_id=1,guild=Obj(id=1,get_role=lambda key:role),permissions=Obj(administrator=False),
              user=Obj(roles=[role]),client=Obj(db=self.db))
        await self.db.set_config(1,"admin_role_id","1")
        self.assertFalse(await is_admin(i))
        role.is_default=lambda:False
        self.assertTrue(await is_admin(i))

    async def test_registration(self):
        bot=VendorBot()
        for cog in COGS:
            await bot.load_extension(cog)
        self.assertIn("rate", {x.name for x in bot.tree.get_commands()})
        self.assertFalse(bot.tree.get_command("setup").get_parameter("cooldown_days").required)
