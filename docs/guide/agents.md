# AI Agents

An agent with a DuckDB tool can use every source without reading these docs: it searches for a function,
reads its arguments, and runs a query that is known to work.

```sql
LOAD opendata;
FROM opendata_search('public housing in Houston');        -- best functions first, each with an `example`
FROM opendata_describe('hud_public_housing');             -- arguments (limits, examples) and columns
FROM hud_public_housing('-95.6,29.6,-95.2,29.9') LIMIT 10; -- the example, then change its arguments
```

- [`opendata_search`](/functions/core#opendata-search) returns `usage`, a runnable `example`, `needs_key` and
  `auth_secret`, so one query is enough to make the first call.
- An argument outside its limits fails before any request, with a message that names the argument and its
  limits. A source's own error comes back with its HTTP status, with keys masked.
- [`/llms.txt`](https://am2222.github.io/duckdb-opendata/llms.txt) describes the workflow, the rules (bbox
  order, filtering at the source, credentials, attribution) and every function with an example, in one file,
  following the [llms.txt](https://llmstxt.org) convention. Point an agent at it, or put it in its context.

## Credentials

A function with `needs_key` true needs the user's API key. The agent should ask for it and run the
`auth_secret` statement with it (after `LOAD httpfs;`), which stores the key in a DuckDB secret for the
session, so it never appears in later queries. See [API Keys](/guide/api-keys).
