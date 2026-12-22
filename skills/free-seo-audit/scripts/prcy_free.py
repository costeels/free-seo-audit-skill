"""Клиент инструментов PR-CY, который не даёт потратить больше лимитов, чем разрешено."""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://apis.pr-cy.ru/api/v2.1.0"
KEY_URL = "https://a.pr-cy.ru/settings/api/"
MORE_URL = "https://pr-cy.ru/pages/free-credits/"


class PrcyError(Exception):
    pass


class Prcy:
    def __init__(self, max_cost=3.0):
        self.key = os.environ.get("PR_CY_API_KEY", "").strip()
        if not self.key:
            raise PrcyError(f"Нет ключа. Скопируйте его на {KEY_URL} и сохраните в переменной PR_CY_API_KEY.")
        if not self.key.isascii():
            raise PrcyError("В PR_CY_API_KEY лежит не ключ: в нём есть нелатинские символы.")
        self.max_cost = max_cost
        self.spent = 0.0

    def call(self, method, path, body=None):
        request = urllib.request.Request(
            API + path,
            json.dumps(body).encode() if body else None,
            {"Content-Type": "application/vnd.api+json", "Api-Key": self.key, "User-Agent": "prcy-free-skills"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=80) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", "replace")
            try:
                data = json.loads(text)
                message = data.get("error") or "; ".join(e.get("detail", "") for e in data.get("errors", []))
            except (ValueError, AttributeError):
                message = ""
            if error.code == 403 and path.startswith("/user-limits"):
                message = f"ключ не подошёл, проверьте его на {KEY_URL}"
            failure = PrcyError(f"PR-CY ответил {error.code}: {message or 'без пояснения'}")
            failure.code = error.code
            raise failure from None
        except (urllib.error.URLError, TimeoutError) as error:
            raise PrcyError(f"Нет связи с PR-CY: {error}") from None

    def limits(self):
        data = self.call("GET", "/user-limits?" + urllib.parse.urlencode({"filter[accessName]": "checks"}))
        if not data.get("data"):
            raise PrcyError("PR-CY не вернул лимиты.")
        item = data["data"][0]
        if item["id"].startswith("0-"):
            raise PrcyError(f"Ключ не подошёл. Проверьте его на {KEY_URL}")
        limit = item["attributes"]
        left = None if limit["limit"] < 0 else max(round(limit["limit"] - limit["uses"], 2), 0)
        return left, limit["params"].get("period")

    @staticmethod
    def body(tool, params):
        return {"data": {"type": "toolTasks", "attributes": {"toolName": tool, "params": params}}}

    def price(self, tool, params):
        data = self.call("POST", "/tool-tasks/cost", self.body(tool, params))["data"]
        return data["id"].removesuffix("-cost"), float(data["attributes"]["cost"])

    def ready(self, task_id):
        try:
            data = self.call("GET", f"/tool-tasks/{task_id}?include=tests")
        except PrcyError as error:
            if getattr(error, "code", None) == 404:
                return None
            raise
        state = data["data"]["attributes"]
        if state["isUpdating"] or state["isExpired"]:
            return None
        return data

    def run(self, tool, params):
        task_id, cost = self.price(tool, params)
        data = self.ready(task_id)
        if data is None:
            self.check(tool, cost)
            data = self.call("POST", "/tool-tasks", self.body(tool, params))
            self.spent = round(self.spent + cost, 2)
            task_id, deadline = data["data"]["id"], time.time() + 240
            while data["data"]["attributes"]["isUpdating"] or "included" not in data:
                if time.time() > deadline:
                    raise PrcyError(f"{tool}: проверка не закончилась за 4 минуты. Повторите запуск позже.")
                time.sleep(3)
                data = self.call("GET", f"/tool-tasks/{task_id}?include=tests")
        return {
            item["attributes"]["name"]: item["attributes"]
            for item in data.get("included", [])
            if item["type"] == "tests"
        }

    def check(self, tool, cost):
        if self.spent + cost > self.max_cost:
            raise PrcyError(
                f"{tool} стоит {cost:g}, уже потрачено {self.spent:g}, а разрешено {self.max_cost:g}. "
                "Проверка не запущена. Сократите запрос или поднимите --max с согласия пользователя."
            )
        left, period = self.limits()
        if left is not None and cost > left:
            when = "завтра" if period == "day" else "в начале нового периода"
            raise PrcyError(
                f"{tool} стоит {cost:g}, а осталось {left:g}. Проверка не запущена. "
                f"Лимиты обновятся {when}. Как получить ещё бесплатно: {MORE_URL}"
            )

    def report(self):
        left, period = self.limits()
        rest = "без ограничений" if left is None else f"{left:g}" + (" на сегодня" if period == "day" else "")
        return f"Потрачено лимитов: {self.spent:g}. Осталось: {rest}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("limits", help="остаток лимитов")
    commands.add_parser("tools", help="список инструментов")
    for name, text in (("schema", "параметры инструмента"), ("cost", "цена без запуска"), ("run", "запуск")):
        command = commands.add_parser(name, help=text)
        command.add_argument("tool")
        if name != "schema":
            command.add_argument("params", help="параметры в JSON")
        if name == "run":
            command.add_argument("--max", type=float, default=3.0, help="сколько лимитов можно потратить")
    args = parser.parse_args()
    prcy = Prcy(getattr(args, "max", 0))
    if args.command == "limits":
        print(prcy.report())
    elif args.command == "tools":
        print("\n".join(item["id"] for item in prcy.call("GET", "/tool-tasks/schema")["data"]))
    elif args.command == "schema":
        query = urllib.parse.urlencode({"toolName": args.tool})
        data = prcy.call("GET", "/tool-tasks/schema?" + query)["data"]["attributes"]
        print(json.dumps(data, ensure_ascii=False, indent=1))
    else:
        try:
            params = json.loads(args.params)
        except ValueError:
            raise PrcyError("Параметры должны быть в JSON.") from None
        if args.command == "cost":
            print(f"{args.tool}: {prcy.price(args.tool, params)[1]:g}")
        else:
            tests = prcy.run(args.tool, params)
            print(json.dumps(tests, ensure_ascii=False, indent=1))
            print(prcy.report(), file=sys.stderr)


def cli(function):
    try:
        function()
    except PrcyError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    cli(main)
