#!/usr/bin/env python3
"""Call every endpoint as every role and compare the answers with a written access grid.

Python 3.9+, standard library only. Exit code: 0 = every cell is proven,
1 = a role gets too much or too little, 2 = something could not be proven.
"""

import argparse
import http.client
import ipaddress
import json
import os
import re
import ssl
import subprocess
import sys
from collections import namedtuple
from pathlib import Path
from urllib.parse import quote, urlsplit

METHODS = ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE")
READ_ONLY = ("GET", "HEAD", "OPTIONS")
CELLS = ("allow", "deny", "?")
CONFIG_KEYS = {"base_url", "roles", "values", "bodies", "private", "reset", "login_page"}
MAX_BODY = 5_000_000
TIMEOUT = 15

Row = namedtuple("Row", "line method path cells")
Answer = namedtuple("Answer", "status location body", defaults=("", b""))


class SetupError(Exception):
    """The run cannot start, or cannot continue in a trustworthy way."""


# --- Input files ---------------------------------------------------------------------


def split_row(line):
    """Split one Markdown table line into cells without backticks."""
    return [cell.strip().strip("`").strip() for cell in line.strip().strip("|").split("|")]


def parse_grid(text):
    """Read every Markdown table whose first header is "Endpoint"."""
    rows, roles, header = [], [], None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip().startswith("|"):
            header = None
            continue
        cells = split_row(line)
        if header is None:
            header = cells if cells[0].lower() == "endpoint" else []
            if len(set(header)) != len(header):
                raise SetupError(f"line {number}: a role is listed twice")
            for name in header[1:]:
                if name.lower() != "note" and name not in roles:
                    roles.append(name)
            continue
        if not header or all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        if len(cells) != len(header):
            raise SetupError(f"line {number}: expected {len(header)} cells, found {len(cells)}")
        method, _, path = cells[0].partition(" ")
        path = path.strip()
        if method not in METHODS or not path.startswith("/"):
            raise SetupError(f'line {number}: "{cells[0]}" must look like "GET /orders/{{id}}"')
        wanted = {}
        for name, cell in zip(header[1:], cells[1:]):
            if name.lower() == "note":
                continue
            if cell.lower() not in CELLS:
                raise SetupError(f'line {number}: "{cell}" for {name} must be allow, deny or ?')
            wanted[name] = cell.lower()
        if any((row.method, row.path) == (method, path) for row in rows):
            raise SetupError(f"line {number}: {method} {path} is listed twice")
        rows.append(Row(number, method, path, wanted))
    if not rows:
        raise SetupError('no rows found; the grid is a Markdown table that starts with "| Endpoint |"')
    return rows, roles


def expand(value, missing):
    """Replace ${NAME} with an environment variable, at any depth."""
    if isinstance(value, str):

        def lookup(match):
            found = os.environ.get(match.group(1))
            if not found:
                missing.add(match.group(1))
            return found or ""

        return re.sub(r"\$\{(\w+)\}", lookup, value)
    if isinstance(value, list):
        return [expand(item, missing) for item in value]
    if isinstance(value, dict):
        return {key: expand(item, missing) for key, item in value.items()}
    return value


def parse_config(text):
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise SetupError(f"the config is not valid JSON: {error}") from None
    if not isinstance(raw, dict):
        raise SetupError("the config must be a JSON object")
    unknown = sorted(set(raw) - CONFIG_KEYS)
    if unknown:
        raise SetupError(f"unknown config key: {', '.join(unknown)}")
    missing = set()
    config = expand(raw, missing)
    if missing:
        raise SetupError(f"set these environment variables first: {', '.join(sorted(missing))}")
    if not isinstance(config.get("base_url"), str) or not config.get("roles"):
        raise SetupError("the config needs base_url and roles")
    for key in ("roles", "values", "bodies", "private"):
        if not isinstance(config.setdefault(key, {}), dict):
            raise SetupError(f"{key} must be a JSON object")
    for name, role in config["roles"].items():
        headers = role.get("headers", {}) if isinstance(role, dict) and set(role) <= {"headers"} else None
        if not isinstance(headers, dict) or not all(isinstance(value, str) for value in headers.values()):
            raise SetupError(f'role {name} must look like {{"headers": {{"Authorization": "..."}}}} or {{}}')
    for text, viewers in config["private"].items():
        strangers = set(viewers) - set(config["roles"])
        if not text or not isinstance(viewers, list) or not viewers or strangers:
            raise SetupError("each private text needs a list of roles that exist in roles")
    return config


