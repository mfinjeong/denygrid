# File formats

## The grid: `ACCESS.md`

A normal Markdown file. The script reads every table whose first header is `Endpoint` and ignores the rest, so you can add headings and text, and split a large API into several tables.

- **First column:** method and path, such as `GET /orders/{alice_order}`. Backticks are optional. Methods: GET, HEAD, OPTIONS, POST, PUT, PATCH, DELETE.
- **Role columns:** `allow`, `deny`, or `?`. Each role must exist in the config.
- **`Note` column:** optional and free text. Do not use the character `|` in it.
- **Query strings** belong to the path: `GET /search?user={alice_id}`.

The same method and path can appear once.

## The config: `denygrid.json`

| Key | Needed | Meaning |
|---|---|---|
| `base_url` | yes | Where the test server runs. A path at the end, such as `/api/v1`, is put before every endpoint. |
| `roles` | yes | Role name → `{"headers": {...}}`, or `{}` for a visitor without a login. Cookies go in a `Cookie` header. |
| `values` | for placeholders | Placeholder name → value. The value is escaped, so it cannot change the path. |
| `bodies` | for writes | `"POST /orders"` → JSON body. Use the exact endpoint text from the grid. |
| `private` | recommended | Text that exists in the test data → list of roles that may see it. Use a unique text, not a common word. |
| `reset` | for writes | `"POST /test/reset"`, or a command as a list such as `["make", "seed"]`. The command runs in the folder of the config. |
| `login_page` | sometimes | Path such as `/login`. A redirect to it then counts as a refusal. |

`${NAME}` anywhere in a value is replaced with that environment variable. The run stops when the variable is missing or empty.

## Options

| Option | Meaning |
|---|---|
| `--grid FILE` | Another grid file |
| `--config FILE` | Another config file |
| `--allow-host HOST` | Permits one host that is not this computer. Only for a test server that you may use. |
| `--openapi FILE` | Also lists the endpoints of an OpenAPI 3 or Swagger 2 file that the grid does not cover. The run then ends with 2. JSON only. |
| `--json` | Prints the result as JSON: `cells` with endpoint, role, expected, status, verdict, reason, then `notes` and `missing` |

`--openapi` compares full paths: the first server path of the file plus its endpoint, against the path of `base_url` plus your row. `GET /orders/{alice_order}` covers `GET /orders/{id}`, but not `GET /orders/export`. When everything is reported as missing, the two base paths differ.

## How answers are judged

| Answer | Cell says `allow` | Cell says `deny` |
|---|---|---|
| 2xx | ok | LEAK |
| 401, 403, 404, or a redirect to `login_page` | BLOCKED | ok |
| Another redirect, another 4xx, or 5xx | UNCLEAR | UNCLEAR |
| Private text that this role may not see | LEAK | LEAK |

Three results are taken back to `UNCLEAR`, because they would be a false pass:

- a refusal on a row where no allowed role gets through
- a refusal for a role whose login never works on any row
- a private text that never appears for a role that may see it

## Order of the run

1. The reset runs once.
2. GET, HEAD, and OPTIONS rows run first.
3. Writes run after that, with a reset before each one.
4. Inside a row, `deny` cells run before `allow` cells.
5. The reset runs once more, so the test data is clean again.

Requests go out one at a time. The script does not follow redirects, does not use a proxy, waits 15 seconds for an answer, and never prints headers.
