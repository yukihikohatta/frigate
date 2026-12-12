"""Loopback web gateway for a native Windows Frigate installation."""

import argparse
import asyncio
import hashlib
import logging
import math
import os
import re
import signal
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, WSMsgType, web
from multidict import CIMultiDict
from yarl import URL

from frigate.const import BASE_DIR, RECORD_DIR

logger = logging.getLogger(__name__)

API = "http://127.0.0.1:5001"
EVENTS = "http://127.0.0.1:5002"
JSMPEG = "http://127.0.0.1:8082"
GO2RTC = "http://127.0.0.1:1984"
IDENTITY_HEADERS = ("Remote-User", "Remote-Role", "Remote-Groups", "Remote-Email", "Remote-Name")
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}
# Forward only request headers used by Frigate. Identity and forwarding headers
# always come from the gateway or the auth response, never the browser.
REQUEST_HEADERS = {
    "accept", "accept-encoding", "accept-language", "authorization",
    "content-encoding", "content-length", "content-type", "cookie",
    "if-match", "if-modified-since", "if-none-match", "if-range",
    "if-unmodified-since", "origin", "range", "referer", "user-agent",
    "x-csrf-token",
}
GO2RTC_WS = {"/live/mse/api/ws", "/live/webrtc/api/ws"}
GO2RTC_HTTP = {
    "/api/go2rtc/webrtc": ("POST", "/api/webrtc"),
    "/live/webrtc/webrtc.html": ("GET", "/webrtc.html"),
}
PUBLIC_API = {"/api/login", "/api/logout", "/api/auth/first_time_login"}
MEDIA_ROUTES = {"clips", "exports", "recordings"}
SEGMENT_NAME = re.compile(r"segment-(\d{1,6})-([0-9a-f]{16})\.ts")
INVALID_PATH_CHARS = re.compile(r'[<>:"\\|?*#\x00-\x1f\x7f]')
WINDOWS_DEVICES = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"),
}
CLIENT = web.AppKey("client", ClientSession)


def _path_parts(path: str) -> tuple[str, ...]:
    parts = tuple(path.strip("/").split("/")) if path.strip("/") else ()
    if not path.startswith("/") or any(
        not part
        or part.endswith((".", " "))
        or INVALID_PATH_CHARS.search(part)
        or part.split(".", 1)[0].rstrip().upper() in WINDOWS_DEVICES
        for part in parts
    ):
        raise web.HTTPBadRequest()
    return parts


def _local_file(root: Path, parts: Iterable[str]) -> Path | None:
    # Windows looks up names case-insensitively. Verify the actual components
    # match the ones passed through camera authorization, and reject junctions.
    path = root
    for part in parts:
        path = path / part
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if resolved.parts == path.parts and resolved.is_file():
        return resolved
    return None


def _response_headers(headers: CIMultiDict) -> CIMultiDict:
    excluded = HOP_HEADERS | {"x-accel-redirect"}
    for token in headers.get("Connection", "").split(","):
        excluded.add(token.strip().lower())
    return CIMultiDict((k, v) for k, v in headers.items() if k.lower() not in excluded)


