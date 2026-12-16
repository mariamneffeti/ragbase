from __future__ import annotations

import os
import sys
import urllib.request


def main() -> int:
    port = os.environ.get("PORT", "8000")
    url = os.environ.get(
        "HEALTHCHECK_URL", f"http://127.0.0.1:{port}/live"
    )
    timeout = float(os.environ.get("HEALTHCHECK_TIMEOUT_SECONDS", "3"))
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            if 200 <= response.status < 300:
                return 0
            print(
                f"Healthcheck failed: HTTP {response.status} from {url}",
                file=sys.stderr,
            )
            return 1
    except Exception as exc:
        print(f"Healthcheck failed for {url}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