def find_missing(text, rows, base_path):
    """List the endpoints of an OpenAPI or Swagger file (JSON) that no grid row covers."""
    try:
        spec = json.loads(text)
        servers = spec.get("servers") or [{}]
        prefix = spec.get("basePath") or urlsplit(servers[0].get("url", "")).path
        paths = dict(spec["paths"])
        linked = [path for path, item in paths.items() if "$ref" in item]
        listed = [(name.upper(), prefix.rstrip("/") + path) for path, item in paths.items() for name in item]
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise SetupError("--openapi needs an OpenAPI or Swagger file in JSON, with paths") from None
    if linked:
        raise SetupError(f"--openapi: {linked[0]} points to another file; bundle the file first")
    listed = [(method, path) for method, path in listed if method in METHODS]
    if not listed:
        raise SetupError("--openapi: the file lists no endpoints")

    def fits(template, path):
        parts = re.split(r"\{[^{}]*\}", template)
        return re.fullmatch("[^/]+".join(map(re.escape, parts)), path)

    covered = set()
    for row in rows:
        path = base_path.rstrip("/") + row.path.partition("?")[0]
        matches = [item for item in listed if item[0] == row.method and fits(item[1], path)]
        if matches:
            # /orders/export also fits /orders/{id}, but it only covers the template without a placeholder.
            covered.add(min(matches, key=lambda item: ["{" in part for part in item[1].split("/")]))
    base = base_path.rstrip("/") + "/"
    return [
        f"{method} {path[len(base) - 1:] if path.startswith(base) else path}"
        for method, path in listed
        if (method, path) not in covered
    ]


# --- Requests ------------------------------------------------------------------------


def check_host(base_url, allowed):
    """Only this computer is a valid target unless the user names another host."""
    try:
        parts = urlsplit(base_url)
        usable = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
    except ValueError:
        usable = False
    if not usable:
        raise SetupError('base_url must look like "http://127.0.0.1:8000"')
    host = parts.hostname
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == "localhost" or host.endswith(".localhost")
    if not local and host not in allowed:
        raise SetupError(
            f"{host} is not this computer. The run sends real writes and deletes. If it is a test "
            f"server that you may use, add --allow-host {host}"
        )
    return parts


def fill(path, values):
    def lookup(match):
        if match.group(1) not in values:
            raise SetupError(f'{path}: add "{match.group(1)}" to values in the config')
        return quote(str(values[match.group(1)]), safe="")

    return re.sub(r"\{([^{}]+)\}", lookup, path)


class Client:
    """Sends one request at a time. Never follows redirects and never uses a proxy."""

    def __init__(self, parts):
        self.parts = parts

    def send(self, method, path, headers=None, body=None):
        headers = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        options = {"timeout": TIMEOUT}
        if self.parts.scheme == "https":
            options["context"] = ssl.create_default_context()
            connection = http.client.HTTPSConnection(self.parts.hostname, self.parts.port, **options)
        else:
            connection = http.client.HTTPConnection(self.parts.hostname, self.parts.port, **options)
        try:
            connection.request(method, self.parts.path.rstrip("/") + path, data, headers)
            response = connection.getresponse()
            return Answer(response.status, response.getheader("Location", ""), response.read(MAX_BODY))
        except (OSError, http.client.HTTPException) as error:
            raise SetupError(f"{method} {path}: no answer from the server ({error})") from None
        except ValueError:
            # The original message would print the header, and that can hold a password.
            raise SetupError(f"{method} {path}: a header has a character that HTTP forbids, such as a line break") from None
        finally:
            connection.close()


