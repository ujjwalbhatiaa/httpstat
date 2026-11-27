"""httpstat — check HTTP(S) URLs and report status, redirects and timing."""

from .cli import CheckResult, HttpStatError, check_url, check_urls, main

__version__ = "1.0.0"
__all__ = ["CheckResult", "HttpStatError", "check_url", "check_urls", "main", "__version__"]
