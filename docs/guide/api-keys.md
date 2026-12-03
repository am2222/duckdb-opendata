# API Keys

Most sources are public. A few, such as [Road511](/sources/road511), need an API key, a token or a username
and password. The [Catalog](/catalog) marks them **needs key**, and so does DuckDB:

```sql
SELECT macro, auth, auth_scope, auth_secret FROM opendata_catalog() WHERE auth IS NOT NULL;
```
```
┌──────────────────┬──────────────────┬──────────────────────────┬────────────────────────────────────────────────────────┐
│      macro       │       auth       │        auth_scope        │                      auth_secret                       │
├──────────────────┼──────────────────┼──────────────────────────┼────────────────────────────────────────────────────────┤
│ road511_events   │ header X-API-Key │ https://api.road511.com/ │ CREATE SECRET road511 (TYPE http, EXTRA_HTTP_HEADERS … │
│ road511_features │ header X-API-Key │ https://api.road511.com/ │ CREATE SECRET road511 (TYPE http, EXTRA_HTTP_HEADERS … │
└──────────────────┴──────────────────┴──────────────────────────┴────────────────────────────────────────────────────────┘
```

- `auth`: how the credential is sent: `header <name>`, `bearer token`, `username and password`, or
  `query parameter <name>`.
- `auth_scope`: the URL prefix a DuckDB secret must be scoped to.
- `auth_secret`: the `CREATE SECRET` statement to run, with `your-key` to replace.

Each function's reference page shows the same in its **Authentication** section.

There are two ways to give a function its credential: store it once in a **DuckDB secret**, or pass it as an
**argument** on each call. A credential left out is not sent, and the source answers `HTTP 401 Unauthorized`.

## Store it in a DuckDB secret (recommended)

A secret is created once and sent with every request to the URLs under its `SCOPE`. Queries then leave the
credential out, so it never appears in query text, query logs or the CLI history:

```sql
LOAD httpfs;   -- the http secret type comes from httpfs

CREATE SECRET road511 (
    TYPE http,
    EXTRA_HTTP_HEADERS MAP {'X-API-Key': 'your-key'},
    SCOPE 'https://api.road511.com/'
);

SELECT title, severity, start_time
FROM road511_events(jurisdiction := 'TX', type := 'closure')
LIMIT 5;
```

**The name is yours to choose.** DuckDB does not look a secret up by name: for each request it uses the
`http` secret whose `SCOPE` is the longest prefix of the URL. The name only lets you find the secret again
(`duckdb_secrets()`, `DROP SECRET`). What has to be right is the **header** and the **scope**: copy them from
`auth_secret`.

The three kinds of credential, as secrets:

```sql
-- an API key in a header (auth: header X-API-Key)
CREATE SECRET road511 (TYPE http, EXTRA_HTTP_HEADERS MAP {'X-API-Key': 'your-key'}, SCOPE 'https://api.road511.com/');

-- a token (auth: bearer token): sent as Authorization: Bearer <token>
CREATE SECRET my_api (TYPE http, BEARER_TOKEN 'your-token', SCOPE 'https://api.example.com/');

-- a username and password (auth: username and password): HTTP Basic authentication
CREATE SECRET my_login (TYPE http,
    EXTRA_HTTP_HEADERS MAP {'Authorization': 'Basic ' || to_base64(encode('your-user:your-password'))},
    SCOPE 'https://api.example.com/');
```

- **`CREATE SECRET` lasts for the session.** `CREATE PERSISTENT SECRET` is stored in
  `~/.duckdb/stored_secrets` and loaded in every later session. That file is not encrypted: protect it
  like any other credentials file.
- **Read the key from the environment** in the DuckDB CLI, so it is never typed into a query:
  ```sql
  CREATE SECRET road511 (TYPE http, EXTRA_HTTP_HEADERS MAP {'X-API-Key': getenv('ROAD511_API_KEY')},
                         SCOPE 'https://api.road511.com/');
  ```
  `getenv` exists in the CLI only. From Python, pass the key as a parameter (below).
- **Check, list and remove secrets.** Listing shows the credential as `redacted`:
  ```sql
  FROM which_secret('https://api.road511.com/api/v1/events', 'http');   -- which secret a URL uses
  SELECT name, scope, persistent FROM duckdb_secrets();
  DROP SECRET road511;               -- DROP PERSISTENT SECRET for a persistent one
  ```

::: warning With the SQL macros, prefer arguments
Without the extension (`dist/opendata.sql` over `http_client`), DuckDB 2.0.1 sends a secret's headers
twice, e.g. `Authorization: Basic x,Basic x`. An API that reads the first value works (Road511 does), but
one that checks the whole header rejects it: username/password logins fail. With the SQL macros, pass
credentials as arguments. The extension sends a secret's headers once.
:::

A secret can't help when an API takes its key as a query parameter (`auth: query parameter key`): pass the
argument then.

## Pass it as an argument

Every function that needs a credential has optional arguments for it: `api_key` (or the recipe's name for
it), or `username` and `password`. Their values are sent with every request and override a secret:

```sql
SELECT count(*) FROM road511_features('cameras', jurisdiction := 'TX', api_key := 'your-key');
FROM my_api_items(username := 'your-user', password := 'your-password');
```

A literal credential stays in the query text, so keep it out of saved queries and shared notebooks. Other
ways to fill the argument:

```sql
-- DuckDB CLI: from an environment variable
FROM road511_events(jurisdiction := 'TX', api_key := getenv('ROAD511_API_KEY'));

-- any client: from a variable set once per session
SET VARIABLE road511_key = 'your-key';
FROM road511_events(jurisdiction := 'TX', api_key := getvariable('road511_key'));
```

From Python, bind it as a parameter, so it is never part of the SQL text:

```python
import os
import duckdb

con = duckdb.connect()
con.execute("LOAD opendata")
rows = con.execute(
    "FROM road511_events(jurisdiction := 'TX', api_key := ?)", [os.environ["ROAD511_API_KEY"]]
).fetchall()
```

or create the secret from Python the same way:

```python
con.execute("LOAD httpfs")
con.execute(
    "CREATE SECRET road511 (TYPE http, EXTRA_HTTP_HEADERS MAP {'X-API-Key': ?}, SCOPE 'https://api.road511.com/')",
    [os.environ["ROAD511_API_KEY"]],
)
```

## When the credential is wrong

The source's own error comes back:

```
Invalid Input Error: opendata: HTTP 401 Unauthorized from https://api.road511.com/api/v1/events?jurisdiction=TX&limit=100:
{"error":"invalid, expired, or revoked API key"}
```

- `API key required` means no key was sent: the argument is NULL and no secret's scope matches the URL.
  Check it with `which_secret`.
- A key sent as a query parameter is shown as `***` in these messages.
- A plan can limit what a key may ask for. Road511's Free plan, for one, answers `403` until the query names
  a `jurisdiction`; the message says what to add.

To add a source that needs a credential, see [Writing Recipes](/guide/writing-recipes#an-api-that-needs-a-key).
