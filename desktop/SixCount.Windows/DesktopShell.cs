using System.Runtime.InteropServices;
using SixCount.DesignPreview;

namespace SixCount.Windows;

internal sealed partial class MainWindow
{
    private static readonly Color Navy = Color.FromArgb(24, 48, 79), Blue = Color.FromArgb(0, 98, 238),
        Quiet = Color.FromArgb(76, 89, 109);
    private static Color Border => Line;
    private static Color Picked => Selected;
    private readonly Font body = new("Microsoft YaHei UI", 10), small = new("Microsoft YaHei UI", 9),
        strong = new("Microsoft YaHei UI", 11, FontStyle.Bold), title = new("Microsoft YaHei UI", 21, FontStyle.Bold);
    private readonly Label heading = new(), headingIcon = new(), currentAccount = new(), statusText = new();
    private readonly Label configSummary = new(), queuePath = new();
    private readonly Panel work = new() { Dock = DockStyle.Fill, Margin = Padding.Empty };
    private TableLayoutPanel navigation = null!;
    private readonly Dictionary<string, Control> pages = new();
    private readonly DataGridView roomsGrid = new(), accountGrid = new();
    private Button testServer = null!, editGroups = null!;
    private readonly System.Windows.Forms.Timer authorization = new() { Interval = 30000 };
    private DesktopSession? session;
    private bool queueChecked, ending, checkingAuth;
    private bool serverReachable;
    private string? adapterNetwork;
    internal bool ReopenLogin { get; private set; }
    internal string NextLoginNotice { get; private set; } = "";
    internal string SelectedState => dataFile;
    internal string SelectedConfig => adapterConfig;
    private string page = "运行台";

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
    private void BuildNavigation()
    {
        navigation.SuspendLayout();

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

    private void BuildShell()
    {
        var shell = Grid([-168, 100], [64, -1, 31]);
        navigation = Grid([100], [122, 50, 50, 50, 50, -1]);
        navigation.BackColor = Navy;
        navigation.Padding = new Padding(10, 0, 10, 0);
        BuildNavigation();
        shell.Controls.Add(navigation, 0, 0);
        shell.SetRowSpan(navigation, 2);
        var header = Grid([-38, 100, -200], [-1]);
        header.Padding = new Padding(22, 0, 15, 0);
        headingIcon.Font = new Font("Segoe MDL2 Assets", 17);
        headingIcon.ForeColor = Blue;
        heading.Font = title;
        foreach (var label in new[] {headingIcon, heading, currentAccount}) {
            label.Dock = DockStyle.Fill;
            label.TextAlign = ContentAlignment.MiddleLeft;
            label.AutoEllipsis = true;
        }
        currentAccount.TextAlign = ContentAlignment.MiddleRight;
        currentAccount.Cursor = Cursors.Hand;
        currentAccount.Click += (_, _) => Navigate("设置");
        header.Controls.Add(headingIcon, 0, 0);
        header.Controls.Add(heading, 1, 0);
        header.Controls.Add(currentAccount, 2, 0);
        shell.Controls.Add(header, 1, 0);
        work.Padding = new Padding(20, 4, 20, 14);
        shell.Controls.Add(work, 1, 1);
        var status = BuildStatusBar();
        shell.Controls.Add(status, 0, 2);
        shell.SetColumnSpan(status, 2);
        Controls.Add(shell);
        pages.Add("运行台", BuildLogPage());
        pages.Add("微信列表", BuildAccountPage());
        pages.Add("群管理", BuildGroupsPage());
        pages.Add("设置", BuildSettingsPage());
        foreach (var view in pages.Values) { view.Visible = false; work.Controls.Add(view); }
        Navigate("运行台");
        authorization.Tick += async (_, _) => await CheckServerAsync();
    }

    private void Navigate(string next)
    {
        page = next;
        work.SuspendLayout();
        var view = pages[next];
        view.Visible = true;
        view.BringToFront();
        foreach (var other in pages.Values) if (other != view) other.Visible = false;
        foreach (var tab in navigation.Controls.OfType<DeskButton>()) {
            tab.BackColor = tab.Text == next ? Blue : Navy;
            tab.FlatAppearance.MouseOverBackColor = tab.Text == next ? Blue : Color.FromArgb(42, 73, 109);
        }
        heading.Text = next;
        headingIcon.Text = Glyph(next);
        work.ResumeLayout(true);
    }

    private Control BuildLogPage()
    {
        var grid = Grid([100], [78, 54, -1, 38, 0]);
        var strip = Grid([-48, 48, 52, -128], [-1]);
        strip.Padding = new Padding(12, 7, 9, 7);
        var chatIcon = Caption(Glyph("微信列表"), headingIcon.Font, Green);
        strip.Controls.Add(chatIcon, 0, 0);
        var account = Grid([100], [-1, -1]);
        account.BackColor = Panel;
        var subtitle = Caption("绑定机器人微信", small, Quiet);
        subtitle.TextAlign = ContentAlignment.BottomLeft;
        account.Controls.Add(subtitle, 0, 0);
        robotAccount.Font = strong;
        account.Controls.Add(robotAccount, 0, 1);
        strip.Controls.Add(account, 1, 0);
        statusText.Dock = DockStyle.Fill;
        statusText.TextAlign = ContentAlignment.MiddleLeft;
        listenStatus.TextChanged += (_, _) => {
            statusText.Text = listenStatus.Text;
            statusText.ForeColor = paused ? Amber : Quiet;
        };
        statusText.Text = listenStatus.Text;
        strip.Controls.Add(statusText, 2, 0);
        pauseButton = ActionButton("暂停监听", async () => await TogglePauseAsync(), primary: true);
        pauseButton.Canvas = Panel;
        pauseButton.Enabled = false;
        strip.Controls.Add(pauseButton, 3, 0);
        grid.Controls.Add(Card(strip, Panel, 5), 0, 0);

        var filters = Grid([100, -150, -112, -180], [-1]);
        listTitle.Font = strong; listTitle.Text = "消息记录";
        filters.Controls.Add(listTitle, 0, 0);
        filters.Controls.Add(scopes, 1, 0);
        direction.Dock = search.Dock = DockStyle.None;
        direction.Anchor = search.Anchor = AnchorStyles.Left | AnchorStyles.Right;
        direction.AccessibleName = "收发方向"; search.AccessibleName = "搜索消息或昵称";
        filters.Controls.Add(direction, 2, 0); filters.Controls.Add(search, 3, 0);
        grid.Controls.Add(filters, 0, 1);
        grid.Controls.Add(log, 0, 2);
        var pager = Grid([100, -100, -92, -92], [-1]);
        total.Anchor = AnchorStyles.Left;
        pager.Controls.Add(total, 0, 0);
        var inspect = ActionButton("消息详情", () => {
            grid.RowStyles[4].Height = grid.RowStyles[4].Height == 0 ? D(123) : 0;
            grid.PerformLayout();
        }, plain: true);
        pager.Controls.Add(inspect, 1, 0);
        log.CellDoubleClick += (_, e) => { if (e.RowIndex >= 0) inspect.PerformClick(); };
        pager.Controls.Add(older, 2, 0); pager.Controls.Add(newest, 3, 0);
        grid.Controls.Add(pager, 0, 3);
        var detailPane = Grid([-225, 100], [-1, 26]);
        details.Dock = preview.Dock = DockStyle.Fill;
        details.Font = small;
        detailPane.Controls.Add(details, 0, 0); detailPane.SetRowSpan(details, 2);
        detailPane.Controls.Add(preview, 1, 0);
        var extra = Grid([100, -145], [-1]);
        uploadHint.MaximumSize = Size.Empty;
        extra.Controls.Add(uploadHint, 0, 0); extra.Controls.Add(related, 1, 0);
        detailPane.Controls.Add(extra, 1, 1); grid.Controls.Add(detailPane, 0, 4);
        ShowSelection();
        return grid;
    }

    private static void SetupTable(DataGridView table, params string[] columns)
    {
        table.Dock = DockStyle.Fill;
        table.BackgroundColor = Paper; table.BorderStyle = BorderStyle.None;
        table.AllowUserToAddRows = table.AllowUserToDeleteRows = table.AllowUserToResizeRows = false;
        table.RowHeadersVisible = false; table.ReadOnly = true; table.MultiSelect = false;
        table.AutoSizeColumnsMode = DataGridViewAutoSizeColumnsMode.Fill;
        table.SelectionMode = DataGridViewSelectionMode.FullRowSelect;
        table.EnableHeadersVisualStyles = false; table.GridColor = Line;
        table.CellBorderStyle = DataGridViewCellBorderStyle.SingleHorizontal;
        table.ColumnHeadersDefaultCellStyle.BackColor = Panel;
        table.DefaultCellStyle.SelectionBackColor = Selected; table.DefaultCellStyle.SelectionForeColor = Ink;
        table.ColumnHeadersHeight = 37; table.RowTemplate.Height = 39;
        foreach (var column in columns) table.Columns.Add(column, column);
    }

    private Control BuildAccountPage()
    {
        var view = Grid([100], [55, -1]);
        var bar = Grid([100, -140], [-1]);
        bar.Controls.Add(Caption("已绑定的微信", strong), 0, 0);
        adapterButton = ActionButton("启动适配器", async () => await ToggleAdapterAsync(), primary: true);
        if (!File.Exists(adapterExecutable)) adapterButton.Text = "未安装适配器";
        adapterButton.Enabled = false; bar.Controls.Add(adapterButton, 1, 0);
        view.Controls.Add(bar, 0, 0);
        SetupTable(accountGrid, "名称", "微信 ID", "连接状态");
        view.Controls.Add(accountGrid, 0, 1);
        return view;
    }

    private Control BuildGroupsPage()
    {
        var view = Grid([100], [55, -1, 32]);
        var bar = Grid([100, -145], [-1]);
        bar.Controls.Add(Caption("账号授权群聊", strong), 0, 0);
        editGroups = ActionButton("编辑群开关", ShowGroupSettings, primary: true);
        editGroups.Enabled = false; bar.Controls.Add(editGroups, 1, 0);
        view.Controls.Add(bar, 0, 0);
        SetupTable(roomsGrid, "群名称", "绑定群 ID", "客户账号", "监听", "自动回执");
        roomsGrid.Columns[1].FillWeight = 155;
        view.Controls.Add(roomsGrid, 0, 1);
        view.Controls.Add(Caption("群改名后仍按绑定群 ID 识别。", small, Quiet), 0, 2);
        return view;
    }

    private Control BuildSettingsPage()
    {
        try { updateStatus.Text = DesktopUpdate.Notice; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
        var view = Grid([100], [45, 63, 63, 45, 58, 45, 60, 40, -1]);
        view.Controls.Add(Caption("连接设置", strong), 0, 0);
        TableLayoutPanel Field(string caption, Control value, Control action) {
            var row = Grid([-94, 100, -138], [-1]);
            row.Padding = new Padding(10, 3, 8, 3);
            row.Controls.Add(Caption(caption, small, Quiet), 0, 0);
            value.Dock = DockStyle.Fill;
            if (value is Label label) { label.TextAlign = ContentAlignment.MiddleLeft; label.AutoEllipsis = true; }
            row.Controls.Add(value, 1, 0); row.Controls.Add(action, 2, 0);
            return row;
        }
        testServer = ActionButton("测试连接", async () => await CheckServerAsync(manual: true), primary: true);
        view.Controls.Add(Card(Field("服务器地址", configSummary, testServer), Panel), 0, 1);
        view.Controls.Add(Field("本机队列", queuePath, ActionButton("选择队列", OpenDataFile)), 0, 2);
        view.Controls.Add(Caption("客户账号", strong), 0, 3);
        view.Controls.Add(Field("当前登录", sessionName, ActionButton("退出登录", async () => await EndSessionAsync())), 0, 4);
        view.Controls.Add(Caption("软件更新", strong), 0, 5);
        var checkUpdate = ActionButton("检查更新", async () => await CheckUpdateAsync());
        view.Controls.Add(Card(Field("当前版本", Caption(DesktopUpdate.CurrentVersion), checkUpdate), Panel), 0, 6);
        view.Controls.Add(updateStatus, 0, 7);
        return view;
    }

    private readonly Label updateStatus = new() { Dock = DockStyle.Fill, AutoEllipsis = true };
    private bool updatingClient;

    private async Task CheckUpdateAsync()
    {
        if (session is null || ending || updatingClient) return;
        updatingClient = true;
        updateStatus.Text = "正在检查更新…";
        try
        {
            var release = await DesktopUpdate.CheckAsync(session);
            if (IsDisposed || ending) return;
            if (release is null) { updateStatus.Text = "当前已是最新版本。"; return; }
            if (MessageBox.Show(this, $"可升级到 {release.Version}。升级会暂时关闭客户端，本机队列和配置会保留。现在升级？",
                "确认升级", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
            {
                updateStatus.Text = $"可用新版 {release.Version}。";
                return;
            }
            updateStatus.Text = "正在下载并校验更新包…";
            using var timeout = new CancellationTokenSource(TimeSpan.FromMinutes(8));
            await DesktopUpdate.StageAsync(session, release, timeout.Token);
            if (IsDisposed || ending) return;
            DesktopUpdate.Request(release);
            await EndSessionAsync(reopen: false);
        }
        catch (Exception error) when (IsReadError(error) || error is UnauthorizedAccessException or InvalidDataException
                    or HttpRequestException or OperationCanceledException or FormatException or ArgumentException
                    or System.Security.Cryptography.CryptographicException)
        {
            if (!IsDisposed && !ending) updateStatus.Text = $"更新未完成。{OneLine(error.Message)}";
        }
        finally { updatingClient = false; }
    }

    private readonly Label sessionName = new();
    private void RenderManagement()
    {
        if (session is null) return;
        var grant = session.Grant;
        string state = wechatStatus.Text ?? "";
        var rows = grant.Groups.Select(g => {
            var b = bindings.FirstOrDefault(b => b.ChatId == g.ChatId && b.WechatId == g.WechatId);
            string name = groups.FirstOrDefault(r => r.ChatId == g.ChatId)?.ChatName ?? g.Name;
            return new[] {name, g.WechatId, grant.Username, b is null ? "未登记" : b.Listening ? "开启" : "关闭",
                b is null ? "未登记" : b.Replies ? "开启" : "关闭"};
        }).ToArray();
        SyncTable(roomsGrid, rows);
        SyncTable(accountGrid, [[selectedProfile?.AccountName ?? grant.Robot, grant.Robot, state]]);
        editGroups.Enabled = queueChecked && queueAvailable && bindings.Length > 0;
        queuePath.Text = dataFile;
        configSummary.Text = session.Profile.Server;
        currentAccount.Text = "客户账号 / " + grant.Username + "  ⌄";
        sessionName.Text = grant.Username;
    }

    private static void SyncTable(DataGridView grid, string[][] rows)
    {
        if (grid.Rows.Count == rows.Length && rows.Select((r, i) => r.SequenceEqual(
            grid.Rows[i].Cells.Cast<DataGridViewCell>().Select(c => c.Value as string))).All(same => same)) return;
        grid.Rows.Clear();
        foreach (var cells in rows) grid.Rows.Add(cells);
        grid.ClearSelection();
    }

    private async Task EndSessionAsync(bool reopen = true, string reason = "")
    {
        if (ending || IsDisposed || session is null) return;
        ending = true; authorization.Stop(); polling.Stop(); filterDelay.Stop();
        Opacity = 0; Enabled = false;
        foreach (Form child in OwnedForms) child.Close();
        var running = managedAdapter;
        StopAdapter();
        if (running is not null) await running.Completion;
        await session.LogoutAsync();
        if (IsDisposed) return;
        ReopenLogin = reopen;
        NextLoginNotice = reason;
        Close();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) { authorization.Dispose(); session?.Dispose(); }
        base.Dispose(disposing);
        if (disposing) foreach (var f in new[] { body, strong, small, title }) f.Dispose();
    }
}
