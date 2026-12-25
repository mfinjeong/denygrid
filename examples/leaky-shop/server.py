"""A tiny shop API with three planted access bugs. Demo only: never deploy it.

python server.py            run with the bugs
python server.py --fixed    run without them
"""

import argparse
import copy
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Made-up logins for the demo.
TOKENS = {"alice-token": "alice", "bob-token": "bob", "admin-token": "admin"}
SEED = {
    "orders": {
        "1": {"id": "1", "owner": "alice", "note": "Gift for Mum, hide the receipt"},
        "2": {"id": "2", "owner": "bob", "note": "Leave at the back door"},
    },
    "users": {"alice": {}, "bob": {}, "carol": {}},
}


class Shop(BaseHTTPRequestHandler):
    def reply(self, status, data=None):
        body = b"" if data is None else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_call(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        shop, fixed = self.server, self.server.fixed
        if (self.command, self.path) == ("POST", "/test/reset"):
            shop.data = copy.deepcopy(SEED)
            return self.reply(204)
        if (self.command, self.path) == ("GET", "/products"):
            return self.reply(200, ["tea", "coffee"])

        user = TOKENS.get(self.headers.get("Authorization", "").replace("Bearer ", "", 1))
        if user is None:
            return self.reply(401, {"error": "log in first"})
        admin = user == "admin"
        orders, users = shop.data["orders"], shop.data["users"]

        if (self.command, self.path) == ("GET", "/orders"):
            # Bug 1: the list ignores who is asking.
            return self.reply(200, [o for o in orders.values() if admin or not fixed or o["owner"] == user])

        order = re.fullmatch(r"/orders/(\w+)", self.path)
        if order and self.command == "GET":
            found = orders.get(order[1])
            # Bug 2: a valid login is enough to read any order.
            if not found or (fixed and not admin and found["owner"] != user):
                return self.reply(404, {"error": "no such order"})
            return self.reply(200, found)

        target = re.fullmatch(r"/users/(\w+)", self.path)
        if target and self.command == "DELETE":
            # Bug 3: the admin check is missing.
            if fixed and not admin:
                return self.reply(403, {"error": "admins only"})
            return self.reply(204 if users.pop(target[1], None) is not None else 404)
        return self.reply(404, {"error": "no such page"})

    do_GET = do_POST = do_DELETE = handle_call

    def log_message(self, *args):
        pass


def make_server(port=8099, fixed=False):
    server = ThreadingHTTPServer(("127.0.0.1", port), Shop)
    server.fixed, server.data = fixed, copy.deepcopy(SEED)
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixed", action="store_true")
    parser.add_argument("--port", type=int, default=8099)
    options = parser.parse_args()
    print(f"Shop API on http://127.0.0.1:{options.port} (stop with Ctrl+C)")
    try:
        make_server(options.port, options.fixed).serve_forever()
    except KeyboardInterrupt:
        pass
