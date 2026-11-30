# Instagram

`rsrc instagram read URL [--download DIR]` reads a public Instagram post, carousel, or reel. It accepts Instagram links with `/p/`, `/reel/`, `/reels/`, `/tv/`, or `/video/` paths. A handle before `/p/` or `/reel/` is optional. The command drops tracking parameters.

The command needs Copper running with its `copper` CLI on PATH. It reads Instagram's public preview, then sends the canonical post URL to the third-party FastDL site in a background Copper tab of its own, which it closes afterwards. You can stay signed out of Instagram. FastDL availability affects every read.

- The single item contains the shortcode, canonical URL, author handle, and public caption. The caption may be absent or shortened by Instagram.
- `raw.thumbnail` contains Instagram's preview image when supplied. `raw.media` contains the video and image links FastDL supplied. The links expire.
- Use `--download DIR` to save the files in a new folder under DIR with `curl` and get its absolute `raw.media[].path`. For a reel explanation, inspect the saved video. The command supplies no transcript, audio analysis, comments, or structured engagement counts.

## Request limits

Each read makes one Instagram metadata request and submits one URL to FastDL. Downloads make one request per returned media file. Each download is limited to 512 MiB and 180 seconds. The command stops on a refusal or rate limit.

`rsrc check instagram` reads one public post and resolves its media links. It downloads no files. Run it by name.

## Errors on Instagram

- `usage` or `url_mismatch` means you should verify the post address.
- `not_found` means the post or its media is missing or private.
- `blocked`, `rate_limited`, or `auth_failed` means you should stop Instagram reads for the session.
- `upstream_error` can mean FastDL showed an error or returned no media links. Report the failure if it repeats.
