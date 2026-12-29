using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace RadarTray
{
    static class Program
    {
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        internal static extern bool SetProcessDPIAware();

        [STAThread]
        static void Main(string[] args)
        {
            if (args.Length == 1 && args[0] == "--login-root")
            {
                // Only report the shortcut created by login-start.ps1. Never change it.
                try
                {
                    string startup = Environment.GetFolderPath(Environment.SpecialFolder.Startup);
                    string path = Path.Combine(startup, "DevPulse.lnk");
                    if (!File.Exists(path)) path = Path.Combine(startup, "DevPort Radar.lnk");
                    if (!File.Exists(path)) return;
                    dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                    dynamic shortcut = shell.CreateShortcut(path);
                    string folder = shortcut.WorkingDirectory;
                    string command = "-NoProfile -NonInteractive -WindowStyle Hidden -File \"" + Path.Combine(folder, @"scripts\start-background.ps1") + "\"";
                    if (!String.Equals((string)shortcut.Arguments, command, StringComparison.OrdinalIgnoreCase) ||
                        !String.Equals((string)shortcut.TargetPath, Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"), StringComparison.OrdinalIgnoreCase)) return;
                    byte[] bytes = System.Text.Encoding.UTF8.GetBytes(folder);
                    using (var stdout = Console.OpenStandardOutput()) stdout.Write(bytes, 0, bytes.Length);
                }
                catch (Exception) { Environment.ExitCode = 1; }
                return;
            }
            var root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            if (root.EndsWith(@"\target\release", StringComparison.OrdinalIgnoreCase)
                && File.Exists(Path.Combine(root, @"..\..\scripts\start-background.ps1")))
                root = Path.GetFullPath(Path.Combine(root, @"..\.."));
            SetProcessDPIAware();
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            var storage = Environment.GetEnvironmentVariable("DEVPORT_RADAR_SESSION_ROOT") ?? root;
            var recorder = new Recording(root, storage);
            string action = args.Length == 0 ? "open" : args[0];
            string session = args.Length < 2 ? null : args[1];
            if (action != "open")
            {
                try
                {
                    if (action != "start" && (session == null || recorder.Poll(false).Session != session))
                        throw new InvalidOperationException("会话已变化，请重新打开托盘菜单。");
                    if (action == "folder") Browse(session);
                    else if (action == "stop") ConfirmStop(recorder, session, null);
                    else
                    {
                        recorder.Run(action, session);
                        if (action == "report") Browse(Path.Combine(session, "report.html"));
                    }
                }
                catch (Exception e) { Error(e.Message); }
                return;
            }

            string key;
            using (var hash = System.Security.Cryptography.SHA256.Create())
                key = @"Local\DevPortRadar.Panel." + BitConverter.ToString(hash.ComputeHash(
                    System.Text.Encoding.UTF8.GetBytes(storage.ToUpperInvariant())));
            bool first;
            using (var request = new EventWaitHandle(false, EventResetMode.AutoReset, key, out first))
            {
                if (!first) { request.Set(); return; }
                using (var panel = new Dashboard())
                using (var timer = new System.Windows.Forms.Timer { Interval = 1000 })
                {
                    var controller = new Controller(recorder, panel);
                    timer.Tick += delegate {
                        if (request.WaitOne(0)) panel.Reveal();
                        if (panel.Visible) controller.Update();
                    };
                    controller.Update();
                    timer.Start();
                    panel.Reveal();
                    if (!panel.IsDisposed) Application.Run(panel);
                }
            }
        }

        internal static bool ConfirmStop(Recording recorder, string session, Dashboard panel)
        {
            if (MessageBox.Show(panel, "停止本次采集并保存数据？\n托盘会保留，之后可以查看报告或开始新会话。",
                "DevPulse", MessageBoxButtons.YesNo, MessageBoxIcon.Question,
                MessageBoxDefaultButton.Button2) != DialogResult.Yes) return false;
            recorder.Stop(session);
            return true;
        }

        internal static void Browse(string path)
        {
            if (path == null || !Directory.Exists(path) && !File.Exists(path))
                throw new FileNotFoundException("无法打开文件或目录，请检查会话路径。");
            using (Process.Start(new ProcessStartInfo(path) { UseShellExecute = true })) { }
        }

        internal static void Error(string text)
        {
            MessageBox.Show(text, "DevPulse", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    sealed class Controller
    {
        readonly Recording recorder;
        readonly Dashboard panel;
        Status state;
        bool busy, confirming;
        string notice;
        DateTime expires;

        public Controller(Recording recording, Dashboard window)
        {
            recorder = recording;
            panel = window;
            panel.Mark.Click += delegate { Execute("mark"); };
            panel.Report.Click += delegate { Execute("report"); };
            panel.Folder.Click += delegate {
                try { Program.Browse(state.Session); }
                catch (Exception e) { Feedback(e.Message); }
            };
            panel.Toggle.Click += delegate { Toggle(); };
            panel.Deactivate += delegate {
                if (!confirming && panel.Visible) panel.BeginInvoke((Action)delegate {
                    if (!panel.IsDisposed && !confirming) panel.Close();
                });
            };
            // Allow a pending report or mark to complete, then release the whole process.
            panel.FormClosing += delegate(object sender, FormClosingEventArgs e) {
                if (busy && e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; panel.Hide(); }
            };
        }

        public void Update()
        {
            state = recorder.Poll(true);
            panel.RefreshData(state, recorder.History(state), busy,
                busy || expires > DateTime.UtcNow ? notice : null);
            panel.AvoidOverflow();
        }

        void Feedback(string text)
        {
            notice = text;
            expires = DateTime.UtcNow.AddSeconds(4);
            Update();
        }

        void Toggle()
        {
            if (busy || confirming) return;
            if (state.CanStart) { Execute("start"); return; }
            if (!state.CanStop) return;
            confirming = true;
            try
            {
                if (Program.ConfirmStop(recorder, state.Session, panel))
                    Feedback("已发送停止信号，正在等待采集器保存。");
            }
            catch (Exception e) { Feedback(e.Message); }
            finally { confirming = false; }
        }

        async void Execute(string action)
        {
            if (busy) return;
            string session = state.Session;
            busy = true;
            notice = action == "report" ? "正在生成离线报告…" : action == "mark" ? "正在写入打点…" : "正在启动采集…";
            Update();
            try
            {
                await Task.Run(delegate { recorder.Run(action, session); });
                if (action == "report") Program.Browse(Path.Combine(session, "report.html"));
                else Feedback(action == "mark" ? "已提交卡顿打点  " + DateTime.Now.ToString("HH:mm:ss") : "已启动新的采集会话");
            }
            catch (Exception e)
            {
                if (panel.Visible) Feedback(e.Message);
                else Program.Error(e.Message);
            }
            finally
            {
                busy = false;
                if (!panel.Visible) panel.Close();
                else Update();
            }
        }
    }
}
