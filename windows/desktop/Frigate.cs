using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net.Http;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal sealed class RecorderWindow : Form
{
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    readonly string data;
    readonly WebView2 browser = new WebView2 { Dock = DockStyle.Fill };
    readonly Label status = new Label {
        Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter,
        Text = "Starting Frigate..."
    };
    Uri home;

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            string pointer = Path.Combine(Root, "data-location.txt");
            string data = Path.Combine(Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData), "Frigate", "data");
            if (File.Exists(pointer))
            {
                data = Path.GetFullPath(Path.Combine(Root, File.ReadAllText(pointer).Trim()));
                if (!Directory.Exists(data))
                    throw new DirectoryNotFoundException("Cannot find the existing Frigate data folder " + data);
            }
            Directory.CreateDirectory(data);
            Application.Run(new RecorderWindow(data));
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "Frigate NVR", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    RecorderWindow(string directory)
    {
        data = directory;
        Text = "Frigate NVR";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1280, 800);
        MinimumSize = new Size(640, 420);
        var bar = new MenuStrip();
        var menu = new ToolStripMenuItem("&Recorder");
        menu.DropDownItems.Add("Home", null, (s, e) => { if (home != null) browser.Source = home; });
        menu.DropDownItems.Add("Reload", null, (s, e) => { if (browser.CoreWebView2 != null) browser.Reload(); });
        menu.DropDownItems.Add("Open data folder", null, (s, e) => Process.Start("explorer.exe", Quote(data)));
        menu.DropDownItems.Add(new ToolStripSeparator());
        menu.DropDownItems.Add("Close window and keep recording", null, (s, e) => Close());
        menu.DropDownItems.Add("Stop recorder and exit...", null, Stop);
        bar.Items.Add(menu);
        // WinForms docks in reverse z-order. Reserve the menu height before
        // filling the remaining space with the browser and its status overlay.
        var content = new Panel { Dock = DockStyle.Fill };
        content.Controls.Add(browser);
        content.Controls.Add(status);
        status.BringToFront();
        Controls.Add(content);
        Controls.Add(bar);
        MainMenuStrip = bar;
        Shown += Start;
    }

    static string Quote(string path) { return "\"" + path.TrimEnd('\\') + "\""; }

    bool Running()
    {
        using (var file = new FileStream(Path.Combine(data, ".instance.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.ReadWrite))
        {
            try { file.Lock(0, 1); }
            catch (IOException error) { if ((error.HResult & 65535) == 33) return true; throw; }
            file.Unlock(0, 1);
            return false;
        }
    }

    async void Stop(object sender, EventArgs args)
    {
        if (MessageBox.Show(this, "Stop recording all cameras and close Frigate?",
            Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
            MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
        try
        {
            if (Running())
            {
                File.WriteAllText(Path.Combine(data, ".stop_requested"), "");
                status.Text = "Stopping Frigate...";
                status.Show();
                for (int i = 0; i < 180 && Running(); i++) await Task.Delay(250);
                if (Running()) throw new TimeoutException("Frigate is still stopping. Check the logs in " + data);
            }
            Close();
        }
        catch (Exception error) { MessageBox.Show(this, error.Message, Text); }
    }

    async Task<Uri> Connect()
    {
        Process child = null;
        if (!Running())
        {
            string app = Path.Combine(Root, "app");
            var start = new ProcessStartInfo(
                Path.Combine(app, @"windows\.runtime\python\python.exe"),
                "-E -s -u windows\\run_frigate.py --desktop --data-dir " + Quote(data));
            start.WorkingDirectory = app;
            // A hidden console lets the supervisor signal its Windows process groups.
            start.UseShellExecute = true;
            start.WindowStyle = ProcessWindowStyle.Hidden;
            child = Process.Start(start);
        }
        using (child)
        using (var http = new HttpClient(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false }))
        {
            http.Timeout = TimeSpan.FromSeconds(2);
            var timer = Stopwatch.StartNew();
            while (timer.Elapsed.TotalSeconds < 120 && !IsDisposed)
            {
                bool active = Running();
                if (!active && (child == null || child.HasExited))
                    throw new InvalidOperationException("The recorder stopped during startup.");
                string file = Path.Combine(data, ".desktop-port");
                // Older console launches use the default port.
                if (active && (File.Exists(file) || child == null))
                {
                    int port = File.Exists(file) ? int.Parse(File.ReadAllText(file)) : 8971;
                    var url = new Uri("http://127.0.0.1:" + port + "/");
                    try
                    {
                        using (var response = await http.GetAsync(new Uri(url, "login")))
                            if (response.IsSuccessStatusCode && Running()) return url;
                    }
                    catch (HttpRequestException) { }
                    catch (TaskCanceledException) { }
                }
                await Task.Delay(450);
            }
        }
        throw new TimeoutException("Frigate did not become ready in two minutes.");
    }

    bool Local(string target)
    {
        Uri url;
        return Uri.TryCreate(target, UriKind.Absolute, out url) &&
            url.Scheme == home.Scheme && url.Authority == home.Authority;
    }

    async void Start(object sender, EventArgs args)
    {
        try
        {
            home = await Connect();
            if (IsDisposed) return;
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(data, "desktop-profile"));
            await browser.EnsureCoreWebView2Async(env);
            var core = browser.CoreWebView2;
            core.Settings.AreHostObjectsAllowed = false;
            core.NavigationStarting += (s, e) => e.Cancel = !Local(e.Uri);
            core.NewWindowRequested += (s, e) => {
                e.Handled = true;
                if (Local(e.Uri)) core.Navigate(e.Uri);
            };
            core.DocumentTitleChanged += (s, e) => Text = "Frigate NVR | " + core.DocumentTitle;
            core.NavigationCompleted += (s, e) => {
                if (e.IsSuccess) status.Hide();
                else { status.Text = "Could not load Frigate. Choose Recorder > Reload."; status.Show(); }
            };
            browser.Source = home;
        }
        catch (Exception error)
        {
            if (!IsDisposed) status.Text = error.Message + "\nCheck Microsoft Edge WebView2 and the logs in\n" + Path.Combine(data, "logs");
        }
    }
}
