import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SHOP = ROOT / "examples" / "leaky-shop"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


denygrid = load("denygrid", ROOT / "skills" / "access-grid" / "scripts" / "denygrid.py")
shop = load("shop", SHOP / "server.py")

HEAD = "| Endpoint | anonymous | alice | bob | admin |\n|---|---|---|---|---|\n"


class ShopCase(unittest.TestCase):
    """Runs the command against a real local server."""

    fixed = True

    def setUp(self):
        self.server = shop.make_server(0, self.fixed)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config = json.loads((SHOP / "denygrid.json").read_text(encoding="utf-8"))
        self.config["base_url"] = f"http://127.0.0.1:{self.server.server_port}"
        self.grid = (SHOP / "ACCESS.md").read_text(encoding="utf-8")

    def check(self, *options):
        (self.folder / "ACCESS.md").write_text(self.grid, encoding="utf-8")
        (self.folder / "denygrid.json").write_text(json.dumps(self.config), encoding="utf-8")
        files = ["--grid", str(self.folder / "ACCESS.md"), "--config", str(self.folder / "denygrid.json")]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = denygrid.main([*files, *options])
        for secret in ("alice-token", "bob-token", "admin-token"):
            self.assertNotIn(secret, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def cells(self):
        code, out, _ = self.check("--json")
        cells = {(cell["endpoint"], cell["role"]): cell["verdict"] for cell in json.loads(out)["cells"]}
        return code, cells


class BuggyShop(ShopCase):
    fixed = False

    def test_finds_the_three_planted_bugs(self):
        code, cells = self.cells()
        self.assertEqual(code, 1)
        self.assertEqual(
            {cell for cell, verdict in cells.items() if verdict != "ok"},
            {
                ("GET /orders", "bob"),
                ("GET /orders/{alice_order}", "bob"),
                ("DELETE /users/{other_user}", "alice"),
                ("DELETE /users/{other_user}", "bob"),
            },
        )

    def test_readme_shows_the_real_output(self):
        _, out, _ = self.check()
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(out.strip(), readme)

    def test_every_write_starts_from_fresh_data(self):
        self.grid = HEAD + "| DELETE /users/{other_user} | deny | allow | allow | allow |\n"
        self.config["private"] = {}
        self.assertEqual(self.check()[0], 0)
        self.assertIn("carol", self.server.data["users"])
        del self.config["reset"]
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("no reset is set", out)


class FixedShop(ShopCase):
    def test_forgotten_endpoint(self):
        spec = str(SHOP / "openapi.json")
        code, out, _ = self.check("--openapi", spec)
        self.assertEqual(code, 2)
        self.assertIn("16 of 16 cells proven", out)
        self.assertIn("NOT IN THE GRID: 1", out)
        table = out[out.index("| Endpoint") :]
        self.assertIn(table.strip(), (ROOT / "README.md").read_text(encoding="utf-8"))

        self.grid += "\n" + table
        code, out, _ = self.check("--openapi", spec, "--json")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["missing"], [])
        self.grid = self.grid.replace("| ? | ? | ? | ? |", "| allow | allow | allow | allow |")
        self.assertEqual(self.check("--openapi", spec)[0], 0)

    def test_undecided_row_needs_no_values(self):
        self.grid += "| `GET /reports/{report}` | ? | ? | ? | ? | |\n"
        code, out, _ = self.check()
        self.assertEqual(code, 2)
        self.assertIn("4 UNDECIDED", out)

    def test_passes(self):
        code, out, _ = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("16 of 16 cells proven", out)

    def test_starts_from_fresh_data(self):
        self.server.data["orders"].clear()
        self.assertEqual(self.check()[0], 0)

    def test_undecided_cells_are_not_called(self):
        self.grid = self.grid.replace("| deny | deny | deny | allow |", "| ? | deny | deny | allow |")
        code, cells = self.cells()
        self.assertEqual(code, 2)
        self.assertEqual(cells["DELETE /users/{other_user}", "anonymous"], "UNDECIDED")

    def test_blocked_role(self):
        self.grid = self.grid.replace("| deny | deny | deny | allow |", "| deny | allow | deny | allow |")
        code, cells = self.cells()
        self.assertEqual(code, 1)
        self.assertEqual(cells["DELETE /users/{other_user}", "alice"], "BLOCKED")

    def test_wrong_path_is_not_a_refusal(self):
        self.grid = self.grid.replace("/orders/{alice_order}", "/order/{alice_order}")
        _, cells = self.cells()
        self.assertEqual(cells["GET /order/{alice_order}", "bob"], "UNCLEAR")

    def test_broken_login_is_not_a_refusal(self):
        self.config["roles"]["bob"]["headers"]["Authorization"] = "Bearer expired"
        self.config["private"] = {}
        self.grid = HEAD + "| GET /orders/{alice_order} | deny | allow | deny | allow |\n"
        code, cells = self.cells()
        self.assertEqual(code, 2)
        self.assertEqual(cells["GET /orders/{alice_order}", "bob"], "UNCLEAR")

    def test_private_text_must_be_seen_once(self):
        self.config["private"] = {"text that is nowhere": ["alice"]}
        code, out, _ = self.check()
        self.assertEqual(code, 2)
        self.assertIn("never appeared", out)
        self.assertNotIn("text that is nowhere", out)

    def test_row_without_an_allowed_role_gets_a_note(self):
        self.grid += "| `GET /internal` | deny | deny | deny | deny | |\n"
        code, out, _ = self.check()
        self.assertEqual(code, 0)
        self.assertIn("GET /internal allows nobody", out)

    def test_header_from_the_environment(self):
        self.config["roles"]["alice"]["headers"]["Authorization"] = "Bearer ${SHOP_TOKEN}"
        with mock.patch.dict(os.environ, {"SHOP_TOKEN": "alice-token"}):
            self.assertEqual(self.check()[0], 0)
        with mock.patch.dict(os.environ):
            os.environ.pop("SHOP_TOKEN", None)
            code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn("SHOP_TOKEN", err)

    def test_bad_header_is_not_printed(self):
        self.config["roles"]["alice"]["headers"]["Authorization"] = "Bearer alice-token\n"
        code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn("line break", err)

    def test_reset_by_command(self):
        self.config["reset"] = [sys.executable, "-c", "open('ran', 'a').write('x')"]
        self.assertEqual(self.check()[0], 0)
        # Once at the start, before each of the 4 writes, and once at the end.
        self.assertEqual((self.folder / "ran").read_text(), "x" * 6)

    def test_failed_reset_stops_the_run(self):
        for reset in ([sys.executable, "-c", "raise SystemExit('no database')"], "POST /nope", ["no-such-program"], "seed"):
            with self.subTest(reset=reset):
                self.config["reset"] = reset
                code, _, err = self.check()
                self.assertEqual(code, 2)
                self.assertIn("reset", err)

    def test_no_server(self):
        self.config["base_url"] = "http://127.0.0.1:1"
        code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn("no answer", err)

    def test_setup_mistakes(self):
        mistakes = {
            "unknown config key": {"role": {}},
            "each private text": {"private": {"Gift": "alice"}},
            "role alice must look like": {"roles": {**self.config["roles"], "alice": {"token": "x"}}},
            "to values": {"values": {}},
            "add these grid columns": {"roles": {"alice": {}}, "private": {}},
            "is not this computer": {"base_url": "https://shop.example"},
        }
        good = self.config
        for message, change in mistakes.items():
            with self.subTest(message):
                self.config = {**good, **change}
                code, _, err = self.check()
                self.assertEqual(code, 2)
                self.assertIn(message, err)