class WindowsGateway:
    """Serve built web assets and relay requests to Frigate's local services."""

    def __init__(self, web_dir: Path, ffmpeg: str) -> None:
        self.web_dir = web_dir.resolve()
        self.media_dir = Path(BASE_DIR).resolve()
        self.recordings_dir = Path(RECORD_DIR).resolve()
        self.ffmpeg = ffmpeg
        self.segment_workers = asyncio.Semaphore(4)
        self.transcode_workers = asyncio.Semaphore(2)

    async def _authorize(
        self, request: web.Request, original_url: str, stream: bool
    ) -> tuple[CIMultiDict, CIMultiDict]:
        local_address = request.transport.get_extra_info("sockname")
        # /auth trusts requests on the configured internal port. Use the
        # actual socket so client headers cannot select that port.
        headers = {
            "X-Server-Port": str(local_address[1]),
            "X-Original-Method": request.method,
            "X-Original-URL": original_url,
            "X-Go2rtc-Stream-Proxy": "1" if stream else "0",
        }
        for name in ("Authorization", "Cookie"):
            if name in request.headers:
                headers[name] = request.headers[name]
        async with request.app[CLIENT].get(f"{API}/auth", headers=headers) as upstream:
            reply = CIMultiDict()
            for name in ("Set-Cookie", "Location", "WWW-Authenticate"):
                reply.extend((name, value) for value in upstream.headers.getall(name, ()))
            if upstream.status == 401:
                raise web.HTTPUnauthorized(headers=reply)
            if upstream.status == 403:
                raise web.HTTPForbidden(headers=reply)
            if not 200 <= upstream.status < 300:
                raise web.HTTPBadGateway()
            identity = CIMultiDict(
                (name, upstream.headers[name])
                for name in IDENTITY_HEADERS
                if name in upstream.headers
            )
            if not identity.get("Remote-Role") or not identity.get("Remote-User"):
                raise web.HTTPBadGateway()
            return identity, reply

    async def _relay_http(
        self, request: web.Request, upstream_url: str, identity: CIMultiDict, reply: CIMultiDict
    ) -> web.StreamResponse:
        headers = CIMultiDict(
            (k, v) for k, v in request.headers.items() if k.lower() in REQUEST_HEADERS
        )
        headers.update(identity)
        headers["X-Forwarded-For"] = request.remote or "127.0.0.1"
        headers["X-Forwarded-Host"] = request.host
        headers["X-Forwarded-Proto"] = request.scheme
        headers["X-Original-URL"] = request.raw_path
        if upstream_url.startswith(GO2RTC):
            headers.popall("Authorization", None)
            headers.popall("Cookie", None)

        async with request.app[CLIENT].request(
            request.method,
            URL(upstream_url, encoded=True),
            headers=headers,
            data=request.content if request.can_read_body else None,
            allow_redirects=False,
        ) as upstream:
            response_headers = _response_headers(upstream.headers)
            if "Set-Cookie" not in response_headers:
                response_headers.extend(reply)
            response = web.StreamResponse(status=upstream.status, headers=response_headers)
            await response.prepare(request)
            async for chunk in upstream.content.iter_chunked(128 * 1024):
                await response.write(chunk)
            return response

    async def _relay_socket(
        self, request: web.Request, upstream_url: str, identity: CIMultiDict, reply: CIMultiDict
    ) -> web.WebSocketResponse:
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc.lower() != request.host.lower():
            raise web.HTTPForbidden()
        protocols = tuple(
            item.strip()
            for item in request.headers.get("Sec-WebSocket-Protocol", "").split(",")
            if item.strip()
        )
        async with request.app[CLIENT].ws_connect(
            URL(upstream_url, encoded=True), headers=identity, protocols=protocols
        ) as upstream:
            socket = web.WebSocketResponse(
                protocols=(upstream.protocol,) if upstream.protocol else (),
                heartbeat=30,
            )
            socket.headers.extend(reply)
            await socket.prepare(request)

            async def forward(source, target) -> None:
                async for message in source:
                    if message.type == WSMsgType.TEXT:
                        await target.send_str(message.data)
                    elif message.type == WSMsgType.BINARY:
                        await target.send_bytes(message.data)

            tasks = [
                asyncio.create_task(forward(socket, upstream)),
                asyncio.create_task(forward(upstream, socket)),
            ]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await socket.close()
            return socket

    async def _serve_vod(
        self, request: web.Request, parts: tuple[str, ...], query: str,
        identity: CIMultiDict, reply: CIMultiDict,
    ) -> web.StreamResponse:
        filename = parts[-1]
        segment = SEGMENT_NAME.fullmatch(filename)
        if len(parts) < 3 or (filename not in ("master.m3u8", "index.m3u8") and not segment):
            raise web.HTTPNotFound()

        mapping = "/" + "/".join(quote(part, safe=",") for part in parts[:-1])
        async with request.app[CLIENT].get(
            URL(API + mapping + query, encoded=True),
            headers=identity,
            allow_redirects=False,
        ) as upstream:
            if upstream.status == 404:
                raise web.HTTPNotFound()
            if upstream.status == 403:
                raise web.HTTPForbidden()
            if upstream.status != 200:
                raise web.HTTPBadGateway()
            clips = (await upstream.json())["sequences"][0]["clips"]

        reply["Cache-Control"] = "no-store"
        if segment:
            index = int(segment[1])
            if index >= len(clips) or segment[2] != _clip_key(clips[index]):
                raise web.HTTPNotFound()
            return await self._stream_segment(request, clips[index], reply)

        lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
        if filename == "master.m3u8":
            lines.extend(("#EXT-X-STREAM-INF:BANDWIDTH=20000000", f"index.m3u8{query}"))
        else:
            durations = [clip["keyFrameDurations"][0] / 1000 for clip in clips]
            if not durations:
                raise web.HTTPNotFound()
            lines.extend((
                f"#EXT-X-TARGETDURATION:{math.ceil(max(durations))}",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-PLAYLIST-TYPE:VOD",
            ))
            for index, (clip, duration) in enumerate(zip(clips, durations, strict=True)):
                if index:
                    lines.append("#EXT-X-DISCONTINUITY")
                lines.extend((
                    f"#EXTINF:{duration:.3f},",
                    f"segment-{index}-{_clip_key(clip)}.ts{query}",
                ))
            lines.append("#EXT-X-ENDLIST")
        return web.Response(
            text="\n".join(lines) + "\n", content_type="application/vnd.apple.mpegurl", headers=reply
        )

    async def _stream_segment(
        self, request: web.Request, clip: dict, reply: CIMultiDict
    ) -> web.StreamResponse:
        try:
            relative = Path(clip["path"]).relative_to(self.recordings_dir)
        except ValueError as exc:
            raise web.HTTPNotFound() from exc
        parts = _path_parts("/" + relative.as_posix())
        recording = await asyncio.to_thread(_local_file, self.recordings_dir, parts)
        if recording is None:
            raise web.HTTPNotFound()
        reply["Content-Type"] = "video/mp2t"
        if request.method == "HEAD":
            return web.Response(headers=reply)

        # Keep the stored codecs for exports and other callers of the default
        # URL. Browsers without HEVC decoding request a compatible stream.
        input_options: tuple[str, ...] = ()
        output_options: tuple[str, ...] = ("-c", "copy")
        workers = self.segment_workers
        if request.query.get("compat") == "h264":
            workers = self.transcode_workers
            input_options = ("-threads", "2", "-filter_threads", "1")
            output_options = (
                "-vf",
                r"scale=w=min(iw\,1280):h=min(ih\,720):"
                "force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-c:v", "libx264", "-threads:v", "2", "-preset", "ultrafast",
                "-tune", "zerolatency", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "96k", "-ar", "48000", "-ac", "2",
            )

        async with workers:
            process = await asyncio.create_subprocess_exec(
                self.ffmpeg, "-v", "error", "-nostdin",
                *input_options,
                "-ss", f"{clip.get('clipFrom', 0) / 1000:.3f}", "-i", str(recording),
                "-t", f"{clip['keyFrameDurations'][0] / 1000:.3f}",
                "-map", "0:v:0", "-map", "0:a:0?", *output_options,
                "-f", "mpegts", "pipe:1", stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(60):
                    chunk = await process.stdout.read(128 * 1024)
                    if not chunk:
                        raise web.HTTPBadGateway()
                    response = web.StreamResponse(headers=reply)
                    await response.prepare(request)
                    while chunk:
                        await response.write(chunk)
                        chunk = await process.stdout.read(128 * 1024)
                    return response
            finally:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.communicate()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        """Route a request through trusted Frigate services and static roots."""
        host = request.host.lower()
        if host.split(":", 1)[0] not in ("127.0.0.1", "localhost"):
            raise web.HTTPBadRequest()

        raw_path, has_query, query = request.raw_path.partition("?")
        try:
            path = unquote(raw_path, errors="strict")
        except UnicodeDecodeError as exc:
            raise web.HTTPBadRequest() from exc
        parts = _path_parts(path)
        query = f"?{query}" if has_query else ""
        if not parts or parts[0] not in MEDIA_ROUTES | {"api", "live", "vod", "ws"}:
            if request.method not in ("GET", "HEAD"):
                raise web.HTTPMethodNotAllowed(request.method, ("GET", "HEAD"))
            if parts and parts[0] in ("auth", "cache", "stream"):
                raise web.HTTPNotFound()
            return await self._serve_web_file(parts)

        # Use the same once-decoded path and the same escaped query for the auth
        # check and routing. Ambiguous Win32 paths were rejected above.
        normalized_raw = "/" + "/".join(quote(part, safe=",") for part in parts)
        if path.endswith("/") and parts:
            normalized_raw += "/"
        original_url = normalized_raw + query
        identity, reply = CIMultiDict(), CIMultiDict()
        go2rtc_stream = path in GO2RTC_WS or path == "/api/go2rtc/webrtc"

        try:
            if path not in PUBLIC_API:
                identity, reply = await self._authorize(request, original_url, go2rtc_stream)

            if path == "/ws":
                return await self._relay_socket(request, EVENTS + "/" + query, identity, reply)
            if parts[:2] == ("live", "jsmpeg") and len(parts) == 3:
                return await self._relay_socket(
                    request, JSMPEG + "/" + quote(parts[2]) + query, identity, reply
                )
            if path in GO2RTC_WS:
                return await self._relay_socket(
                    request, GO2RTC + "/api/ws" + query, identity, reply
                )
            if path in GO2RTC_HTTP:
                method, upstream_path = GO2RTC_HTTP[path]
                if request.method != method:
                    raise web.HTTPMethodNotAllowed(request.method, (method,))
                return await self._relay_http(request, GO2RTC + upstream_path + query, identity, reply)
            if parts[0] == "api":
                if parts[1:2] == ("auth",) and path != "/api/auth/first_time_login":
                    raise web.HTTPNotFound()
                return await self._relay_http(request, API + original_url[4:], identity, reply)
            if request.method not in ("GET", "HEAD"):
                raise web.HTTPMethodNotAllowed(request.method, ("GET", "HEAD"))
            if parts[0] == "vod":
                return await self._serve_vod(request, parts, query, identity, reply)
            if parts[0] in MEDIA_ROUTES:
                media = await asyncio.to_thread(_local_file, self.media_dir, parts)
                if media is None:
                    raise web.HTTPNotFound()
                reply["Cache-Control"] = "private, no-store"
                return web.FileResponse(media, headers=reply)
            raise web.HTTPNotFound()
        except (ClientError, OSError, TimeoutError) as exc:
            logger.warning("Local Frigate service request failed: %s", type(exc).__name__)
            raise web.HTTPBadGateway() from exc

    async def _serve_web_file(self, parts: tuple[str, ...]) -> web.FileResponse:
        file = await asyncio.to_thread(_local_file, self.web_dir, parts)
        if file is None:
            if parts and "." in parts[-1]:
                raise web.HTTPNotFound()
            page = "login.html" if parts == ("login",) else "index.html"
            file = self.web_dir / page
        return web.FileResponse(file, headers={"Cache-Control": "no-store"})


def _clip_key(clip: dict) -> str:
    identity = f"{clip['path']}\n{clip.get('clipFrom', 0)}\n{clip['keyFrameDurations'][0]}"
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


async def _client_context(app: web.Application):
    # Never store upstream cookies in a shared client across browser sessions.
    async with ClientSession(
        cookie_jar=DummyCookieJar(),
        auto_decompress=False,
        timeout=ClientTimeout(total=None, connect=5, sock_read=120),
    ) as session:
        app[CLIENT] = session
        yield


def create_gateway(web_dir: Path, ffmpeg: str) -> web.Application:
    """Create the gateway with one shared session and no shared cookie jar."""
    gateway = WindowsGateway(web_dir, ffmpeg)
    app = web.Application(client_max_size=20 * 1024 ** 2)
    app.cleanup_ctx.append(_client_context)
    app.router.add_route("*", "/{path:.*}", gateway.handle)
    return app


def main() -> None:
    """Run the local authenticated and internal gateway listeners."""
    ffmpeg_root = os.environ.get("FRIGATE_FFMPEG_ROOT")
    default_ffmpeg = str(Path(ffmpeg_root) / "bin" / "ffmpeg.exe") if ffmpeg_root else "ffmpeg"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8971)
    parser.add_argument("--internal-port", type=int, default=5000)
    parser.add_argument("--ffmpeg", default=default_ffmpeg)
    parser.add_argument(
        "--web-dir", type=Path,
        default=os.environ.get("FRIGATE_WEB_DIR", Path(__file__).resolve().parents[1] / "web" / "dist"),
    )
    args = parser.parse_args()
    if args.port == args.internal_port or any(
        not 1 <= value <= 65535 for value in (args.port, args.internal_port)
    ):
        parser.error("The two ports must be distinct and between 1 and 65535")
    if not all((args.web_dir / name).is_file() for name in ("index.html", "login.html")):
        parser.error(f"The built web UI is missing from {args.web_dir}")

    async def serve() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, lambda *_: loop.call_soon_threadsafe(stop.set))
        app = create_gateway(args.web_dir, args.ffmpeg)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=5)
        await runner.setup()
        try:
            for port in (args.port, args.internal_port):
                await web.TCPSite(runner, "127.0.0.1", port).start()
            print(f"Frigate web UI is running at http://127.0.0.1:{args.port}", flush=True)
            await stop.wait()
        finally:
            await runner.cleanup()

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
