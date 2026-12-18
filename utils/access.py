"""One permission check for slash commands and persistent approval buttons."""


async def is_admin(interaction):
    if interaction.guild is None or interaction.guild_id != interaction.guild.id:
        return False
    if interaction.permissions.administrator:
        return True
    role_id = await interaction.client.db.get_config(interaction.guild_id, "admin_role_id")
    if not role_id or not role_id.isdecimal():
        return False
    role = interaction.guild.get_role(int(role_id))
    return bool(role and not role.is_default() and role in interaction.user.roles)
