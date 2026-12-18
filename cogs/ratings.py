import discord
from discord import app_commands
from discord.ext import commands

from utils.links import contains_link, hide_links


class RatingModal(discord.ui.Modal, title="Rate a Vendor"):
    score_input = discord.ui.TextInput(
        label="Score (1–10)",
        placeholder="Enter a whole number from 1 to 10",
        min_length=1,
        max_length=2,
        required=True,
    )
    comment_input = discord.ui.TextInput(
        label="Comment (30 char minimum)",
        placeholder="Share your experience anonymously. At least 30 characters. No links.",
        style=discord.TextStyle.paragraph,
        required=True,
        min_length=30,
        max_length=500,
    )

    def __init__(self, vendor_id: int, vendor_name: str, owner: int, guild: int):
        super().__init__(timeout=600)
        self.owner, self.guild = owner, guild
        self.vendor_id = vendor_id
        self.vendor_name = vendor_name

    async def on_submit(self, interaction: discord.Interaction):
        if not self.guild or interaction.guild_id != self.guild or interaction.user.id != self.owner:
            await interaction.response.send_message("Open your own review using /rate.", ephemeral=True)
            return
        try:
            score = int(self.score_input.value.strip())
            if not 1 <= score <= 10:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "Score must be a whole number between 1 and 10.", ephemeral=True
            )
            return

        comment = self.comment_input.value.strip()
        if contains_link(comment):
            await interaction.response.send_message(
                "Links aren’t allowed in reviews. Please remove the link and submit again.",
                ephemeral=True,
            )
            return
        if len(comment) < 30:
            await interaction.response.send_message(
                f"Your comment must be at least 30 characters (you submitted {len(comment)}). "
                "Please share a bit more detail about your experience.",
                ephemeral=True,
            )
            return
        db = interaction.client.db

        cooldown_days = await db.cooldown_days(self.guild)
        result = await db.add_rating(self.vendor_id, self.owner, self.guild, score, comment, cooldown_days)
        if result == "unavailable":
            await interaction.response.send_message("Vendor unavailable. Please reopen /rate.", ephemeral=True)
            return
        if result == "cooldown":
            hours = await db.cooldown_hours_remaining(
                interaction.user.id, self.vendor_id, cooldown_days
            )
            await interaction.response.send_message(
                f"You already rated **{self.vendor_name}** recently.\n"
                f"You can submit another rating in **{hours}h** "
                f"(one per purchase, {cooldown_days}-day cooldown).",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"Your anonymous rating of **{score}/10** for **{self.vendor_name}** has been recorded.\n"
            f'> "{comment}"',
            ephemeral=True,
        )

        await interaction.client.update_live_embed(interaction.guild)


class Ratings(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="rate", description="Anonymously rate a vendor (1–10)")
    @app_commands.describe(
        vendor="The vendor to rate",
    )
    async def rate(self, interaction: discord.Interaction, vendor: str):
        db = self.bot.db
        vendor_row = await db.get_vendor_by_name(vendor, interaction.guild_id)

        if not vendor_row or vendor_row["status"] != "approved":
            approved = await db.get_approved_vendors(interaction.guild_id)
            names = ", ".join(f"**{v['name']}**" for v in approved) or "none yet"
            await interaction.response.send_message(
                f"**{vendor}** is not an approved vendor.\nApproved vendors: {names}",
                ephemeral=True,
            )
            return

        modal = RatingModal(vendor_row["id"], vendor_row["name"], interaction.user.id, interaction.guild_id)
        await interaction.response.send_modal(modal)

    @rate.autocomplete("vendor")
    async def rate_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        vendors = await self.bot.db.get_approved_vendors(interaction.guild_id)
        return [
            app_commands.Choice(name=v["name"], value=v["name"])
            for v in vendors
            if current.lower() in v["name"].lower()
        ][:25]

    @app_commands.command(name="reviews", description="Show all ratings and comments for a vendor")
    @app_commands.describe(vendor="The vendor to view reviews for")
    async def reviews(self, interaction: discord.Interaction, vendor: str):
        db = self.bot.db
        vendor_row = await db.get_vendor_by_name(vendor, interaction.guild_id)

        if not vendor_row or vendor_row["status"] != "approved":
            await interaction.response.send_message(
                f"**{vendor}** is not an approved vendor.", ephemeral=True
            )
            return

        ratings = await db.get_vendor_reviews(vendor_row["id"], interaction.guild_id)

        if not ratings:
            await interaction.response.send_message(
                f"**{vendor_row['name']}** has no ratings yet.", ephemeral=False
            )
            return

        lines = []
        for r in ratings:
            score = r["score"]
            tier = "🟢" if score >= 8 else "🟡" if score >= 4 else "🔴"
            date = r["submitted_at"][:10]
            comment = f' — "{hide_links(r["comment"])}"' if r["comment"] else ""
            lines.append(f"{tier} **{score}/10**{comment} *(ID: {r['id']} · {date})*")

        # Discord embed description limit is 4096 chars. Fit as many reviews as
        # possible and append a "… and N more" notice if some are cut off.
        LIMIT = 4000  # leave headroom for the overflow notice
        kept, overflow = [], 0
        running = 0
        for line in lines:
            cost = len(line) + 1  # +1 for the newline
            if running + cost > LIMIT:
                overflow += 1
            else:
                kept.append(line)
                running += cost

        description = "\n".join(kept)
        if overflow:
            description += f"\n*… and {overflow} more review(s) not shown.*"

        embed = discord.Embed(
            title=f"Reviews for {hide_links(vendor_row['name'])}",
            description=description,
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"{len(ratings)} rating(s) · Admins can remove with /remove_rating <id>")
        await interaction.response.send_message(embed=embed)

    @reviews.autocomplete("vendor")
    async def reviews_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        vendors = await self.bot.db.get_approved_vendors(interaction.guild_id)
        return [
            app_commands.Choice(name=v["name"], value=v["name"])
            for v in vendors
            if current.lower() in v["name"].lower()
        ][:25]


async def setup(bot):
    await bot.add_cog(Ratings(bot))
