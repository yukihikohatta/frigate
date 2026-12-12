"""Exercise the native Windows gateway against loopback test services."""

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from frigate import windows_gateway


class TestWindowsGateway(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.web_dir = self.root / "web"
        self.web_dir.mkdir()
        (self.web_dir / "index.html").write_text("Frigate", encoding="utf-8")
        (self.web_dir / "login.html").write_text("Login", encoding="utf-8")
        self.recordings = self.root / "media" / "recordings"
        self.camera = self.recordings / "2026-12-08" / "00" / "front"
        self.camera.mkdir(parents=True)
        self.clip = self.camera / "00.00.mp4"
        self.clip.write_bytes(b"0123456789")

        upstream = web.Application()
        upstream.router.add_get("/auth", self.authorize)
        upstream.router.add_get("/version", self.version)
        upstream.router.add_get("/vod/front/start/1/end/2", self.vod)
        upstream.router.add_get("/front", self.websocket)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.addAsyncCleanup(self.upstream.close)

        upstream_url = str(self.upstream.make_url("/")).rstrip("/")
        settings = patch.multiple(
            windows_gateway,
            API=upstream_url,
            JSMPEG=upstream_url,
            BASE_DIR=self.root / "media",
            RECORD_DIR=self.recordings,
        )
        settings.start()
        self.addCleanup(settings.stop)
        return windows_gateway.create_gateway(self.web_dir, "ffmpeg")

    async def authorize(self, request: web.Request) -> web.Response:
        self.assertEqual(str(self.server.port), request.headers["X-Server-Port"])
        self.assertNotIn("Remote-User", request.headers)
        self.assertNotIn("Remote-Role", request.headers)
        if request.headers.get("Cookie") != "session=valid":
            return web.Response(status=401, headers={"Location": "/login"})
        return web.Response(
            status=202,
            headers={"Remote-User": "test-user", "Remote-Role": "viewer"},
        )

    async def version(self, request: web.Request) -> web.Response:
        return web.json_response({"role": request.headers.get("Remote-Role")})

    async def vod(self, request: web.Request) -> web.Response:
        self.assertEqual("viewer", request.headers["Remote-Role"])
        return web.json_response(
            {"sequences": [{"clips": [{"path": str(self.clip), "keyFrameDurations": [1000]}]}]}
        )

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        self.assertEqual("viewer", request.headers["Remote-Role"])
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_bytes(b"video frame")
        return ws

    async def test_routes_web_pages_and_keeps_upstream_authentication(self) -> None:
        for url, body in (("/", "Frigate"), ("/settings", "Frigate"), ("/login", "Login")):
            async with self.client.get(url) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.text(), body)

        headers = {"Remote-Role": "admin", "Remote-User": "spoofed", "X-Server-Port": "5000"}
        async with self.client.get("/api/version", headers=headers) as response:
            self.assertEqual(response.status, 401)
            self.assertEqual(response.headers["Location"], "/login")

        headers["Cookie"] = "session=valid"
        async with self.client.get("/api/version", headers=headers) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.json(), {"role": "viewer"})

        async with self.client.get("/api/version") as response:
            self.assertEqual(response.status, 401)

    async def test_media_ranges_and_ambiguous_windows_paths(self) -> None:
        video = "/recordings/2026-12-08/00/front/00.00.mp4"
        headers = {"Cookie": "session=valid", "Range": "bytes=2-4"}
        async with self.client.get(video, headers=headers) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(await response.read(), b"234")

        async with self.client.get(video) as response:
            self.assertEqual(response.status, 401)

        async with self.client.get(video.replace("/front/", "/FRONT/"), headers=headers) as response:
            self.assertEqual(response.status, 404)

        for suffix in ("front%5C00.00.mp4", "front./00.00.mp4", "front/00.00.mp4%3Adata"):
            async with self.client.get(f"/recordings/2026-12-08/00/{suffix}", headers=headers) as response:
                self.assertEqual(response.status, 400)

    async def test_forwards_jsmpeg_and_prevents_cross_origin_socket(self) -> None:
        headers = {"Cookie": "session=valid"}
        async with self.client.ws_connect("/live/jsmpeg/front", headers=headers) as ws:
            self.assertEqual(await ws.receive_bytes(timeout=3), b"video frame")

        headers["Origin"] = "http://example.invalid"
        async with self.client.get("/live/jsmpeg/front", headers=headers) as response:
            self.assertEqual(response.status, 403)

    async def test_uses_authorized_vod_mapping_and_checks_segment_identity(self) -> None:
        base = "/vod/front/start/1/end/2"
        headers = {"Cookie": "session=valid"}
        async with self.client.get(f"{base}/master.m3u8?padding=2", headers=headers) as response:
            self.assertEqual(response.status, 200)
            self.assertIn("index.m3u8?padding=2", await response.text())

        async with self.client.get(f"{base}/index.m3u8", headers=headers) as response:
            playlist = (await response.text()).splitlines()
            self.assertEqual(response.status, 200)
            self.assertIn("#EXTINF:1.000,", playlist)

        segment = next(line for line in playlist if line.startswith("segment-"))
        async with self.client.head(f"{base}/{segment}", headers=headers) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Content-Type"], "video/mp2t")

        async with self.client.get(f"{base}/segment-0-0000000000000000.ts", headers=headers) as response:
            self.assertEqual(response.status, 404)

    async def test_vod_transcodes_only_when_compatibility_is_requested(self) -> None:
        base = "/vod/front/start/1/end/2"
        headers = {"Cookie": "session=valid"}
        query = "?compat=h264&padding=2"
        async with self.client.get(f"{base}/master.m3u8{query}") as response:
            self.assertEqual(response.status, 401)

        async with self.client.get(
            f"{base}/master.m3u8{query}", headers=headers
        ) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(f"index.m3u8{query}", await response.text())

        async with self.client.get(
            f"{base}/index.m3u8{query}", headers=headers
        ) as response:
            self.assertEqual(response.status, 200)
            segment = next(
                line
                for line in (await response.text()).splitlines()
                if line.startswith("segment-")
            )
            self.assertTrue(segment.endswith(query))

        default_segment = segment.split("?", 1)[0]
        for filename, compat in ((default_segment, False), (segment, True)):
            with self.subTest(compat=compat):
                process = SimpleNamespace(
                    stdout=SimpleNamespace(read=AsyncMock(side_effect=[b"mpegts", b""])),
                    returncode=0,
                    communicate=AsyncMock(),
                )
                with patch.object(
                    windows_gateway.asyncio, "create_subprocess_exec", return_value=process
                ) as spawn:
                    async with self.client.get(
                        f"{base}/{filename}", headers=headers
                    ) as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(await response.read(), b"mpegts")

                spawn.assert_awaited_once()
                command = spawn.await_args.args
                if compat:
                    self.assertEqual(command[command.index("-c:v") + 1], "libx264")
                    self.assertEqual(command[command.index("-c:a") + 1], "aac")
                    self.assertNotIn("copy", command)
                else:
                    self.assertEqual(command[command.index("-c") + 1], "copy")
