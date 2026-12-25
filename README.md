# Denygrid

**Find out whether your API really says no.**

Bob changes a number in the address and reads Alice's order, because nobody wrote the check. Bugs like this are number one in both the [OWASP Top 10](https://owasp.org/Top10/2025/) and the [OWASP list for APIs](https://owasp.org/API-Security/editions/2023/en/0x11-t10/). They are hard to see in a review, because the faulty line is the one that is missing.

Denygrid writes down who may do what in a small table, then calls **every endpoint as every role** on your test server and shows each cell where the server disagrees.

It is one Python file without dependencies, plus an open [Agent Skill](https://agentskills.io) that teaches an AI agent to fill in the table, run it, and fix what it finds. It works with any backend that speaks HTTP.

## See it work

The rules, in `ACCESS.md`:

```markdown
| Endpoint | anonymous | alice | bob | admin | Note |
|---|---|---|---|---|---|
| `GET /products` | allow | allow | allow | allow | The catalogue is public |
| `GET /orders` | deny | allow | allow | allow | Customers only see their own orders |
| `GET /orders/{alice_order}` | deny | allow | deny | allow | Only the owner and admins |
| `DELETE /users/{other_user}` | deny | deny | deny | allow | Admins only |
```

The result, on a demo shop with three planted bugs:

```text
ENDPOINT                    anonymous  alice     bob       admin
GET /products               ok 200     ok 200    ok 200    ok 200
GET /orders                 ok 401     ok 200    LEAK 200  ok 200
GET /orders/{alice_order}   ok 401     ok 200    LEAK 200  ok 200
DELETE /users/{other_user}  ok 401     LEAK 204  LEAK 204  ok 204

LEAK: GET /orders as bob: the answer contains private text 1, which is not for bob
LEAK: GET /orders/{alice_order} as bob: the answer contains private text 1, which is not for bob
LEAK: DELETE /users/{other_user} as alice: should be refused, but the server did it
LEAK: DELETE /users/{other_user} as bob: should be refused, but the server did it

12 of 16 cells proven, 4 LEAK
```

Look at `GET /orders`. It answers 200 for Bob, and that is correct. But the list contains Alice's order, so a test that only looks at the status code passes.

Try it yourself:

```bash
git clone https://github.com/mfinjeong/denygrid
cd denygrid/examples/leaky-shop
python3 server.py                                          # first terminal
python3 ../../skills/access-grid/scripts/denygrid.py       # second terminal, same folder
```

Start the server with `--fixed` to see all 16 cells pass.

## Find the endpoint that everybody forgot

Give it your API description and it also lists what the grid does not cover yet. It prints a table that you can paste:

```bash
python3 denygrid.py --openapi openapi.json
```

```text
NOT IN THE GRID: 1. Add this table to the grid and decide each cell:

| Endpoint | anonymous | alice | bob | admin |
|---|---|---|---|---|
| `POST /test/reset` | ? | ? | ? | ? |
```

The run does not pass until the grid is complete, so nobody can add an endpoint without deciding who may call it.

## Install

**As a skill for your AI agent** (needs Node.js, and picks the right folder for your agent):

```bash
npx skills add mfinjeong/denygrid
```

Or copy the folder `skills/access-grid` into the skills folder of your agent:

| Agent | Project folder |
|---|---|
| Codex, Cursor, Gemini CLI, GitHub Copilot, OpenCode, and most others | `.agents/skills/` |
| Claude Code | `.claude/skills/` |

Then ask in your own words:

```text
Can one customer open another customer's data in this API?
Check that every admin endpoint refuses normal users.
I added three endpoints. Update the access grid and test them.
```

**Without an agent:** copy [`denygrid.py`](skills/access-grid/scripts/denygrid.py) into your project. It needs Python 3.9 or newer.

## Set it up

1. Write `ACCESS.md` with `allow`, `deny`, or `?` in each cell.
2. Write `denygrid.json` with the address of the test server and a login for each role. The [demo config](examples/leaky-shop/denygrid.json) is a good start.
3. Start your test server and run `python3 denygrid.py`.

Every key and option is in [the format reference](skills/access-grid/references/format.md).

**In GitHub Actions,** after the step that starts your server:

```yaml
- run: python3 denygrid.py
  env:
    ALICE_TOKEN: ${{ secrets.TEST_ALICE_TOKEN }}
```

The command ends with 0 when every cell is proven, 1 when a role gets too much or too little, and 2 when something could not be proven.

## Why you can trust a pass

A tool like this is dangerous when it says "refused" for the wrong reason. Denygrid does not count a refusal when:

- nobody gets through on that row, because the path may be wrong
- that role never gets in anywhere, because its login may be broken
- the server crashed, or rejected the request for another reason, such as a bad body

Those cells are `UNCLEAR`, and the run does not pass.

## Limits

- It sends real writes and deletes. It refuses every host except your own computer until you name one with `--allow-host`. Only use it on a test server that you may use.
- An API that answers 200 with an error inside, as GraphQL does, looks like a leak.
- It proves only the endpoints in your grid, and only access. `--openapi` finds endpoints that your API description lists, not hidden ones. It is not a full security review.

## Develop

```bash
python3 -m unittest discover -s tests
```

The tests start the demo shop on a free port. They need no packages and no network.

## License

[MIT](LICENSE)
