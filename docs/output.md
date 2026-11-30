# Output reference

Every command prints exactly one JSON object on stdout, on success and on failure. There is no other output format.

```jsonc
{
  "ok": true,
  "channel": "x",
  "action": "read",
  "input": {"posts": ["https://x.com/karpathy/status/1886192184808149383"]},
  "backend": "fxtwitter",
  "items": [
    {
      "id": "1886192184808149383",
      "url": "https://x.com/karpathy/status/1886192184808149383",
      "title": null,
      "author": "karpathy",
      "published_at": "2025-02-02T23:17:15Z",
      "text": "There's a new kind of coding I call \"vibe coding\", where…",
      "source": "fxtwitter",
      "engagement": {"likes": 38005, "reposts": 3837, "replies": 1501, "quotes": 2702, "views": 8305723},
      "raw": { /* the backend's own record */ }
    }
  ],
  "meta": {
    "attempts": [{"backend": "fxtwitter", "outcome": "ok", "requests": 1, "ms": 193}],
    "sources": {},             // `check` only: one outcome per source
    "rejected": [],            // items dropped as a block page or the wrong post
    "failed": [],              // inputs of a multi-input command that could not be read
    "truncated": null,         // "request_cap" when a request limit stopped the command early
    "notes": []                // remarks from the source, and the update notice below
  },
  "error": null                // or {"code": "…", "message": "…"}
}
```

When `x search` or `x timeline` reports `meta.truncated: "request_cap"`, a `warning` appears before `items`. The same line goes to stderr, so it remains visible with `| jq` or `> results.json`. For example: `Partial X search: returned 6 posts (limit 42); request cap reached.` Use `meta.truncated == "request_cap"` in scripts. The warning does not change the exit code. A capped result with zero posts does not establish that no posts matched.

When this fork's `main` has a newer version than the one running, `meta.notes` gains a line such as `rsrc 0.2.0+copper.2 is out and this is 0.2.0+copper.1. To update, run: uv tool install --force git+https://github.com/astherath/research-sources`. `rsrc` reads `pyproject.toml` on GitHub at most once a day and keeps the answer in `~/.cache/rsrc/update.json`. A check that fails adds nothing and changes no result. Set `RSRC_NO_UPDATE_CHECK=1` to turn it off.

Every item has the same nine fields. Unavailable fields are `null`.

| Exit | Meaning | `error.code` |
|---|---|---|
| `0` | No error, at least one item | none |
| `66` | No error, zero items | none |
| `2` | Bad arguments or setup | `usage`, `config` |
| `1` | Runtime failure. Items read so far stay in `items` | `auth_failed`, `rate_limited`, `blocked`, `url_mismatch`, `not_found`, `upstream_error`, `network_error`, `timeout` |