def make_reset(setting, client, folder):
    """Return a function that restores the test data, or None."""
    if not setting:
        return None
    if isinstance(setting, str):
        method, _, path = setting.partition(" ")
        if method not in METHODS or not path.startswith("/"):
            raise SetupError('reset must look like "POST /test/reset" or be a list such as ["make", "seed"]')

        def reset():
            status = client.send(method, path).status
            if not 200 <= status < 300:
                raise SetupError(f"reset failed: {setting} answered {status}")

        return reset

    def reset():
        try:
            done = subprocess.run(setting, cwd=folder, capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SetupError(f"reset failed: {error}") from None
        if done.returncode:
            detail = (done.stderr or done.stdout).strip()[-300:]
            raise SetupError(f"reset failed with exit code {done.returncode}: {detail}")

    return reset


# --- Verdicts ------------------------------------------------------------------------


def contains(body, text):
    escaped = json.dumps(text)[1:-1]
    return text.encode() in body or escaped.encode() in body


def judge(wanted, answer, login_page=None):
    """Judge one answer on its own: ok, LEAK, BLOCKED or UNCLEAR, with a reason."""
    status = answer.status
    if 200 <= status < 300:
        if wanted == "allow":
            if len(answer.body) >= MAX_BODY:
                return "UNCLEAR", "the answer is too large to search for private text"
            return "ok", ""
        return "LEAK", "should be refused, but the server did it"
    to_login = bool(login_page) and 300 <= status < 400 and urlsplit(answer.location).path == login_page
    if status in (401, 403, 404) or to_login:
        if wanted == "deny":
            return "ok", ""
        return "BLOCKED", "should be allowed, but the server refused"
    if 300 <= status < 400:
        return "UNCLEAR", f"redirect to {answer.location or 'nowhere'}; set login_page if that means refused"
    if status >= 500:
        return "UNCLEAR", "the server crashed, so this shows nothing about access"
    return "UNCLEAR", "the request was rejected for another reason; fix its body or values first"


def doubt_denials(rows, roles, results):
    """A refusal proves nothing when the same request, or the same login, never works."""
    works = {role: False for role in roles}
    for row in rows:
        for role, wanted in row.cells.items():
            if wanted == "allow" and results[row.line, role]["status"] in range(200, 300):
                works[role] = True
    for row in rows:
        allowed = [role for role, wanted in row.cells.items() if wanted == "allow"]
        row_works = any(results[row.line, role]["status"] in range(200, 300) for role in allowed)
        for role, wanted in row.cells.items():
            result = results[row.line, role]
            if wanted != "deny" or result["verdict"] != "ok":
                continue
            if allowed and not row_works:
                result.update(verdict="UNCLEAR", reason="refused, but nobody gets through, so the path may be wrong")
            elif roles[role].get("headers") and not works[role]:
                result.update(verdict="UNCLEAR", reason=f"refused, but {role} never gets in anywhere, so the login may be broken")


def run(rows, config, client, reset):
    roles, private = config["roles"], config["private"]
    results, notes, seen = {}, [], set()
    # A row that nobody has decided yet needs no values.
    requests = [(fill(row.path, config["values"]) if set(row.cells.values()) != {"?"} else "", row) for row in rows]
    # Reads go first and refusals go before permitted calls, so that a write cannot spoil them.
    requests.sort(key=lambda item: item[1].method not in READ_ONLY)
    writes = any(row.method not in READ_ONLY for row in rows)
    if reset:
        reset()
    for path, row in requests:
        for role, wanted in sorted(row.cells.items(), key=lambda cell: cell[1] != "deny"):
            if wanted == "?":
                results[row.line, role] = {"status": None, "verdict": "UNDECIDED", "reason": "nobody has decided this yet"}
                continue
            if reset and row.method not in READ_ONLY:
                reset()
            body = config["bodies"].get(f"{row.method} {row.path}")
            answer = client.send(row.method, path, roles[role].get("headers"), body)
            verdict, reason = judge(wanted, answer, config.get("login_page"))
            for number, (text, viewers) in enumerate(private.items(), 1):
                if contains(answer.body, text):
                    if role in viewers:
                        seen.add(text)
                    else:
                        verdict, reason = "LEAK", f"the answer contains private text {number}, which is not for {role}"
            results[row.line, role] = {"status": answer.status, "verdict": verdict, "reason": reason}
    if reset and writes:
        reset()
    doubt_denials(rows, roles, results)
    unseen = [number for number, text in enumerate(private, 1) if text not in seen]
    for number in unseen:
        notes.append(f"UNCLEAR: private text {number} never appeared for a role that may see it, so it guards nothing")
    if writes and not reset:
        notes.append("Note: no reset is set, so writes stay in the test data and can change later rows")
    for row in rows:
        if "allow" not in row.cells.values() and "deny" in row.cells.values():
            notes.append(f"Note: {row.method} {row.path} allows nobody, so a typo in the path would go unnoticed")
    return results, notes, bool(unseen)


# --- Report --------------------------------------------------------------------------


def show(rows, roles, results, notes):
    def cell(row, role):
        result = results.get((row.line, role))
        if result is None:
            return "-"
        return result["verdict"] + (f" {result['status']}" if result["status"] else "")

    table = [["ENDPOINT", *roles]]
    table += [[f"{row.method} {row.path}", *(cell(row, role) for role in roles)] for row in rows]
    widths = [max(len(line[i]) for line in table) for i in range(len(table[0]))]
    for line in table:
        print("  ".join(text.ljust(width) for text, width in zip(line, widths)).rstrip())
    order = ("LEAK", "BLOCKED", "UNCLEAR", "UNDECIDED")
    problems = [
        (row, role, results[row.line, role])
        for row in rows
        for role in row.cells
        if results[row.line, role]["verdict"] != "ok"
    ]
    problems.sort(key=lambda item: order.index(item[2]["verdict"]))
    if problems or notes:
        print()
    for row, role, result in problems:
        print(f"{result['verdict']}: {row.method} {row.path} as {role}: {result['reason']}")
    for note in notes:
        print(note)
    print()
    counts = {name: sum(item[2]["verdict"] == name for item in problems) for name in order}
    print(f"{len(results) - len(problems)} of {len(results)} cells proven", end="")
    print("".join(f", {count} {name}" for name, count in counts.items() if count))


def show_missing(missing, roles):
    print(f"\nNOT IN THE GRID: {len(missing)}. Add this table to the grid and decide each cell:\n")
    print("| Endpoint | " + " | ".join(roles) + " |")
    print("|---" * (len(roles) + 1) + "|")
    for endpoint in missing:
        print(f"| `{endpoint}` |" + " ? |" * len(roles))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default="denygrid.json", type=Path, help="default: denygrid.json")
    parser.add_argument("--grid", default="ACCESS.md", type=Path, help="default: ACCESS.md")
    parser.add_argument("--allow-host", action="append", default=[], metavar="HOST", help="a test server that is not this computer")
    parser.add_argument("--openapi", type=Path, metavar="FILE", help="also list the endpoints of this OpenAPI file (JSON) that the grid forgot")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # an old Windows console cannot print every role name
    try:
        rows, roles = parse_grid(args.grid.read_text(encoding="utf-8-sig"))
        config = parse_config(args.config.read_text(encoding="utf-8-sig"))
        strangers = [role for role in roles if role not in config["roles"]]
        if strangers:
            raise SetupError(f"add these grid columns to roles in the config: {', '.join(strangers)}")
        client = Client(check_host(config["base_url"], args.allow_host))
        missing = []
        if args.openapi:
            missing = find_missing(args.openapi.read_text(encoding="utf-8-sig"), rows, client.parts.path)
        reset = make_reset(config.get("reset"), client, args.config.resolve().parent)
        results, notes, unproven = run(rows, config, client, reset)
    except (SetupError, OSError, UnicodeDecodeError) as error:
        print(f"denygrid: {error}", file=sys.stderr)
        return 2
    if args.json:
        cells = [
            {"endpoint": f"{row.method} {row.path}", "role": role, "expected": wanted, **results[row.line, role]}
            for row in rows
            for role, wanted in row.cells.items()
        ]
        print(json.dumps({"cells": cells, "notes": notes, "missing": missing}, indent=2))
    else:
        show(rows, roles, results, notes)
        if missing:
            show_missing(missing, roles)
    verdicts = {result["verdict"] for result in results.values()}
    if verdicts & {"LEAK", "BLOCKED"}:
        return 1
    return 2 if unproven or missing or verdicts != {"ok"} else 0


if __name__ == "__main__":
    sys.exit(main())
