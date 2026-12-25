---
name: access-grid
description: Tests whether an API really refuses the people it should refuse. Writes down who may call each endpoint, calls every endpoint as every role on a local test server, and reports each role that gets too much or too little. Use when adding or reviewing endpoints, roles, permissions, admin pages, sharing, or multi-tenant data, when asked "can user A see user B's data", "are my endpoints protected", or "check for IDOR / BOLA / broken access control", and before releasing a backend with logins. Works with any language or framework that speaks HTTP. Not for finding other kinds of security holes, load testing, or scanning servers that belong to someone else.
license: MIT
compatibility: Any agent that can read files and run commands. The bundled script needs Python 3.9+ (standard library only) and a running local or test server.
metadata:
  version: "0.2.0"
---

# Access Grid

Prove who can do what in an API by calling it, instead of reading the code and hoping.

Code review misses access bugs because the bug is usually a line that is **not** there. A grid makes the missing line visible: one row for each endpoint, one column for each role, and a real request behind every cell.

## Ground rules

1. **Never guess a permission.** If the code, the docs, or the user does not say who may do something, write `?` and ask. What the code does today is not proof of what it should do.
2. **Only test servers.** The run sends real writes and deletes. Use a local server with made-up data. Use another host only when the user says that it is a test server they may use.
3. **Never edit the grid to make a run pass.** The grid is the rule and the code is the suspect. Change a cell only when the user confirms that the rule itself was wrong.
4. **`UNCLEAR` is not a pass.** Fix the setup until the cell is proven, or report it as not proven.
5. **Keep secrets out of files and chat.** Put real tokens in environment variables and write `${NAME}` in the config.

## Steps

### 1. List every endpoint

Take the list from the running application, not from memory. Most frameworks can print it:

| Framework | Command or place |
|---|---|
| Django | `python manage.py show_urls` (needs django-extensions), or the `urls.py` files |
| Flask | `flask routes` |
| FastAPI | `/openapi.json` on the running server |
| Rails | `bin/rails routes` |
| Laravel | `php artisan route:list` |
| Spring Boot | `/actuator/mappings`, when it is switched on |
| Express, Hono, Go, and others | Search the code for route registrations, including mounted routers |

If there is an OpenAPI or Swagger file, save it as JSON and pass it in step 5 with `--openapi FILE`. The script then lists every endpoint that the grid does not cover and prints ready rows full of `?`. Many frameworks leave routes out of that file, so compare it with the route list too.

Include old versions, exports, uploads, webhooks, and admin routes. A forgotten endpoint is where the bug is.

### 2. Choose the roles

Use at least these, because each one catches a different bug:

- **anonymous:** finds an endpoint without a login check
- **two ordinary users with the same role,** such as alice and bob: finds a user who can open another user's data
- **each higher role,** such as admin
- **a user from another company,** when the app keeps several customers apart

One ordinary user is never enough. With only alice, "alice can read order 1" looks correct even when everybody can.

### 3. Write the grid

Create `ACCESS.md` in the project. The user reads and approves this file, so keep it readable:

```markdown
| Endpoint | anonymous | alice | bob | admin | Note |
|---|---|---|---|---|---|
| `GET /orders` | deny | allow | allow | allow | Customers only see their own orders |
| `GET /orders/{alice_order}` | deny | allow | deny | allow | Only the owner and admins |
| `DELETE /users/{other_user}` | deny | deny | deny | allow | Admins only |
| `GET /orders/export` | deny | ? | ? | allow | Ask: may customers export? |
```

Name each placeholder after its owner (`{alice_order}`, not `{id}`), so that every cell has one clear answer. Then ask the user about all `?` cells in one message.

### 4. Connect it to the test server

Create `denygrid.json` next to the grid:

```json
{
  "base_url": "http://127.0.0.1:8000",
  "roles": {
    "anonymous": {},
    "alice": {"headers": {"Authorization": "Bearer ${ALICE_TOKEN}"}},
    "bob": {"headers": {"Authorization": "Bearer ${BOB_TOKEN}"}},
    "admin": {"headers": {"Authorization": "Bearer ${ADMIN_TOKEN}"}}
  },
  "values": {"alice_order": "1", "other_user": "carol"},
  "private": {"Gift for Mum": ["alice", "admin"]},
  "reset": ["make", "seed-test-data"]
}
```

- **`private`** catches lists and searches that answer 200 for everybody but contain the wrong rows. Put a unique text in alice's test data and name the roles that may see it.
- **`reset`** restores the test data before each write. Without it, the first delete that works makes every later one fail.

All keys are described in [references/format.md](references/format.md).

### 5. Run it

`<skill>` is the folder that holds this file. Run from the folder with the two files:

```bash
python3 <skill>/scripts/denygrid.py
```

| Exit code | Meaning |
|---|---|
| 0 | Every cell is proven |
| 1 | At least one `LEAK` or `BLOCKED` |
| 2 | Something is not proven, or the setup is wrong |

### 6. Act on each verdict

| Verdict | Meaning | What to do |
|---|---|---|
| `ok` | The server did what the grid says | Nothing |
| `LEAK` | A role got in, or saw private text | Read the handler, confirm the cause, fix it on the server |
| `BLOCKED` | A role that should get in was refused | Check the login and the values first, then the code |
| `UNCLEAR` | The answer proves nothing | Follow the reason in the report, usually a wrong path, body, or login |
| `UNDECIDED` | The cell is still `?` | Ask the user |
| `NOT IN THE GRID` | The OpenAPI file has an endpoint without a row | Paste the printed table into `ACCESS.md` and settle each `?` |

Fix leaks where the data is read, for example by adding the owner to the query. Hiding a button or checking in the browser fixes nothing. When one handler leaks, look for the same pattern in its neighbours.

Run the whole grid again after a fix. A fix for one role often blocks another.

### 7. Keep it

Commit `ACCESS.md` and `denygrid.json`, and run the command in the project's automatic checks, with `--openapi` when there is such a file. A new endpoint without a row then fails the check. Add a row in the same change as each new endpoint.

## Traps that look like a pass

- **404 because the path is wrong.** The script marks a refusal `UNCLEAR` when nobody gets through on that row. A row where every cell is `deny` cannot be checked this way, so check its path by hand.
- **401 because the test token expired.** The script marks this too, as long as the role has at least one `allow` cell. Give every role one.
- **400 because the body is wrong.** Validation often runs before the access check. Send a valid body through `bodies`.
- **200 with somebody else's rows.** Only `private` can find this.
- **The same user twice.** Check that alice and bob are different accounts and that neither is secretly an admin.

## What it cannot see

- An API that answers 200 with an error inside, as GraphQL does, looks like a `LEAK`. Test those by hand.
- Access that depends on time, on amounts, or on the fields in a body needs its own test.
- A clean grid proves only the rows that are in it. Say so in the report.

## Report

Lead with the result, then keep this order:

1. **Leaks:** endpoint, role, what they got, the line that causes it, and the fix
2. **Blocked roles**
3. **Not proven:** each `UNCLEAR` and `UNDECIDED` cell, and what is needed to settle it
4. **Coverage:** how many cells are proven, and which endpoints are not in the grid

Never write "the API is secure". Write "these 16 cells are proven".
