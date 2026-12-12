# Frigate on Windows

This port runs Frigate 0.18.4 directly on 64-bit Windows. It uses the original Frigate UI and camera pipeline with a CPU object detector, Windows builds of FFmpeg and go2rtc, and a loopback web gateway.

## Desktop app

Double-click `Frigate.exe` in `windows/dist/Frigate`. Keep the whole folder together. The app uses the Windows x64 .NET Framework and Microsoft Edge WebView2 Runtime. It includes the recorder, Python, FFmpeg, go2rtc, CPU models and web interface. Sign in with your existing Frigate account. The desktop window keeps its own session.

Closing the window leaves the recorder running until you stop it or sign out of Windows. Choose **Recorder > Stop recorder and exit** to stop all cameras. Open the app again after restarting Windows.

**Recorder > Open data folder** opens the configuration, recordings and logs. Keep existing libraries in place because the database contains absolute recording paths. The optional `data-location.txt` beside the executable selects an existing data directory. Without it the app uses `%LOCALAPPDATA%\Frigate\data`. On first setup, find the initial admin password in `logs/frigate/current` before restarting. Check `logs/desktop.log` for startup errors.

### Build the desktop folder

Run the installer below once to prepare the dependencies and production UI. Then run the following from the source root with the desktop app closed and the bundled recorder stopped.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\windows\Build-FrigateDesktop.ps1 -DataDirectory .\windows\data
```

For a fresh installation, omit the data argument and ensure the output folder has no existing data pointer. The build downloads the pinned Microsoft WebView2 SDK from NuGet and checks its SHA-256 digest. Avoid sharing the machine-specific data pointer or recorder data.

## Install and start from PowerShell

From a PowerShell terminal at the source root, run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\windows\Install-Frigate.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\windows\Start-Frigate.ps1
```

The installer downloads the runtime and builds the Frigate web UI. Open [Frigate](http://127.0.0.1:8971), sign in as `admin` with the generated password in `windows/data/logs/frigate/current`, and change it in Settings → Users. Add an IP camera from Settings → Global configuration → Camera management. For recorded playback, use an H.264 stream and enable recording for the camera.

Keep the console open while Frigate runs. Press Ctrl+C to stop it, or run `Start-Frigate.ps1 -Stop` from a second terminal. Use `-DataDirectory` on the start and stop commands to select a different data directory.

## Data and logs

| Directory | Contents |
| --- | --- |
| `windows/data/config` | Camera configuration, accounts and SQLite database |
| `windows/data/media` | Recordings, thumbnails, previews and exports |
| `windows/data/logs` | Backend, go2rtc and gateway logs for the current run |
| `windows/.runtime` | Installed Python, binaries and default detector models |

## Scope

The web UI uses HTTP on loopback. The companion services also use local listeners. The port targets CPU detection, live video, and H.264 recorded playback. Hardware detection accelerators, hardware video decoding, Birdseye RTSP restream, remote access, and upstream nginx-specific features are outside this port's baseline.
