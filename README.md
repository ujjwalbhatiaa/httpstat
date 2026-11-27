# httpstat

A dependency-free Python CLI that checks HTTP(S) URLs and reports the status
code, redirect chain, final URL, content-type, content-length, and response
time for each URL. Pure standard library — no third-party packages.

## Installation

Requires Python 3.10 or newer. No dependencies to install.

```bash
git clone https://github.com/ujjwalbhatiaa/httpstat.git
cd httpstat
python3 -m httpstat https://example.com
```

## Usage

```
httpstat [options] URL [URL ...]
```

### Options

| Option | Description |
| --- | --- |
| `--method HEAD\|GET` | HTTP method to use (default: `GET`) |
| `--timeout SECONDS` | Request timeout in seconds (default: `10`) |
| `--no-follow` | Do not follow redirects; report the redirect target instead |
| `--max-redirects N` | Maximum redirects to follow (default: `10`) |
| `--json` | Print results as JSON instead of human-readable text |
| `--concurrency N` | Number of URLs to check in parallel (default: `5`) |
| `--version` | Print the version and exit |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Every URL returned a 2xx status |
| `1` | At least one URL failed or returned a 4xx/5xx status |
| `2` | Usage error (no URLs, invalid URL, bad flag value) |

## Examples

Check a single URL:

```bash
$ python3 -m httpstat https://example.com
https://example.com
  status: 200 OK
  content-type: text/html; charset=utf-8
  time: 84.2 ms
```

Check several URLs at once and see a redirect chain:

```bash
$ python3 -m httpstat https://github.com https://httpbin.org/redirect/2
https://github.com
  status: 200 OK
  content-type: text/html; charset=utf-8
  time: 210.5 ms

https://httpbin.org/redirect/2
  status: 200 OK
  redirects: 302 https://httpbin.org/redirect/2 -> 302 https://httpbin.org/relative-redirect/1
  final URL: https://httpbin.org/get
  content-type: application/json
  time: 340.1 ms
```

Inspect a redirect without following it:

```bash
$ python3 -m httpstat --no-follow https://httpbin.org/redirect/1
https://httpbin.org/redirect/1
  status: 302 Found
  redirects: 302 https://httpbin.org/redirect/1
  time: 96.4 ms
```

Machine-readable output for scripts:

```bash
$ python3 -m httpstat --json https://example.com https://example.com/nope
[
  {
    "url": "https://example.com",
    "final_url": "https://example.com",
    "status": 200,
    "reason": "OK",
    "redirect_chain": [],
    "content_type": "text/html; charset=utf-8",
    "content_length": null,
    "elapsed_ms": 84.2,
    "error": null,
    "ok": true
  },
  {
    "url": "https://example.com/nope",
    "final_url": "https://example.com/nope",
    "status": 404,
    "reason": "Not Found",
    "redirect_chain": [],
    "content_type": "text/html; charset=utf-8",
    "content_length": null,
    "elapsed_ms": 91.7,
    "error": null,
    "ok": false
  }
]
```

Use it in a shell script — the exit code tells you whether everything is up:

```bash
if python3 -m httpstat --method HEAD https://example.com https://example.org; then
  echo "all up"
else
  echo "something is down"
fi
```

## Running the tests

The test suite uses only the standard library and runs a local throwaway
HTTP server, so it needs no internet access:

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
