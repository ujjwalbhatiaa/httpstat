"""httpstat — check HTTP(S) URLs and report status, redirects and timing.

Pure standard library. The public entry point is :func:`main`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field

__version__ = "1.0.0"

DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_REDIRECTS = 10
DEFAULT_CONCURRENCY = 5

USER_AGENT = "httpstat/1.0 (+https://github.com/ujjwalbhatiaa/httpstat)"


class HttpStatError(Exception):
    """Raised for usage errors (exit code 2)."""


@dataclass
class RedirectStep:
    url: str
    status: int


@dataclass
class CheckResult:
    url: str
    final_url: str | None = None
    status: int | None = None
    reason: str | None = None
    redirect_chain: list = field(default_factory=list)
    content_type: str | None = None
    content_length: int | None = None
    elapsed_ms: float | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        """True when the check completed with a 2xx status."""
        return self.error is None and self.status is not None and 200 <= self.status < 300

    def to_dict(self) -> dict:
        data = asdict(self)
        data["redirect_chain"] = [asdict(step) for step in self.redirect_chain]
        data["ok"] = self.ok
        return data


class _ChainRecorder(urllib.request.HTTPRedirectHandler):
    """Records each redirect hop and caps the chain length."""

    def __init__(self, chain: list, max_redirects: int):
        super().__init__()
        self.chain = chain
        self.max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if len(self.chain) >= self.max_redirects:
            raise urllib.error.HTTPError(
                req.full_url, code, "too many redirects", headers, fp
            )
        self.chain.append(RedirectStep(url=req.full_url, status=code))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoFollowHandler(urllib.request.HTTPRedirectHandler):
    """Returns redirect responses as-is instead of following them.

    Raising an HTTPError carrying the redirect response is the reliable
    way to stop urllib here: returning None from redirect_request would
    make opener.open() return None instead of a response.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def _parse_content_length(headers) -> int | None:
    value = headers.get("Content-Length")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def check_url(
    url: str,
    method: str = "GET",
    timeout: float = DEFAULT_TIMEOUT,
    follow_redirects: bool = True,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
) -> CheckResult:
    """Check one URL and return a :class:`CheckResult`.

    ``url`` must include a scheme (``http://`` or ``https://``); a missing
    scheme raises :class:`ValueError`.
    """
    if "://" not in url:
        raise ValueError(f"invalid URL (missing scheme): {url!r}")
    scheme = url.split("://", 1)[0].lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme: {scheme!r}")

    chain: list = []
    if follow_redirects:
        redirect_handler = _ChainRecorder(chain, max_redirects)
    else:
        redirect_handler = _NoFollowHandler()
    opener = urllib.request.build_opener(redirect_handler)

    request = urllib.request.Request(
        url, method=method.upper(), headers={"User-Agent": USER_AGENT}
    )
    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            elapsed = (time.monotonic() - started) * 1000
            return CheckResult(
                url=url,
                final_url=response.geturl(),
                status=response.status,
                reason=response.reason,
                redirect_chain=chain,
                content_type=response.headers.get("Content-Type"),
                content_length=_parse_content_length(response.headers),
                elapsed_ms=round(elapsed, 1),
            )
    except urllib.error.HTTPError as exc:
        elapsed = (time.monotonic() - started) * 1000
        if not follow_redirects and 300 <= exc.code < 400:
            chain.append(RedirectStep(url=url, status=exc.code))
        return CheckResult(
            url=url,
            final_url=exc.geturl() if hasattr(exc, "geturl") else url,
            status=exc.code,
            reason=exc.reason,
            redirect_chain=chain,
            content_type=exc.headers.get("Content-Type") if exc.headers else None,
            content_length=_parse_content_length(exc.headers) if exc.headers else None,
            elapsed_ms=round(elapsed, 1),
        )
    except urllib.error.URLError as exc:
        elapsed = (time.monotonic() - started) * 1000
        reason = exc.reason
        message = str(reason) if reason is not None else str(exc)
        return CheckResult(
            url=url,
            final_url=url,
            redirect_chain=chain,
            elapsed_ms=round(elapsed, 1),
            error=message,
        )
    except (TimeoutError, OSError) as exc:
        elapsed = (time.monotonic() - started) * 1000
        return CheckResult(
            url=url,
            final_url=url,
            redirect_chain=chain,
            elapsed_ms=round(elapsed, 1),
            error=str(exc),
        )


def check_urls(
    urls: list,
    method: str = "GET",
    timeout: float = DEFAULT_TIMEOUT,
    follow_redirects: bool = True,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> list:
    """Check several URLs, preserving input order in the results."""
    if concurrency <= 1 or len(urls) <= 1:
        return [
            check_url(u, method, timeout, follow_redirects, max_redirects)
            for u in urls
        ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [
            pool.submit(check_url, u, method, timeout, follow_redirects, max_redirects)
            for u in urls
        ]
        return [f.result() for f in futures]


def format_text(result: CheckResult) -> str:
    """Render one result as human-readable text."""
    if result.error is not None:
        return f"{result.url}\n  ERROR: {result.error}"
    lines = [
        f"{result.url}",
        f"  status: {result.status} {result.reason or ''}".rstrip(),
    ]
    if result.redirect_chain:
        hops = " -> ".join(
            f"{step.status} {step.url}" for step in result.redirect_chain
        )
        lines.append(f"  redirects: {hops}")
    if result.final_url and result.final_url != result.url:
        lines.append(f"  final URL: {result.final_url}")
    if result.content_type:
        lines.append(f"  content-type: {result.content_type}")
    if result.content_length is not None:
        lines.append(f"  content-length: {result.content_length}")
    if result.elapsed_ms is not None:
        lines.append(f"  time: {result.elapsed_ms:.1f} ms")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="httpstat",
        description=(
            "Check HTTP(S) URLs and report status code, redirect chain, "
            "final URL, content-type, content-length and response time."
        ),
    )
    parser.add_argument("urls", nargs="*", help="URL(s) to check")
    parser.add_argument(
        "--method",
        choices=["HEAD", "GET"],
        default="GET",
        help="HTTP method to use (default: GET)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"request timeout in seconds (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--no-follow",
        action="store_true",
        help="do not follow redirects; report the redirect target instead",
    )
    parser.add_argument(
        "--max-redirects",
        type=int,
        default=DEFAULT_MAX_REDIRECTS,
        help=f"maximum redirects to follow (default: {DEFAULT_MAX_REDIRECTS})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print results as JSON instead of human-readable text",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help=f"number of URLs to check in parallel (default: {DEFAULT_CONCURRENCY})",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    return parser


def main(argv: list | None = None) -> int:
    """CLI entry point. Returns the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.urls:
        parser.error("at least one URL is required")
        return 2
    if args.timeout <= 0:
        parser.error("--timeout must be greater than 0")
        return 2
    if args.max_redirects < 0:
        parser.error("--max-redirects must be 0 or greater")
        return 2
    if args.concurrency < 1:
        parser.error("--concurrency must be 1 or greater")
        return 2

    try:
        results = check_urls(
            args.urls,
            method=args.method,
            timeout=args.timeout,
            follow_redirects=not args.no_follow,
            max_redirects=args.max_redirects,
            concurrency=args.concurrency,
        )
    except ValueError as exc:
        print(f"httpstat: error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        print("\n\n".join(format_text(r) for r in results))

    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
