using System;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Threading;
using System.Windows.Forms;

namespace RadarTray
{
    static class Tests
    {
        static void Check(bool ok, string name)
        {
            if (!ok) throw new Exception("FAIL: " + name);
            Console.WriteLine("PASS: " + name);
        }

        static void Paint(Recording recording, string output)
        {
            var s = recording.Poll(true);
            var points = recording.History(s);
            Console.WriteLine("{0} {1} tick={2} chart={3}", s.Label, s.Detail, s.Tick, points.Count(x => x.HasValue));
            using (var panel = new Dashboard())
            {
                panel.Location = new Point(-20000, -20000);
                panel.Show();
                panel.RefreshData(s, points, false, null);
                panel.Refresh();
                using (var bitmap = new Bitmap(panel.Width, panel.Height))
                {
                    panel.DrawToBitmap(bitmap, panel.ClientRectangle);
                    bitmap.Save(output, System.Drawing.Imaging.ImageFormat.Png);
                }
            }
        }

        static void Integration(string project, string root)
        {
            // Run in a private copy, with a hard time limit and no global shortcut.
            Directory.CreateDirectory(Path.Combine(root, "scripts"));
            File.Copy(Path.Combine(project, @"target\release\radar.exe"), Path.Combine(root, "radar.exe"));
            string launcher = File.ReadAllText(Path.Combine(project, @"scripts\start-background.ps1"));
            File.WriteAllText(Path.Combine(root, @"scripts\start-background.ps1"),
                launcher.Replace("$DurationSecs = 0", "$DurationSecs = 30")
                        .Replace("\"--supervise\",", "\"--supervise\", \"--no-hotkey\","),
                System.Text.Encoding.UTF8);
            var app = new Recording(root);
            app.Run("start", null);
            var s = app.Poll(true);
            Check(s.Active && !s.Hotkey && s.Session.StartsWith(root + "\\"), "isolated real recorder");
            try
            {
                app.Run("mark", s.Session);
                Thread.Sleep(2200);
                Check(app.Poll(false).Tick > s.Tick, "real sampling progress");
            }
            finally { app.Stop(s.Session); }
            Check(SpinWait.SpinUntil(delegate { var end = app.Poll(false);
                return end.Health == Health.Stopped && end.CanStart; }, 15000), "graceful stop and release");
            Check(File.ReadAllText(Path.Combine(s.Session, "events.jsonl")).Contains("manual_cli"), "mark persisted");
            app.Run("report", s.Session);
            Check(new FileInfo(Path.Combine(s.Session, "report.html")).Length > 1000, "offline report");
        }

        [STAThread]
        static int Main(string[] args)
        {
            try
            {
                Program.SetProcessDPIAware();
                Application.EnableVisualStyles();
                string target = Path.Combine(args[0], "target");
                string root = Path.Combine(target, "tray-check-" + Guid.NewGuid().ToString("N"));
                string data = Path.Combine(root, "data");
                string dir = Path.Combine(data, "session-test");
                Directory.CreateDirectory(dir);
                var app = new Recording(root);
                Check(app.Poll(true).Health == Health.Idle, "idle");
                string pointer = Path.Combine(data, "active_session.txt");
                File.WriteAllText(pointer, dir);
                string heart = Path.Combine(dir, "heartbeat.json");
                string now = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffffff") + "00+00:00";
                string live = "{\"ts\":\"" + now + "\",\"state\":\"running\",\"tick\":25,\"pid\":123}";
                File.WriteAllText(Path.Combine(dir, "meta.json"), "{\"started_at\":\"" + DateTime.UtcNow.AddSeconds(-25).ToString("o") + "\"}");
                File.WriteAllText(Path.Combine(dir, "supervisor.json"), "{\"recorder\":123,\"ts\":\"" + now + "\"}");
                File.WriteAllText(heart, live);
                Check(app.Poll(true).Health == Health.Error, "orphan heartbeat");
                using (File.Create(Path.Combine(data, "record.lock")))
                using (File.Create(Path.Combine(data, "supervisor.lock")))
                {
                    var s = app.Poll(true);
                    Check(s.Health == Health.Live && s.Guard && s.CanStop && !s.CanStart, "fresh + guarded");
                    string metrics = Path.Combine(dir, "metrics.jsonl");
                    string metric = "{\"ts\":\"" + now + "\",\"metrics\":{\"cpu_total_pct\":21.26}}";
                    File.WriteAllText(metrics, "broken\n" + metric);
                    Check(app.History(s)[59] == null, "incomplete row");
                    File.AppendAllText(metrics, "\n");
                    Check(app.History(s)[59] == 21.26, "incremental read");
                    File.WriteAllText(heart, live.Replace(now, DateTime.UtcNow.AddSeconds(-6).ToString("o")));
                    Check(app.Poll(false).Health == Health.Late, "late sample");
                    File.WriteAllText(heart, live.Replace(now, DateTime.UtcNow.AddSeconds(-15).ToString("o")));
                    Check(app.Poll(false).Health == Health.Error, "stale sample");
                    File.WriteAllText(heart, "{}");
                    Check(app.Poll(false).Health == Health.Error, "invalid heartbeat");
                    File.WriteAllText(heart, live);
                    var next = dir + "-recovered-1";
                    Directory.CreateDirectory(next);
                    File.WriteAllText(Path.Combine(next, "heartbeat.json"), live);
                    File.WriteAllText(pointer, next);
                    Check(app.Poll(false).Session == next, "follow recovered session");
                    try { app.Stop(dir); throw new Exception("stale stop"); } catch (InvalidOperationException) { }
                    Check(!File.Exists(Path.Combine(dir, "stop.signal")), "reject stale stop");
                    File.WriteAllText(pointer, dir);
                    app.Stop(dir);
                    Check(app.Poll(false).Health == Health.Stopping, "stop signal");
                }
                File.WriteAllText(heart, live.Replace("running", "stopped"));
                Check(app.Poll(true).Health == Health.Stopped && app.Poll(true).CanStart, "normal shutdown");
                Paint(app, Path.Combine(target, "tray-stopped.png"));
                File.WriteAllText(pointer, root);
                Check(app.Poll(false).Session == null, "outside directory rejected");
                var size = new Size(475, 525);
                var area = new Rectangle(0, 0, 2560, 1380);
                var flyout = new Rectangle(2087, 1152, 262, 212);
                var placed = new Rectangle(Dashboard.Place(area, size, flyout, 15), size);
                Check(area.Contains(placed) && placed.Right <= flyout.Left - 15, "move left of overflow");
                var other = new Rectangle(-800, 0, 800, 1040);
                var above = new Rectangle(-370, 800, 340, 225);
                placed = new Rectangle(Dashboard.Place(other, size, above, 15), size);
                Check(other.Contains(placed) && placed.Bottom <= above.Top - 15, "stack above on narrow second screen");
                Check(Dashboard.Place(area, size, Rectangle.Empty, 15) == new Point(2070, 840), "no flyout");
                string local = Path.Combine(args[0], @"dist\devport-radar-live");
                if (Directory.Exists(local)) Paint(new Recording(local), Path.Combine(target, "tray-preview.png"));
                Integration(args[0], Path.Combine(root, "便携 测试"));
                return 0;
            }
            catch (Exception error) { Console.Error.WriteLine(error); return 1; }
        }
    }
}
