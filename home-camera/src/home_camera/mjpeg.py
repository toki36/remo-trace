"""Read JPEG frames from an MJPEG (multipart/x-mixed-replace) stream."""

from __future__ import annotations

import base64
import http.client
from collections.abc import Iterator
from typing import BinaryIO
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class MjpegError(Exception):
    """The stream is not a valid MJPEG stream."""


class CameraError(Exception):
    """The camera connection failed or the stream ended."""


class CameraAuthError(CameraError):
    """The camera rejected the credentials (HTTP 401/403)."""


class CameraUnreachableError(CameraError):
    """The camera host could not be reached (DNS, refused, timeout)."""


class CameraRedirectError(CameraError):
    """The camera tried to redirect; credentials are never forwarded."""


class _NoRedirectHandler(HTTPRedirectHandler):
    """Refuse redirects so X-API-Key/Basic credentials never go to another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = build_opener(_NoRedirectHandler)


class _Reader:
    """Small buffered reader that can look for byte markers across reads."""

    def __init__(self, stream: BinaryIO, chunk_size: int = 8192) -> None:
        self._stream = stream
        self._chunk_size = chunk_size
        self._buffer = bytearray()
        self._eof = False

    def _fill(self) -> None:
        data = self._stream.read(self._chunk_size)
        if data:
            self._buffer.extend(data)
        else:
            self._eof = True

    def discard_until(self, marker: bytes) -> None:
        while True:
            index = self._buffer.find(marker)
            if index >= 0:
                del self._buffer[: index + len(marker)]
                return
            if self._eof:
                raise EOFError("stream ended before the next boundary")
            # Keep enough bytes to catch a marker split across reads.
            if len(self._buffer) > len(marker):
                del self._buffer[: -len(marker)]
            self._fill()

    def read_until(self, marker: bytes, keep_marker: bool = False) -> bytes:
        while True:
            index = self._buffer.find(marker)
            if index >= 0:
                data = bytes(self._buffer[:index])
                if keep_marker:
                    del self._buffer[:index]
                else:
                    del self._buffer[: index + len(marker)]
                return data
            if self._eof:
                if not self._buffer:
                    return b""
                data = bytes(self._buffer)
                self._buffer.clear()
                return data
            self._fill()

    def read_exact(self, size: int) -> bytes:
        while len(self._buffer) < size:
            if self._eof:
                raise EOFError("stream ended in the middle of a frame")
            self._fill()
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data


def parse_boundary(content_type: str) -> str | None:
    """Return the multipart boundary from a Content-Type value."""
    for part in content_type.split(";"):
        name, _, value = part.strip().partition("=")
        if name.lower() == "boundary" and value:
            return value.strip().strip('"')
    return None


def _parse_headers(blob: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in blob.decode("latin-1").split("\r\n"):
        name, separator, value = line.partition(":")
        if separator:
            headers[name.strip().lower()] = value.strip()
    return headers


def iter_jpeg_frames(stream: BinaryIO, boundary: str, chunk_size: int = 8192) -> Iterator[bytes]:
    """Yield JPEG frames from a multipart MJPEG response body.

    Supports both ``Content-Length`` frames (the common ESP32 layout) and
    frames terminated only by the next boundary.
    """
    if not boundary:
        raise MjpegError("MJPEG boundary is empty")
    marker = b"--" + boundary.encode("ascii", "strict")
    reader = _Reader(stream, chunk_size)

    while True:
        try:
            reader.discard_until(marker)
            rest = reader.read_until(b"\r\n").strip()
        except EOFError:
            return

        if rest.startswith(b"--"):
            return
        if rest:
            raise MjpegError(f"unexpected data after boundary: {rest[:40]!r}")

        try:
            headers = _parse_headers(reader.read_until(b"\r\n\r\n"))
        except EOFError:
            return

        length = headers.get("content-length")
        if length is not None:
            try:
                size = int(length)
            except ValueError as exc:
                raise MjpegError(f"invalid Content-Length: {length!r}") from exc
            if size <= 0:
                continue
            try:
                frame = reader.read_exact(size)
            except EOFError:
                return
        else:
            try:
                frame = reader.read_until(b"\r\n" + marker, keep_marker=True)
            except EOFError:
                return

        if frame.startswith(b"\xff\xd8"):
            yield frame


class MjpegCamera:
    """Opens an MJPEG URL and yields raw JPEG frames until the stream ends."""

    def __init__(
        self,
        url: str,
        *,
        timeout_seconds: float = 5.0,
        username: str | None = None,
        password: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self._url = url
        self._timeout = timeout_seconds
        self._username = username
        self._password = password
        self._api_key = api_key

    def _request(self) -> Request:
        request = Request(self._url, headers={"Accept": "multipart/x-mixed-replace"})
        if self._api_key:
            request.add_header("X-API-Key", self._api_key)
        if self._username is not None and self._password is not None:
            token = base64.b64encode(f"{self._username}:{self._password}".encode()).decode("ascii")
            request.add_header("Authorization", f"Basic {token}")
        return request

    def frames(self) -> Iterator[bytes]:
        try:
            with _opener.open(self._request(), timeout=self._timeout) as response:
                content_type = response.headers.get("Content-Type", "")
                if "multipart/x-mixed-replace" not in content_type.lower():
                    raise CameraError(f"unexpected Content-Type: {content_type!r}")
                boundary = parse_boundary(content_type)
                if not boundary:
                    raise CameraError("MJPEG boundary is missing from Content-Type")
                yield from iter_jpeg_frames(response, boundary)
        except CameraError:
            raise
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise CameraAuthError(f"camera rejected credentials (HTTP {exc.code})") from exc
            if 300 <= exc.code < 400:
                raise CameraRedirectError(f"camera redirect refused (HTTP {exc.code})") from exc
            raise CameraError(f"camera returned HTTP {exc.code}") from exc
        except (MjpegError, URLError, OSError, http.client.HTTPException, EOFError) as exc:
            raise CameraUnreachableError(str(exc)) from exc
