# X with your own session

X post reads and replies use public sources and need no login. Search and timeline can run as your own X account through one of two backends: the X account signed in to Copper (`x-copper`), or a cookie pair (`x-graphql`).

All signed-in X backends act as your X account, including on timelines. Keep account volume low.

## Copper

Be signed in to x.com in Copper, with Copper running and its `copper` CLI on `PATH` (`copper setup cli`). There is nothing to export or connect: when Copper answers and no search order is set, `rsrc x search` and `rsrc x timeline` use it.

```sh
rsrc x search "Claude Code" --limit 5
rsrc x timeline OpenAI --limit 3
```

Each command opens one background Copper tab on `https://x.com/robots.txt`, a light page on X's own origin, runs X's web GraphQL requests from it, and closes the tab. The page supplies the CSRF header and Copper sends the session cookie, which never leaves the browser. The tab you are looking at is never read, moved or closed. One browser X command runs at a time: a second one waits its turn (up to two minutes). For one page, search counts two requests (the page load and the search) and timeline counts three.

If X shows a challenge or asks for verification, the command stops with `blocked`. Open x.com in Copper, complete the check yourself, then rerun. `rsrc check x --live-x` loads the same page once and confirms Copper has an X login, without calling X's API.

## Cookie pair

When Copper is not running and no search order is set, search and timeline use the configured cookie pair (`x-graphql`), or FxTwitter if neither cookie is set. A partial pair is a configuration error.

Create the cookie file with mode 600 if it does not exist:

```sh
mkdir -p ~/.config/rsrc
install -m 600 /dev/null ~/.config/rsrc/x.env
```

Open the file in an editor. Add the `auth_token` and `ct0` cookies from a logged-in x.com browser session as two lines, `AUTH_TOKEN=…` and `CT0=…`. Typing the values into a shell command would leave them in your shell history.

- The `AUTH_TOKEN` and `CT0` environment variables win over the file. `RSRC_X_ENV` names another file.
- The file must be mode 600 or stricter, or the command stops with `config`.
- Cookie values never appear in output, error messages or files `rsrc` writes.
- X rotates the ID of its search query. `rsrc` caches the one that works in `~/.cache/rsrc/x-query-ids.json` (or under `$XDG_CACHE_HOME`). When every ID it knows is rejected, the error message says how to copy the current one from your browser.

## Search order

Set `RSRC_X_SEARCH` in the environment or in `~/.config/rsrc/x.env` to choose the backends `rsrc x search` tries, in order. The environment takes precedence over the env file. With neither set, the order is `x-copper` when Copper answers, else `x-graphql` when a cookie pair is configured, else `fxtwitter`.

| Search order | When to use it |
|---|---|
| `x-copper` | Use the X account signed in to Copper, even when a cookie pair is configured. Select it on its own. |
| `fxtwitter` | You want to search without logging in. FxTwitter's search is currently unavailable, so today this order fails with `upstream_error`. |
| `x-graphql,fxtwitter` | You want every search to start from the cookie pair, with FxTwitter second. |
| `fxtwitter,x-graphql` | You prefer public search and want to use your account only if FxTwitter has an upstream or network error. |
| `x-graphql` | Search directly with the configured cookie pair. |

Search tries the next backend only after `upstream_error` or `network_error`, within the same `--max-requests` budget. An empty result, a rate limit, or a cookie error ends the search. `meta.attempts` lists the backends that made requests in order. The result comes from the last backend that ran, unless it also failed with one of those two codes: then the first backend's error and posts are kept. `meta.notes` has the error of each other backend that ran. Pass `--backend x-copper`, `--backend fxtwitter` or `--backend x-graphql` to use only that backend for one search.

This build has no Ego Lite (`x-browser`) or Google Chrome (`x-chrome`) backend and no `rsrc x connect`: naming them is an error.
