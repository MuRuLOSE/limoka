# На модуль распространяется лицензия "GNU General Public License v3.0"
# https://github.com/all-licenses/GNU-General-Public-License-v3.0

# meta developer: @PyModule
# meta fhsdesc: tool, tools, user, id
from herokutl.errors import RPCError
from herokutl.tl.types import PeerUser, User
from .. import loader, utils

@loader.tds
class GetUserMod(loader.Module):
    """Получает username пользователя по его ID"""

    strings = {"name": "GetUser"}

    @loader.command()
    async def getuser(self, message):
        """[ID] - Найти username по ID."""
        args = utils.get_args_raw(message).strip()

        if not args.isdecimal() or len(args) > 19 or not 0 < int(args) < 2**63:
            return await message.edit("<emoji document_id=5774077015388852135>❌</emoji> <b>Укажите ID пользователя!</b>")

        user_id = int(args)

        details = [f"<emoji document_id=6032850693348399258>🔎</emoji> <b>ID: {user_id}</b>"]
        try:
            user = await self.client.get_entity(PeerUser(user_id))
        except (ValueError, RPCError):
            status = "Не удалось найти пользователя по этому ID."
        else:
            if not isinstance(user, User) or user.deleted:
                status = "Пользователь не существует."
            else:
                status = "Username найден." if user.username else "Username не найден."
                if user.username:
                    details.append(f"<emoji document_id=5771887475421090729>👤</emoji> <b>Username: @{utils.escape_html(user.username)}</b>")
                for label, name in (("First name", user.first_name), ("Last name", user.last_name)):
                    if name:
                        details.append(f"<emoji document_id=6035084557378654059>👤</emoji> <b>{label}: {utils.escape_html(name)}</b>")

        await utils.answer(
            message,
            f"<blockquote><emoji document_id=5253959125838090076>👁</emoji> <b>{status}</b></blockquote>\n\n"
            + "\n".join(details),
        )