class FakeClient:
    def __init__(self, status=200):
        self.calls, self.status = [], status

    def send(self, method, path, headers=None, body=None):
        self.calls.append((method, headers.get("role"), body))
        return denygrid.Answer(self.status)


class Units(unittest.TestCase):
    def test_order_of_calls(self):
        rows, _ = denygrid.parse_grid(
            "| Endpoint | a | b |\n|--|--|--|\n| DELETE /x | allow | deny |\n| GET /x | allow | deny |\n"
        )
        config = {
            "roles": {"a": {"headers": {"role": "a"}}, "b": {"headers": {"role": "b"}}},
            "values": {},
            "bodies": {"DELETE /x": {"sure": True}},
            "private": {},
        }
        client = FakeClient()
        denygrid.run(rows, config, client, None)
        sure = {"sure": True}
        self.assertEqual(client.calls, [("GET", "b", None), ("GET", "a", None), ("DELETE", "b", sure), ("DELETE", "a", sure)])

    def test_judge(self):
        login = denygrid.Answer(302, "https://app.test/login?next=/x")
        large = denygrid.Answer(200, "", b"x" * denygrid.MAX_BODY)
        cases = [
            ("deny", denygrid.Answer(401), "ok"),
            ("deny", denygrid.Answer(403), "ok"),
            ("deny", denygrid.Answer(404), "ok"),
            ("deny", denygrid.Answer(204), "LEAK"),
            ("deny", denygrid.Answer(400), "UNCLEAR"),
            ("deny", denygrid.Answer(422), "UNCLEAR"),
            ("deny", denygrid.Answer(429), "UNCLEAR"),
            ("deny", denygrid.Answer(500), "UNCLEAR"),
            ("deny", login, "ok"),
            ("deny", denygrid.Answer(302, "/home"), "UNCLEAR"),
            ("allow", denygrid.Answer(201), "ok"),
            ("allow", denygrid.Answer(403), "BLOCKED"),
            ("allow", denygrid.Answer(400), "UNCLEAR"),
            ("allow", login, "BLOCKED"),
            ("allow", large, "UNCLEAR"),
            ("deny", large, "LEAK"),
        ]
        for wanted, answer, verdict in cases:
            with self.subTest(wanted=wanted, status=answer.status, location=answer.location):
                self.assertEqual(denygrid.judge(wanted, answer, "/login")[0], verdict)
        self.assertEqual(denygrid.judge("deny", login)[0], "UNCLEAR")
        self.assertIn("crashed", denygrid.judge("deny", denygrid.Answer(503))[1])

    def test_private_text_is_found_when_json_escapes_it(self):
        body = json.dumps({"note": 'Café "Mum"'}).encode()
        self.assertTrue(denygrid.contains(body, 'Café "Mum"'))
        self.assertFalse(denygrid.contains(body, "Dad"))

    def test_grid_mistakes(self):
        rule = "|---|---|\n"
        mistakes = {
            "no rows found": "| Page | alice |\n" + rule + "| GET /x | allow |\n",
            "expected 2 cells": "| Endpoint | alice |\n" + rule + "| GET /x | allow | deny |\n",
            "must look like": "| Endpoint | alice |\n" + rule + "| /x | allow |\n",
            "must be allow, deny or ?": "| Endpoint | alice |\n" + rule + "| GET /x | yes |\n",
            "GET /x is listed twice": "| Endpoint | alice |\n" + rule + "| GET /x | allow |\n| GET /x | deny |\n",
            "a role is listed twice": "| Endpoint | alice | alice |\n|---|---|---|\n| GET /x | allow | deny |\n",
        }
        for message, text in mistakes.items():
            with self.subTest(message), self.assertRaises(denygrid.SetupError) as caught:
                denygrid.parse_grid(text)
            self.assertIn(message, str(caught.exception))

    def test_several_tables(self):
        rows, roles = denygrid.parse_grid(
            "| Endpoint | a |\n|---|---|\n| GET /x | allow |\n\nText\n\n"
            "| Word | Meaning |\n|---|---|\n| x | y |\n\n"
            "| Endpoint | b | Note |\n|:---|:---:|---|\n| `GET /y` | DENY | why |\n"
        )
        self.assertEqual(roles, ["a", "b"])
        self.assertEqual([(row.path, row.cells) for row in rows], [("/x", {"a": "allow"}), ("/y", {"b": "deny"})])

    def missing(self, paths, grid, base="", **extra):
        rows, _ = denygrid.parse_grid("| Endpoint | a |\n|---|---|\n" + "".join(f"| {row} | deny |\n" for row in grid))
        return denygrid.find_missing(json.dumps({"paths": paths, **extra}), rows, base)

    def test_openapi_matching(self):
        get = {"get": {}, "parameters": []}
        paths = {"/orders/{id}": get, "/orders/export": get, "/files/{name}.json": get}
        cases = [
            (["GET /orders/{alice_order}"], ["GET /orders/export", "GET /files/{name}.json"]),
            (["GET /orders/export"], ["GET /orders/{id}", "GET /files/{name}.json"]),
            (["GET /orders/7?full=1", "GET /orders/export?page=2"], ["GET /files/{name}.json"]),
            (["GET /files/{mine}.json", "GET /files/{mine}.pdf"], ["GET /orders/{id}", "GET /orders/export"]),
            (["DELETE /orders/{id}", "GET /orders/1/items"], [f"GET {path}" for path in paths]),
        ]
        for grid, expected in cases:
            with self.subTest(grid):
                self.assertEqual(self.missing(paths, grid), expected)

    def test_openapi_base_path(self):
        paths = {"/a": {"get": {}}, "/b": {"get": {}}}
        for extra in ({"servers": [{"url": "https://api.example.com/v1/"}]}, {"basePath": "/v1"}):
            with self.subTest(extra):
                self.assertEqual(self.missing(paths, ["GET /a"], "/v1", **extra), ["GET /b"])
                self.assertEqual(self.missing(paths, ["GET /v1/a"], "", **extra), ["GET /v1/b"])
        self.assertEqual(self.missing(paths, ["GET /a"], "/v1"), ["GET /a", "GET /b"])

    def test_openapi_mistakes(self):
        for text in ("openapi: 3.1.0", "[]", "{}", '{"paths": []}', '{"paths": {"/a": null}}', '{"paths": {}, "servers": "x"}'):
            with self.subTest(text), self.assertRaises(denygrid.SetupError):
                denygrid.find_missing(text, [], "")
        with self.assertRaisesRegex(denygrid.SetupError, "bundle"):
            denygrid.find_missing('{"paths": {"/a": {"$ref": "a.json"}}}', [], "")

    def test_hosts(self):
        for url in ("http://localhost:3000", "http://127.0.0.1", "http://[::1]:80", "https://api.localhost"):
            with self.subTest(url):
                denygrid.check_host(url, [])
        for url in ("http://10.0.0.5", "https://shop.example", "http://localhost.shop.example", "ftp://localhost", "localhost:80", "http://localhost:x"):
            with self.subTest(url), self.assertRaises(denygrid.SetupError):
                denygrid.check_host(url, [])
        denygrid.check_host("https://shop.example", ["shop.example"])

    def test_values_cannot_change_the_path(self):
        self.assertEqual(denygrid.fill("/files/{name}", {"name": "a/../b?x"}), "/files/a%2F..%2Fb%3Fx")


if __name__ == "__main__":
    unittest.main()
