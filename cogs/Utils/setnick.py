import disnake
from disnake.ext import commands


class SetNickname(commands.Cog):
    """Set nickname for a user"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.slash_command(description="Đổi nickname") 
    @commands.has_permissions(manage_nicknames=True)
    async def setnick(self, inter: disnake.ApplicationCommandInteraction, nickname: str, user: disnake.Member = None):
        if user is None:
            user = inter.author
        await user.edit(nick=nickname)
        await inter.response.send_message(f"Đã set nickname cho {user.mention}")
        
    @setnick.error
    async def setnick_error(self, inter: disnake.ApplicationCommandInteraction, error):
        message = (
            "Bạn không đủ quyền hạn để sử dụng lệnh này"
            if isinstance(error, commands.MissingPermissions)
            else f"Đã có lỗi xảy ra: {error}"
        )
        if inter.response.is_done():
            await inter.followup.send(message, ephemeral=True)
        else:
            await inter.response.send_message(message, ephemeral=True)
       
        

def setup(bot: commands.Bot):
    bot.add_cog(SetNickname(bot))