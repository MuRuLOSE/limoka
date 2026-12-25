#         ______     ___  ___          _       _      
#    ____ | ___ \    |  \/  |         | |     | |     
#   / __ \| |_/ /   _| .  . | ___   __| |_   _| | ___ 
#  / / _` |  __/ | | | |\/| |/ _ \ / _` | | | | |/ _ \
# | | (_| | |  | |_| | |  | | (_) | (_| | |_| | |  __/
#  \ \__,_\_|   \__, \_|  |_/\___/ \__,_|\__,_|_|\___|
#   \____/       __/ |                                
#               |___/                                  

# На модуль распространяется лицензия "GNU General Public License v3.0"
# https://github.com/all-licenses/GNU-General-Public-License-v3.0

# meta developer: @pymodule
# meta fhsdesc: tool, tools, in heroku

from .. import loader, utils


@loader.tds
class MultiUnloadModule(loader.Module):
    """Unloads several modules at once with one command"""

    strings = {
        "name": "MultiUnloadModule",
        "no_modules": "<b>Specify at least one module.</b>",
    }

    strings_ru = {
        "no_modules": "<b>Укажите хотя бы один модуль.</b>",
    }

    @loader.command(ru_doc="{модули через запятую} — выгрузить несколько модулей")
    async def mulm(self, message):
        """{modules separated by commas} - unload multiple modules"""
        modules = [name for name in utils.get_args_split_by(message, ",") if name]
        if not modules:
            return await utils.answer(message, self.strings("no_modules"))

        unload = self.lookup("LoaderMod").unload_module
        results = [await unload(name) for name in modules]
        await utils.answer(message, "\n".join(results))