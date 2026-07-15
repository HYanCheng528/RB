from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class SourceError(RuntimeError):
    pass


@dataclass
class HttpClient:
    timeout: int = 20
    retries: int = 1

    def json(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: Any | None = None,
        retries: int | None = None,
    ) -> Any:
        merged_headers = {
            "Accept": "application/json",
            "User-Agent": "RobinhoodFlapLauncher/0.1",
            **(headers or {}),
        }
        payload: bytes | None = None
        if body is not None:
            payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
            merged_headers["Content-Type"] = "application/json"
        attempts = self.retries if retries is None else retries

        curl = shutil.which("curl.exe") or shutil.which("curl")
        if curl:
            command = [
                curl,
                "--silent",
                "--show-error",
                "--location",
                "--fail-with-body",
                "--compressed",
                "--connect-timeout",
                str(min(6, self.timeout)),
                "--max-time",
                str(self.timeout),
            ]
            if attempts:
                command.extend(["--retry", str(attempts), "--retry-all-errors"])
            if method != "GET":
                command.extend(["--request", method])
            for key, value in merged_headers.items():
                command.extend(["--header", f"{key}: {value}"])
            if payload is not None:
                command.extend(["--data-binary", "@-"])
            command.append(url)
            try:
                result = subprocess.run(
                    command,
                    input=payload.decode("utf-8") if payload is not None else None,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=self.timeout * (attempts + 1) + 8,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise SourceError(f"request timed out for {url}") from exc
            if result.returncode != 0:
                detail = result.stderr.strip() or f"curl exit {result.returncode}"
                raise SourceError(f"request failed for {url}: {detail}")
            try:
                return json.loads(result.stdout)
            except json.JSONDecodeError as exc:
                raise SourceError(f"invalid JSON returned by {url}") from exc

        request = Request(url, data=payload, headers=merged_headers, method=method)
        last_error: Exception | None = None
        for attempt in range(attempts + 1):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < attempts:
                    time.sleep(0.4 * (2**attempt))
        raise SourceError(f"request failed for {url}: {last_error}") from last_error
