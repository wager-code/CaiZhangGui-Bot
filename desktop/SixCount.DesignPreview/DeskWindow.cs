using System.Runtime.InteropServices;

namespace SixCount.DesignPreview;

internal sealed partial class DeskWindow : Form
{
    private static readonly Color Ink = Color.FromArgb(23, 32, 48);
    private static readonly Color Quiet = Color.FromArgb(76, 89, 109);
    private static readonly Color Border = Color.FromArgb(210, 217, 227);
    private static readonly Color Surface = Color.FromArgb(238, 244, 252);
    private static readonly Color Blue = Color.FromArgb(0, 98, 238);
    private static readonly Color Picked = Color.FromArgb(232, 240, 254);
    private static readonly Color Good = Color.FromArgb(24, 109, 71);
    private static readonly Color Amber = Color.FromArgb(155, 89, 6);
    private readonly Font body = new("Microsoft YaHei UI", 11);
    private readonly Font strong = new("Microsoft YaHei UI", 11, FontStyle.Bold);
    private readonly Font small = new("Microsoft YaHei UI", 9);
    private readonly Font title = new("Microsoft YaHei UI", 22, FontStyle.Bold);
    private readonly Font tabFont = new("Microsoft YaHei UI", 12, FontStyle.Bold);
    private readonly DemoSession data = new();
    private readonly Panel work = new() { Dock = DockStyle.Fill, Margin = Padding.Empty };
    private readonly Label footer = new() { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };
    private static readonly Color Navy = Color.FromArgb(24, 48, 79);
    private readonly TableLayoutPanel shell;
    private readonly TableLayoutPanel navigation;
    private readonly TableLayoutPanel header;
    private readonly Label heading;
    private readonly Label headingIcon;
    private readonly Font symbols = new("Segoe MDL2 Assets", 16);
    private readonly ContextMenuStrip accountMenu = new();
    private string page = "运行台";
    private string? groupFilter;
    private string query = "";
    private int? expanded = 9;
    private Form? loginWindow;
    private const int DisableDwmTransitions = 3;
    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, uint bytes);
    [DllImport("dwmapi.dll")]
    private static extern int DwmFlush();

    private static void DisableTransitionAnimation(Control window)
    {
        int value = 1;
        DwmSetWindowAttribute(window.Handle, DisableDwmTransitions, ref value, sizeof(int));
    }
    private TableLayoutPanel? logBody;
    private Label? matchCount;
    private readonly record struct GroupChoice(string? Id, string Caption)
    {
        public override string ToString() => Caption;
    }

    public DeskWindow(bool openDemo)
    {
        Text = "六叔统计机器人  |  桌面界面预览";
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = body;
        ForeColor = Ink;
        BackColor = Color.White;
        ClientSize = new Size(1136, 716);
        MinimumSize = new Size(850, 572);
        StartPosition = FormStartPosition.CenterScreen;
        shell = Grid([-168, 100], [64, -1, 33]);
        navigation = Grid([100], [122, 50, 50, 50, 50, -1]);
        navigation.BackColor = Navy;
        navigation.Padding = new Padding(D(10), 0, D(10), 0);
        shell.Controls.Add(navigation, 0, 0);
        shell.SetRowSpan(navigation, 2);
        header = Grid([-34, 100, -176], [-1]);
        header.Padding = new Padding(D(24), 0, D(20), 0);
        headingIcon = Caption("", symbols, Blue);
        heading = Caption("", title);
        header.Controls.Add(headingIcon, 0, 0);
        header.Controls.Add(heading, 1, 0);
        var accountButton = ActionButton("演示账号 / demo  ⌄", () =>
            accountMenu.Show(header, new Point(header.Width - D(180), header.Height - D(4))), plain: true);
        accountButton.ForeColor = Quiet;
        accountButton.Font = small;
        header.Controls.Add(accountButton, 2, 0);
        accountMenu.Items.Add("账号设置", null, (_, _) => Navigate("设置"));
        accountMenu.Items.Add("退出演示账号", null, (_, _) => SignOut());
        shell.Controls.Add(header, 1, 0);
        shell.Controls.Add(work, 1, 1);
        footer.Padding = new Padding(D(20), 0, 0, 0);
        footer.Font = small; footer.ForeColor = Quiet; footer.BackColor = Surface;
        shell.Controls.Add(footer, 0, 2);
        shell.SetColumnSpan(footer, 2);
        Controls.Add(shell);
        BuildNavigation();
        work.Padding = new Padding(D(20), D(4), D(20), D(14));
        footer.Text = "演示环境     │     本机预览队列     │     客户账号  demo";
        Navigate("运行台");
        if (!openDemo) {
            Opacity = 0;
            Shown += (_, _) => BeginInvoke(ShowLogin);
        }
    }

    private int D(int units) => LogicalToDeviceUnits(units);

    // Positive columns are percentages; negative columns reserve logical pixels.
    private TableLayoutPanel Grid(int[] columns, int[] rows)
    {
        var grid = new TableLayoutPanel { Dock = DockStyle.Fill, Margin = Padding.Empty,
            ColumnCount = columns.Length, RowCount = rows.Length, BackColor = Color.White };
        foreach (int c in columns)
            grid.ColumnStyles.Add(c < 0 ? new(SizeType.Absolute, D(-c)) : new(SizeType.Percent, c));
        foreach (int r in rows)
            grid.RowStyles.Add(r < 0 ? new(SizeType.Percent, -r) : new(SizeType.Absolute, D(r)));
        return grid;
    }

    private static Panel Line() => new() { Dock = DockStyle.Fill, BackColor = Border, Margin = Padding.Empty };
    private Label Caption(string text, Font? font = null, Color? color = null) => new()
    {
        Text = text, Font = font ?? body, ForeColor = color ?? Ink, Dock = DockStyle.Fill,
        TextAlign = ContentAlignment.MiddleLeft, Margin = Padding.Empty, AutoEllipsis = true
    };
    private DeskButton ActionButton(string text, Action action, bool primary = false, bool plain = false)
    {
        var button = new DeskButton { Text = text, AccessibleName = text, AutoEllipsis = true,
            BackColor = primary ? Blue : Color.White, ForeColor = primary ? Color.White : plain ? Blue : Ink,
            FlatStyle = FlatStyle.Flat, Font = primary ? strong : body, Cursor = Cursors.Hand,
            Dock = DockStyle.Fill, Margin = new Padding(D(4), D(5), D(4), D(5)), UseVisualStyleBackColor = false };
        button.FlatAppearance.BorderColor = Border;
        button.FlatAppearance.BorderSize = primary || plain ? 0 : 1;
        button.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(10, 62, 161) : Picked;
        button.FlatAppearance.MouseDownBackColor = primary ? Color.FromArgb(10, 48, 126) : Color.FromArgb(211, 226, 250);
        button.Click += (_, _) => action();
        return button;
    }

    private static void Clear(Control container)
    {
        foreach (Control c in container.Controls.Cast<Control>().ToArray()) c.Dispose();
    }
    private void Navigate(string next)
    {
        page = next;
        logBody = null;
        matchCount = null;
        // Construct the replacement while the current page still owns the visible frame.
        var replacement = next switch {
            "微信列表" => WechatPage(), "群管理" => GroupPage(), "设置" => SettingsPage(),
            "待核对" => LogPage(true), _ => LogPage(false)
        };
        var previous = work.Controls.Cast<Control>().ToArray();
        work.SuspendLayout();
        try {
            heading.Text = next;
            headingIcon.Text = Glyph(next);
            foreach (var tab in navigation.Controls.OfType<DeskButton>()) {
                bool current = tab.Text == page || (page == "待核对" && tab.Text == "运行台");
                tab.BackColor = current ? Blue : Navy;
                tab.FlatAppearance.MouseOverBackColor = current ? Blue : Color.FromArgb(42, 73, 109);
            }
            replacement.Bounds = work.DisplayRectangle;
            work.Controls.Add(replacement);
            replacement.BringToFront();
            foreach (var old in previous) old.Dispose();
        } finally {
            work.ResumeLayout(true);
        }
    }

    private static string Glyph(string name) => name switch {
        "运行台" => "\uE768", "微信列表" => "\uE8F2", "群管理" => "\uE716", "设置" => "\uE713", _ => "\uE9D5"
    };
    private Control Card(Control content, Color fill, int inset = 1)
    {
        var card = new DeskCard { Dock = DockStyle.Fill, Margin = Padding.Empty, Padding = new Padding(D(inset)),
            Fill = fill, BackColor = Color.Transparent };
        content.BackColor = fill;
        card.Controls.Add(content);
        return card;
    }
    private void SignOut()
    {
        Opacity = 0;
        groupFilter = null; query = ""; expanded = null;
        Navigate("运行台");
        ShowLogin();
    }

    private void ShowLogin()
    {
        if (loginWindow != null || IsDisposed) return;
        using var login = new Form {
            Text = Text, Font = body, AutoScaleMode = AutoScaleMode.Dpi, AutoScaleDimensions = new SizeF(96, 96),
            StartPosition = FormStartPosition.Manual, MinimumSize = MinimumSize,
            Bounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds,
            WindowState = WindowState, ShowInTaskbar = false, BackColor = Surface
        };
        loginWindow = login;
        try {
            login.Controls.Add(LoginPage(login));
            DisableTransitionAnimation(this);
            DisableTransitionAnimation(login);
            if (login.ShowDialog(this) == DialogResult.OK) Activate();
            else Close();
        } finally {
            loginWindow = null;
        }
    }

    private void EnterDashboard()
    {
        if (loginWindow is not { } login) return;
        // Windows composes the two top-level surfaces independently. Keep the
        // opaque login window in front until the dashboard has its final frame.
        if (login.WindowState == FormWindowState.Normal) {
            WindowState = FormWindowState.Normal;
            Bounds = login.Bounds;
        } else {
            if (WindowState != login.WindowState) {
                Bounds = login.RestoreBounds;
                WindowState = login.WindowState;
            }
        }
        Opacity = 1;
        // Paint all child HWNDs behind the still-opaque dialog. Wait for the
        // compositor to present that surface before dismissing its cover.
        Refresh();
        DwmFlush();
        login.DialogResult = DialogResult.OK;
    }

    private void SelectAccount(DemoAccount account)
    {
        if (data.Active.Id == account.Id) return;
        data.Bind(account); groupFilter = null; query = ""; expanded = null;
    }
    private void BuildNavigation()
    {
        navigation.SuspendLayout();
        Clear(navigation);
        {
            var brand = Grid([100], [68, 35]);
            brand.BackColor = Navy;
            brand.Padding = new Padding(0, D(10), 0, 0);
            brand.Controls.Add(new RobotMark { Dock = DockStyle.Fill, ForeColor = Color.White,
                Margin = new Padding(0, D(6), 0, 0) }, 0, 0);
            var nameplate = Caption("六叔统计机器人", strong, Color.White);
            nameplate.TextAlign = ContentAlignment.TopCenter;
            brand.Controls.Add(nameplate, 0, 1);
            navigation.Controls.Add(brand, 0, 0);
            int i = 1;
            foreach (var name in new[] { "运行台", "微信列表", "群管理", "设置" }) {
                bool active = page == name || (page == "待核对" && name == "运行台");
                var btn = ActionButton(name, () => Navigate(name), plain: true);
                btn.Canvas = Navy;
                btn.Margin = new Padding(0,D(4),0,D(4));
                btn.BackColor = active ? Blue : Navy;
                btn.ForeColor = Color.White; btn.Font = strong;
                btn.FlatAppearance.MouseOverBackColor = active ? Blue : Color.FromArgb(42, 73, 109);
                btn.FlatAppearance.MouseDownBackColor = Color.FromArgb(12, 69, 155);
                var icon = new Bitmap(D(23), D(23));
                using (var g = Graphics.FromImage(icon)) {
                    g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
                    using var iconFont = new Font("Segoe MDL2 Assets", D(20), GraphicsUnit.Pixel);
                    g.DrawString(Glyph(name), iconFont, Brushes.White, PointF.Empty, StringFormat.GenericTypographic);
                }
                btn.Image = icon;
                navigation.Controls.Add(btn, 0, i++);
            }
        }
        navigation.ResumeLayout(true);
    }
    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (!disposing) return;
        accountMenu.Dispose();
        foreach (var font in new[] { body, strong, small, title, tabFont, symbols }) font.Dispose();
    }
}
