// Run against a local Windows recorder with saved footage and Microsoft Edge.
// Pass camera names to limit the test, or omit them to check all active cameras.
// --no-hevc simulates browsers which do not advertise HEVC capability.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("../../web/node_modules/playwright");

const origin = "http://127.0.0.1:5000";
const edge = path.join(
  process.env["ProgramFiles(x86)"],
  "Microsoft", "Edge", "Application", "msedge.exe",
);

async function json(route) {
  const response = await fetch(origin + route);
  assert.ok(response.ok, `${route} returned ${response.status}`);
  return response.json();
}

async function recordedTime(camera) {
  const now = Math.floor(Date.now() / 1000);
  const clips = await json(
    `/api/${camera}/recordings?after=${now - 86400}&before=${now - 30}`,
  );
  // Leave several complete clips ahead of the player for cross-segment playback.
  for (let i = clips.length - 4; i >= 0; i--) {
    const current = clips[i];
    const next = clips[i + 1];
    if (
      current.duration > 4 && next.duration > 4 &&
      Math.abs(next.start_time - current.end_time) < 2 &&
      Math.floor(current.start_time / 3600) === Math.floor(next.end_time / 3600)
    ) {
      return Math.floor(current.end_time - 3);
    }
  }
  throw new Error(`No adjacent recent recordings for ${camera}`);
}

