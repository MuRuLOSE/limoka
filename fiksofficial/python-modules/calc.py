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
# meta fhsdesc: tool, tools, calculator, calc

from .. import loader, utils
import math
import ast
import operator

from ..inline.types import InlineQuery


_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.UAdd: operator.pos, ast.USub: operator.neg,
}


@loader.tds
class CalcMod(loader.Module):
    """Калькулятор."""
    strings = {
        "name": "Calc",
        "no_expr": "🚫 Please provide a math expression to evaluate.",
        "calc_result": "🧮 Expression: <code>{expr}</code>\n📥 Result: <code>{result}</code>",
        "inline_title": "🧮 Result for: {expr}",
        "inline_desc": "Click to paste the result: {result}",
    }

    strings_ru = {
        "no_expr": "🚫 Укажи математическое выражение для вычисления.",
        "calc_result": "🧮 Выражение: <code>{expr}</code>\n📥 Ответ: <code>{result}</code>",
        "inline_title": "🧮 Результат для: {expr}",
        "inline_desc": "Нажми, чтобы вставить: {result}",
    }

    def __init__(self):
        self._math_context = {
            k: getattr(math, k)
            for k in dir(math)
            if not k.startswith("__")
        }
        self._math_context.update({
            "abs": abs,
            "round": round,
            "min": min,
            "max": max,
        })

    def _evaluate(self, node):
        if isinstance(node, ast.Constant):
            value = node.value
        elif isinstance(node, ast.Name):
            value = self._math_context.get(node.id)
        elif isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
            value = _OPERATORS[type(node.op)](self._evaluate(node.operand))
        elif isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            left, right = self._evaluate(node.left), self._evaluate(node.right)
            if isinstance(node.op, ast.Pow) and (
                abs(right) > 4096
                or isinstance(left, int) and isinstance(right, int) and (left.bit_length() - 1) * right >= 4096
            ):
                raise ValueError("Exponent too large")
            value = _OPERATORS[type(node.op)](left, right)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            func = self._math_context.get(node.func.id)
            if not callable(func):
                raise ValueError("Invalid function")
            args = [self._evaluate(arg) for arg in node.args]
            if func in (math.factorial, math.comb, math.perm) and args and abs(args[0]) > 4096:
                raise ValueError("Argument too large")
            if func is round and len(args) == 2 and abs(args[1]) > 4096:
                raise ValueError("Precision too large")
            value = func(*args)
        else:
            raise ValueError("Invalid expression")
        if type(value) not in (int, float, complex):
            raise ValueError("Expected a number")
        if isinstance(value, int) and value.bit_length() > 4096:
            raise ValueError("Result too large")
        return value

    def safe_eval(self, expr: str):
        try:
            if len(expr) > 512:
                raise ValueError("Expression too long")
            return self._evaluate(ast.parse(expr.strip(), mode="eval").body)
        except (ArithmeticError, ValueError, TypeError, SyntaxError, RecursionError) as e:
            return f"🚫 Error: {e}"

    def _result(self, expr, result):
        return self.strings("calc_result").format(
            expr=utils.escape_html(expr), result=utils.escape_html(result)
        )

    @loader.command(doc="[Math Expression] - Calculate a math expression", ru_doc="[Выражение] - Вычислить выражение")
    async def calc(self, message):
        expr = utils.get_args_raw(message)
        if not expr:
            return await utils.answer(message, self.strings("no_expr"))

        result = self.safe_eval(expr)
        await utils.answer(message, self._result(expr, result))

    @loader.inline_everyone
    async def calc_inline_handler(self, query: InlineQuery):
        """[Math Expression] - Calculate a math expression"""
        expr = query.args
        if not expr:
            return [
                {
                    "title": "🧮 Calc",
                    "description": "Введите выражение, например: 2+2 или sin(pi/2)",
                    "message": "🔢 Просто введи математическое выражение после @бота",
                }
            ]

        result = self.safe_eval(expr)
        return [
            {
                "title": self.strings("inline_title").format(expr=expr),
                "description": self.strings("inline_desc").format(result=result),
                "message": self._result(expr, result),
            }
        ]