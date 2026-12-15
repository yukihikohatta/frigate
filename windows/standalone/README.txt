Frigate for Windows
===================

This folder runs Frigate, the network video recorder, natively on Windows. It
is an unofficial build of a Windows port of Frigate. The Frigate project does
not support it, so please do not report problems with it to the Frigate
maintainers.


Starting and stopping
---------------------

Double-click Frigate.exe. Frigate starts in the background, without a window,
and shows a camera icon next to the clock. Windows may put a new icon behind
the arrow (^) there, drag it next to the clock to keep it in view. Click the
icon to open Frigate in the browser, or right-click it for a menu that also
opens the log and stops Frigate. Starting Frigate.exe again while Frigate runs
opens it in the browser too.

The web UI is at https://localhost:8971, and on port 8971 of this computer from
other devices once Windows Firewall allows it. The certificate is self-signed,
so browsers warn about it until it is replaced.

On the first start Frigate creates the admin user and prints its password in
the log, which "Open the log" in the menu of the icon shows. Sign in with it,
then add cameras in the UI or in C:\ProgramData\Frigate\config\config.yml.

To stop Frigate, right-click the icon and choose "Stop Frigate". Frigate
finishes the recordings it is writing before it exits, which takes a few
seconds, and the icon goes away once it has. When Windows signs out, restarts
or shuts down, the icon asks Frigate to stop and waits up to 30 seconds for it,
but Windows may end Frigate before it has finished.

FrigateConsole.exe runs Frigate with its log in a console window instead of the
icon, and closing that window stops Frigate. It also runs commands at a prompt,
such as "FrigateConsole.exe stop", which stops a running Frigate.


What is where
-------------

Frigate.exe         Runs Frigate in the background with an icon next to the
                    clock.
FrigateConsole.exe  Runs "python -m frigate_win" with the Python in this folder
                    and passes its arguments on.
app                 Frigate, its Windows runtime, ffmpeg, go2rtc, the detection
                    models and the web UI.
python              Python 3.13 and the Python packages that Frigate uses.

Frigate keeps its config, database, recordings, logs and certificate in
C:\ProgramData\Frigate, outside this folder. To update, stop Frigate and
replace this folder with the new one.

Keep this folder at a short path, such as C:\Frigate. Some files of the Python
packages have long paths, and Windows limits paths to 260 characters unless
long paths are enabled.

app\windows\README.md describes the Windows port: configuration notes, network
ports, environment variables, certificates, and how to start Frigate with
Windows. Where it runs ".venv\Scripts\python.exe -m frigate_win", run
FrigateConsole.exe instead.


Licenses
--------

Frigate is under the MIT license in LICENSE.txt. "Frigate" and the Frigate logo
are trademarks of Frigate, Inc. Python is under the license in
python\LICENSE.txt, ffmpeg under the GPL in app\windows\bin\ffmpeg\LICENSE.txt,
go2rtc under the MIT license, and each Python package under the license in its
.dist-info folder in python\Lib\site-packages. Frigate.exe and
FrigateConsole.exe are script launchers of distlib, under the license in
python\Lib\site-packages\pip\_vendor\distlib\LICENSE.txt.