async function checkCamera(browser, camera, noHevc) {
  const timestamp = await recordedTime(camera);
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const route = `/review?timestamp=${camera}_${timestamp}`;
  const assets = new Map();
  let boundaries = [];
  let rangeStart;
  page.on("response", async (response) => {
    const url = new URL(response.url());
    if (!url.pathname.startsWith(`/vod/${camera}/`)) return;
    const asset = url.pathname.split("/").at(-1);
    const range = url.pathname.match(/\/start\/(\d+)\/end\//);
    if (range) rangeStart = Number(range[1]);
    assets.set(asset + url.search, response.status());
    if (asset === "index.m3u8" && response.ok()) {
      try {
        let total = 0;
        boundaries = [...(await response.text()).matchAll(/^#EXTINF:([\d.]+)/gm)]
          .map((match) => (total += Number(match[1])));
      } catch {
        // The browser may cancel a playlist as it switches sources.
      }
    }
  });
  await page.addInitScript((noHevc) => {
    if (noHevc) {
      const supports = MediaSource.isTypeSupported.bind(MediaSource);
      MediaSource.isTypeSupported = (type) => !/hvc1|hev1/i.test(type) && supports(type);
    }
    window.historyPlaybackDiagnostics = { errors: [], toasts: [] };
    document.addEventListener("error", (event) => {
      if (event.target instanceof HTMLVideoElement && event.target.error) {
        const { code, message } = event.target.error;
        window.historyPlaybackDiagnostics.errors.push({ code, message });
      }
    }, true);
    new MutationObserver(() => {
      for (const toast of document.querySelectorAll("[data-sonner-toast]")) {
        const { toasts } = window.historyPlaybackDiagnostics;
        if (toast.textContent && !toasts.includes(toast.textContent)) {
          toasts.push(toast.textContent);
        }
      }
    }).observe(document, { subtree: true, childList: true, characterData: true });
    window.historyPlaybackState = () => {
      const video = [...document.querySelectorAll("video")].find(
        (v) => v.currentSrc.startsWith("blob:") && v.videoWidth > 0 &&
          v.getBoundingClientRect().width > 0 && !v.closest(".hidden"),
      );
      if (!video) return null;
      return {
        time: video.currentTime, frames: video.getVideoPlaybackQuality().totalVideoFrames,
        playing: !video.paused, width: video.videoWidth, height: video.videoHeight,
      };
    };
  }, noHevc);
  try {
    await page.goto(origin + route, { waitUntil: "domcontentloaded", timeout: 30000 });
    await page.waitForFunction(() => {
      const state = window.historyPlaybackState();
      return state?.playing && state.frames > 2;
    }, null, { timeout: 45000 });
    const first = await page.evaluate(() => window.historyPlaybackState());
    assert.ok(Number.isFinite(rangeStart), "Missing the requested VOD range");
    const clips = await json(
      `/api/${camera}/recordings?after=${rangeStart}&before=${timestamp + 1}`,
    );
    const expectedTime = clips.reduce((sum, clip) => sum + Math.max(0,
      Math.min(clip.end_time, timestamp) - Math.max(clip.start_time, rangeStart),
    ), 0);
    assert.ok(Math.abs(first.time - expectedTime) < 5,
      `Requested ${expectedTime.toFixed(1)}s in the playlist, playing ${first.time.toFixed(1)}s`);
    const boundary = boundaries.find((t) => t > first.time + 0.5);
    assert.ok(boundary, "Missing the next HLS segment boundary");
    await page.waitForFunction(({ boundary, frames }) => {
      const state = window.historyPlaybackState();
      return state?.time > boundary + 0.5 && state.frames > frames + 2;
    }, { boundary, frames: first.frames }, { timeout: 45000 });
    const pause = page.getByRole("button", { name: "Pause", exact: true });
    await pause.click({ timeout: 8000 });
    await page.waitForFunction(() => window.historyPlaybackState()?.playing === false);
    await page.getByRole("button", { name: "Play", exact: true }).click({ timeout: 8000 });
    await page.waitForFunction(() => window.historyPlaybackState()?.playing === true);
    const diagnostics = await page.evaluate(() => window.historyPlaybackDiagnostics);
    const segments = [...assets].filter(([name, code]) => code === 200 && /^segment-/.test(name));
    const original = segments.find(([name]) => !name.includes("compat=h264"));
    const compatible = segments.find(([name]) => name.includes("compat=h264"));
    if (diagnostics.errors.some((e) => e.code === 3 || e.code === 4) || noHevc) {
      assert.ok(compatible, "Expected an H.264 segment after decoder rejection");
    }
    if (original && compatible) {
      const index = ([name]) => Number(name.split("-")[1]);
      assert.ok(Math.abs(index(original) - index(compatible)) <= 1,
        "Compatibility retry restarted at a different recording");
    }
    assert.ok(!diagnostics.toasts.some((text) => /failed to play recordings?/i.test(text)),
      "The player displayed a recording error");
    console.log(camera, "decoded across segment boundary", boundary.toFixed(2),
      "and resumed after pause");
  } finally {
    const diagnostics = await page.evaluate(() => ({
      hevcSupported: MediaSource.isTypeSupported('video/mp4; codecs="hvc1.1.6.L153.B0"'),
      state: window.historyPlaybackState?.(), ...window.historyPlaybackDiagnostics,
    })).catch(() => ({}));
    console.log(JSON.stringify({ camera, route, ...diagnostics, assets: [...assets].slice(-12) }));
    await page.close();
  }
}

(async () => {
  const stats = await json("/api/stats");
  const args = process.argv.slice(2);
  const noHevc = args.includes("--no-hevc");
  const selected = args.filter((arg) => arg !== "--no-hevc");
  const cameras = selected.length ? selected : Object.keys(stats.cameras);
  assert.ok(cameras.length, "Recorder has no active cameras");
  const version = await (await fetch(origin + "/api/version")).text();
  console.log("Testing Frigate", version);
  const browser = await chromium.launch({
    executablePath: edge, headless: true, args: ["--mute-audio"],
  });
  try {
    for (const camera of cameras) {
      assert.ok(Object.hasOwn(stats.cameras, camera), `Unknown camera ${camera}`);
      try {
        await checkCamera(browser, camera, noHevc);
      } catch (error) {
        console.error(camera, error.message);
        process.exitCode = 1;
      }
    }
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error.message); process.exitCode = 1; });
