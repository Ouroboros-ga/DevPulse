using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace RadarTray
{
    static class Art
    {
        public static readonly Color Ink = Hex(0x132D3D), Muted = Hex(0x5D7180),
            Line = Hex(0xDCE6EB), Teal = Hex(0x007C70), Mint = Hex(0x52E5C1);
        public static Color Hex(int rgb) { return Color.FromArgb(unchecked((int)0xFF000000) | rgb); }
        public static Color Dot(Health h)
        {
            switch (h)
            {
                case Health.Live: return Hex(0x42E697);
                case Health.Error: return Hex(0xFF6365);
                case Health.Idle: case Health.Stopped: return Hex(0xB2BECA);
                default: return Hex(0xFFC758);
            }
        }

        public static GraphicsPath Box(float x, float y, float w, float h, float radius)
        {
            float d = radius * 2;
            var path = new GraphicsPath();
            path.AddArc(x, y, d, d, 180, 90);
            path.AddArc(x + w - d, y, d, d, 270, 90);
            path.AddArc(x + w - d, y + h - d, d, d, 0, 90);
            path.AddArc(x, y + h - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        public static void Logo(Graphics g, float x, float y, float size)
        {
            var saved = g.Save();
            g.TranslateTransform(x, y);
            g.ScaleTransform(size / 32, size / 32);
            using (var box = Box(0, 0, 32, 32, 9))
            using (var bg = new SolidBrush(Ink))
            using (var line = new Pen(Mint, 2.3f))
            {
                g.FillPath(bg, box);
                line.StartCap = line.EndCap = LineCap.Round;
                g.DrawArc(line, 5, 5, 22, 22, -28, 324);
                g.DrawArc(line, 10, 10, 12, 12, -16, 304);
                g.DrawLine(line, 16, 16, 25, 7);
                g.FillEllipse(Brushes.White, 13.7f, 13.7f, 4.6f, 4.6f);
            }
            g.Restore(saved);
        }

        public static void Text(Graphics g, string text, float x, float y, float size, Color color,
            bool bold = false, string face = "Microsoft YaHei UI", bool right = false)
        {
            using (var font = new Font(face, size, bold ? FontStyle.Bold : FontStyle.Regular, GraphicsUnit.Pixel))
            using (var brush = new SolidBrush(color))
            using (var format = new StringFormat(StringFormat.GenericTypographic))
            {
                format.Alignment = right ? StringAlignment.Far : StringAlignment.Near;
                format.LineAlignment = StringAlignment.Center;
                g.DrawString(text, font, brush, x, y, format);
            }
        }
    }

    sealed class ActionButton : Button
    {
        readonly float zoom;
        public string Glyph;
        readonly bool primary, bordered;
        bool hover, down;
        public ActionButton(float scale, string icon, bool main, bool border)
        {
            zoom = scale;
            Glyph = icon;
            primary = main;
            bordered = border;
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            Cursor = Cursors.Hand;
            DoubleBuffered = true;
            ForeColor = main ? Color.White : Art.Ink;
        }
        protected override void OnMouseEnter(EventArgs e) { hover = true; base.OnMouseEnter(e); Invalidate(); }
        protected override void OnMouseLeave(EventArgs e) { hover = down = false; base.OnMouseLeave(e); Invalidate(); }
        protected override void OnMouseDown(MouseEventArgs e) { down = true; base.OnMouseDown(e); Invalidate(); }
        protected override void OnMouseUp(MouseEventArgs e) { down = false; base.OnMouseUp(e); Invalidate(); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(BackColor);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;
            g.ScaleTransform(zoom, zoom);
            float w = Width / zoom, h = Height / zoom;
            Color fg = Enabled ? ForeColor : Art.Hex(0x83949F);
            Color bg = primary && Enabled ? Art.Hex(down ? 0x005449 : hover ? 0x00675F : 0x007C70)
                : (hover && Enabled || !Enabled && bordered) ? Art.Hex(0xEFF5F6) : BackColor;
            using (var box = Art.Box(1, 1, w - 2, h - 2, 8))
            using (var brush = new SolidBrush(bg))
            using (var pen = new Pen(Focused && ShowFocusCues ? Art.Mint : Art.Line, Focused && ShowFocusCues ? 2 : 1))
            {
                g.FillPath(brush, box);
                if (bordered && !primary || Focused && ShowFocusCues) g.DrawPath(pen, box);
            }
            float mid = h / 2;
            float left = Text.Length == 0 ? (w - 16) / 2 : (w - 24 - Text.Length * (bordered ? 14 : 13)) / 2;
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
            if (Glyph == "\uE838")
            {
                using (var pen = new Pen(fg, 1.4f) { LineJoin = LineJoin.Round })
                {
                    g.TranslateTransform(left, mid - 8);
                    g.DrawPolygon(pen, new Point[] { new Point(1, 2), new Point(6, 2), new Point(8, 4),
                        new Point(15, 4), new Point(15, 14), new Point(1, 14) });
                    g.DrawLine(pen, 1, 6, 15, 6);
                }
                return;
            }
            Art.Text(g, Glyph, left, mid, 16, fg, false, "Segoe MDL2 Assets");
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;
            Art.Text(g, Text, left + 24, mid, bordered ? 14 : 13, fg, primary);
        }
    }

    sealed class Dashboard : Form
    {
        readonly float zoom;
        readonly ToolTip tips = new ToolTip();
        public readonly ActionButton Mark, Report, Folder, Toggle;
        Status state;
        double?[] history;
        string message;
        public Dashboard()
        {
            AutoScaleMode = AutoScaleMode.None;
            using (var g = Graphics.FromHwnd(IntPtr.Zero)) zoom = g.DpiX / 96f;
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            Text = "DevPort Radar";
            BackColor = Color.White;
            DoubleBuffered = true;
            KeyPreview = true;
            ClientSize = new Size(Px(380), Px(420));
            Mark = Add(19, 310, 169, 45, "\uE7C1", "标记卡顿", "记录刚才的卡顿", true, true);
            Report = Add(194, 310, 167, 45, "\uE9D2", "查看报告", "生成并打开本次离线报告", false, true);
            Folder = Add(287, 11, 34, 34, "\uE838", "", "打开会话目录");
            var close = Add(328, 11, 34, 34, "\uE8BB", "", "收起到托盘，保留采集");
            close.Click += delegate { Close(); };
            Toggle = Add(254, 374, 110, 34, "\uE71A", "停止采集", "开始或安全停止采集");
            KeyDown += delegate(object sender, KeyEventArgs e) { if (e.KeyCode == Keys.Escape) Close(); };
        }

        int Px(int x) { return (int)Math.Round(x * zoom); }

        ActionButton Add(int x, int y, int w, int h, string glyph, string title, string tip,
            bool primary = false, bool border = false)
        {
            var b = new ActionButton(zoom, glyph, primary, border) {
                Bounds = new Rectangle(Px(x), Px(y), Px(w), Px(h)), Text = title,
                AccessibleName = title == "" ? tip : title
            };
            Controls.Add(b);
            tips.SetToolTip(b, tip);
            return b;
        }

        [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd, int id, ref int value, int size);
        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            int rounded = 2;
            DwmSetWindowAttribute(Handle, 33, ref rounded, 4);
        }

        [StructLayout(LayoutKind.Sequential)]
        struct NativeRect { public int Left, Top, Right, Bottom; }

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern IntPtr FindWindow(string className, string title);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr hwnd, out NativeRect rect);
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);

        static Rectangle Overflow(Rectangle area)
        {
            foreach (var name in new[] { "TopLevelWindowForOverflowXamlIsland", "NotifyIconOverflowWindow" })
            {
                var hwnd = FindWindow(name, null);
                NativeRect r;
                if (hwnd == IntPtr.Zero || !IsWindowVisible(hwnd) || !GetWindowRect(hwnd, out r)) continue;
                var bounds = Rectangle.FromLTRB(r.Left, r.Top, r.Right, r.Bottom);
                if (area.IntersectsWith(bounds)) return bounds;
            }
            return Rectangle.Empty;
        }

        internal static Point Place(Rectangle area, Size size, Rectangle flyout, int gap)
        {
            int right = Math.Max(area.Left, area.Right - size.Width - gap);
            int bottom = Math.Max(area.Top, area.Bottom - size.Height - gap);
            var home = new Point(right, bottom);
            if (flyout.IsEmpty) return home;
            flyout.Inflate(gap, gap);
            foreach (var point in new[] { home, new Point(flyout.Left - size.Width, bottom),
                new Point(right, flyout.Top - size.Height), new Point(flyout.Right, bottom),
                new Point(right, flyout.Bottom) })
            {
                var bounds = new Rectangle(point, size);
                if (area.Contains(bounds) && !bounds.IntersectsWith(flyout)) return point;
            }
            return home;
        }

        public void AvoidOverflow()
        {
            if (!Visible) return;
            var area = Screen.FromControl(this).WorkingArea;
            var flyout = Overflow(area);
            if (!flyout.IntersectsWith(Bounds)) return;
            Location = Place(area, Size, flyout, Px(12));
            // Very small desktops may not have room for both surfaces.
            if (flyout.IntersectsWith(Bounds)) Close();
        }

        public void Reveal()
        {
            var area = Screen.FromPoint(Cursor.Position).WorkingArea;
            Location = Place(area, Size, Overflow(area), Px(12));
            Show();
            SetForegroundWindow(Handle);
            Activate();
        }

        public void RefreshData(Status s, double?[] points, bool busy, string notice)
        {
            state = s;
            history = points;
            message = notice;
            Mark.Enabled = !busy && s.Active;
            Report.Enabled = !busy && s.Session != null && s.Tick > 0 && s.Health != Health.Stopping;
            Folder.Enabled = s.Session != null;
            Toggle.Enabled = !busy && (s.CanStart || s.CanStop);
            Toggle.Glyph = s.CanStart ? "\uE768" : "\uE71A";
            Toggle.Text = Toggle.AccessibleName = s.CanStart ? "开始采集" : "停止采集";
            Toggle.ForeColor = s.CanStart ? Art.Teal : Art.Hex(0xB44043);
            AccessibleDescription = s.Label + " " + s.Detail + " " + s.Duration;
            Invalidate();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) tips.Dispose();
            base.Dispose(disposing);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            if (state == null) return;
            var g = e.Graphics;
            g.ScaleTransform(zoom, zoom);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;
            using (var line = new Pen(Art.Line))
            {
                g.DrawRectangle(line, 0, 0, 379, 419);
                g.DrawLine(line, 20, 365, 360, 365);
            }
            Art.Logo(g, 20, 14, 29);
            Art.Text(g, "DevPort Radar", 58, 28, 17, Art.Ink, true, "Segoe UI");
            using (var box = Art.Box(20, 57, 340, 128, 14))
            using (var bg = new LinearGradientBrush(new Point(20, 57), new Point(360, 185), Art.Ink, Art.Hex(0x11474D)))
            using (var ring = new Pen(Color.FromArgb(26, Art.Mint)))
            using (var dot = new SolidBrush(Art.Dot(state.Health)))
            {
                g.FillPath(bg, box);
                var saved = g.Save();
                g.SetClip(box);
                for (int r = 26; r <= 156; r += 26) g.DrawEllipse(ring, 351 - r, 192 - r, 2 * r, 2 * r);
                g.DrawLine(ring, 351, 192, 282, 57);
                g.Restore(saved);
                g.FillEllipse(dot, 40, 78, 9, 9);
                g.DrawLine(ring, 208, 110, 208, 164);
            }
            var pale = Art.Hex(0xBED4DA);
            Art.Text(g, state.Label, 57, 82, 14, Color.White, true);
            Art.Text(g, state.Detail, 340, 82, 12, pale, false, "Microsoft YaHei UI", true);
            Art.Text(g, "本次时长", 40, 116, 12, pale);
            Art.Text(g, "采样数", 228, 116, 12, pale);
            Art.Text(g, state.Duration, 38, 146, state.Duration.Length > 8 ? 25 : 30, Color.White, true, "Segoe UI");
            string count = state.Tick.ToString("N0");
            Art.Text(g, count, 226, 146, count.Length > 7 ? 22 : 27, Color.White, true, "Segoe UI");
            DrawChart(g);
            string guard = state.Active ? (state.Guard ? "守护正常" : "无守护心跳") + "   ·   PID " + state.Pid
                : state.Health == Health.Stopped ? "本次采集已结束" : state.CanStart ? "可开始新会话" : state.Label;
            Art.Text(g, "\uEA18", 21, 391, 15, state.Guard ? Art.Teal : Art.Muted, false, "Segoe MDL2 Assets");
            Art.Text(g, guard, 44, 391, 12, Art.Muted);
        }

        void DrawChart(Graphics g)
        {
            Art.Text(g, "系统 CPU", 21, 209, 13, Art.Ink, true);
            string usage = history[59].HasValue ? history[59].Value.ToString("0.0") + "%" : "—";
            Art.Text(g, usage, 93, 209, 15, Art.Teal, true, "Segoe UI");
            double? peak = history.Max();
            double scale = Math.Max(25, Math.Ceiling((peak ?? 100) / 25) * 25);
            string period = state.Active ? "最近 60 秒" : "最后 60 秒";
            string hint = peak.HasValue ? period + "  ·  峰值 " + peak.Value.ToString("0.#") + "%" : "暂无采样";
            Art.Text(g, hint, 359, 209, 12, Art.Muted, false, "Microsoft YaHei UI", true);
            using (var grid = new Pen(Art.Line) { DashPattern = new float[] { 3, 4 } })
            using (var line = new Pen(Art.Teal, 1.8f) { LineJoin = LineJoin.Round })
            using (var fill = new LinearGradientBrush(new Point(0, 228), new Point(0, 279),
                Color.FromArgb(130, Art.Mint), Color.FromArgb(15, Art.Mint)))
            using (var dot = new SolidBrush(Art.Teal))
            {
                for (int y = 228; y <= 278; y += 25) g.DrawLine(grid, 22, y, 357, y);
                int i = 0;
                while (i < 60)
                {
                    if (!history[i].HasValue) { i++; continue; }
                    var points = new System.Collections.Generic.List<PointF>();
                    while (i < 60 && history[i].HasValue)
                    {
                        points.Add(new PointF(22 + i * 335f / 59, 278 - (float)(Math.Max(0, history[i].Value) * 50 / scale)));
                        i++;
                    }
                    var last = points[points.Count - 1];
                    if (points.Count > 1)
                    {
                        var stroke = points.ToArray();
                        points.Add(new PointF(last.X, 279));
                        points.Add(new PointF(points[0].X, 279));
                        g.FillPolygon(fill, points.ToArray());
                        g.DrawLines(line, stroke);
                    }
                    if (i == 60 || points.Count == 1) g.FillEllipse(dot, last.X - 3, last.Y - 3, 6, 6);
                }
            }
            string stats = state.Cpu.HasValue && state.Memory.HasValue
                ? string.Format("采集器  CPU {0:0.00}%   ·   {1:0.0} MiB", state.Cpu, state.Memory) : "暂无采集器数据";
            Art.Text(g, message ?? stats, 21, 294, 12, message == null ? Art.Muted : Art.Teal);
            if (message == null && state.Active)
                Art.Text(g, state.Hotkey ? "Ctrl + Alt + F9" : "热键不可用", 359, 294, 12, Art.Muted, false, "Microsoft YaHei UI", true);
        }
    }
}
