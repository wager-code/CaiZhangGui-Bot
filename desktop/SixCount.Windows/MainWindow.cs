using System.ComponentModel;
using System.Globalization;
using System.Text.Json;
using Timer = System.Windows.Forms.Timer;

namespace SixCount.Windows;

internal sealed partial class MainWindow : Form
{
    private static readonly Color Paper = Color.White;
    private static readonly Color Panel = Color.FromArgb(238, 244, 252);
    private static readonly Color Line = Color.FromArgb(215, 226, 240);
    private static readonly Color Ink = Color.FromArgb(23, 32, 48);
    private static readonly Color Muted = Color.FromArgb(89, 98, 93);
    private static readonly Color Green = Color.FromArgb(39, 91, 67);
    private static readonly Color Selected = Color.FromArgb(230, 240, 255);
    private static readonly Color Amber = Color.FromArgb(128, 80, 26);

    private readonly ConnectorReader reader;
    private readonly string adapterExecutable;
    private readonly string? selectionPath;
    private readonly Timer polling = new() { Interval = 2800 };
    private readonly Timer filterDelay = new() { Interval = 260 };
    private readonly ComboBox scopes = new() { DropDownStyle = ComboBoxStyle.DropDownList, AccessibleName = "筛选群聊", Anchor = AnchorStyles.Left | AnchorStyles.Right };
    private readonly Label listTitle = new() { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };
    private readonly ComboBox direction = new() { DropDownStyle = ComboBoxStyle.DropDownList, Dock = DockStyle.Fill };
    private readonly TextBox search = new() { Dock = DockStyle.Fill, MaxLength = 240, PlaceholderText = "搜索消息或昵称" };
    private readonly DataGridView log = new() { Dock = DockStyle.Fill };
    private readonly Label details = new() { Dock = DockStyle.Top, AutoSize = true };
    private readonly TextBox preview = new() { Dock = DockStyle.Top, Height = 132, Multiline = true, ReadOnly = true,
        ScrollBars = ScrollBars.Vertical };
    private readonly LinkLabel related = new() { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft,
        Margin = new Padding(3, 2, 3, 0), Visible = false };
    private readonly Label uploadHint = new() { Dock = DockStyle.Top, AutoSize = true, MaximumSize = new Size(242, 0),
        Margin = new Padding(3, 3, 3, 6), Visible = false };
    private readonly Label total = new() { AutoSize = true, Padding = new Padding(3, 5, 6, 0) };
    private readonly Button older = new() { Text = "更早消息", Enabled = false, Width = 83, Height = 27 };
    private readonly Button newest = new() { Text = "返回最新", Enabled = false, Width = 83, Height = 27 };
    private readonly ToolStripStatusLabel localStatus = new() { Text = "本机队列待检查" };
    private readonly ToolStripStatusLabel wechatStatus = new() { Text = "微信状态未验证" };
    private readonly ToolStripStatusLabel listenStatus = new() { Text = "本机监听未配置" };
    private readonly ToolStripStatusLabel serverStatus = new() { Text = "服务器待测试" };
    private readonly ToolStripStatusLabel queue = new() { Text = "待传 —" };
    private readonly ToolStripStatusLabel rejected = new() { Text = "", ForeColor = Amber };
    private readonly ToolStripStatusLabel replySync = new() { Visible = false, ForeColor = Amber, LinkColor = Amber };
    private readonly ToolStripStatusLabel notice = new() { Spring = true, TextAlign = ContentAlignment.MiddleRight };
    private string dataFile;
    private string adapterConfig;
    private AdapterProfile? selectedProfile;
    private string? queueAccount;
    private string adapterNotice = "";
    private AdapterProcess? managedAdapter;
    private MessageRow[] events = [];
    private Group[] groups = [];
    private GroupBinding[] bindings = [];
    private ReplyConflict[] replyConflicts = [];
    private long[] bindingReview = [];
    private SixCount.DesignPreview.DeskButton pauseButton = null!, adapterButton = null!;
    private readonly Label robotAccount = new() { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft, AutoEllipsis = true };
    private long reviewCount;
    private long? before;
    private long? nextBefore;
    private long? at;
    private long? requestedSelection;
    private bool refreshing;
    private bool updatingScopes;
    private bool changingPause;
    private bool queueAvailable;
    private bool paused;
    private bool closeAfterStop;
    private int generation;

    public MainWindow(ConnectorReader reader, string state, string adapterConfig, string adapterExecutable,
        string? selectionPath, string selectionNotice)
    {
        this.reader = reader;
        this.adapterConfig = adapterConfig;
        this.adapterExecutable = adapterExecutable;
        this.selectionPath = selectionPath;
        dataFile = state;
        Text = $"{Program.ProductName}  |  桌面客户端";
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(1136, 716);
        MinimumSize = new Size(870, 590);
        Font = body;
        BackColor = Paper;
        ForeColor = Ink;
        Opacity = 0;
        ConfigureGrid();
        BuildShell();
        notice.Text = adapterNotice = selectionNotice;
        if (File.Exists(adapterConfig))
        {
            try { SelectProfile(AdapterProfile.Read(adapterConfig)); }
            catch (Exception error) when (IsReadError(error) || error is ArgumentException or UnauthorizedAccessException)
            {
                notice.Text = adapterNotice = OneLine(error.Message);
            }
        }
        UpdateAccountStatus();

        direction.Items.AddRange(["全部方向", "只看收到", "只看发出"]);
        direction.SelectedIndex = 0;
        RenderScopes();
        scopes.SelectedIndexChanged += (_, _) => { if (!updatingScopes) ResetPage(); };
        direction.SelectedIndexChanged += (_, _) => ResetPage();
        search.TextChanged += (_, _) => ResetPage();
        log.CurrentCellChanged += (_, _) => ShowSelection();
        related.LinkClicked += (_, _) => OpenRelatedEvent();
        older.Click += (_, _) => { before = nextBefore; ScheduleRefresh(); };
        newest.Click += (_, _) => ResetPage();
        polling.Tick += async (_, _) => await RefreshData();
        filterDelay.Tick += async (_, _) => { filterDelay.Stop(); await RefreshData(); };
        Shown += (_, _) => BeginInvoke(ShowLogin);
        FormClosing += (_, args) =>
        {
            if (session is not null && !ending && args.CloseReason != CloseReason.WindowsShutDown)
            {
                args.Cancel = true;
                BeginInvoke(async () => await EndSessionAsync(reopen: false));
                return;
            }
            if (managedAdapter is null) return;
            StopAdapter();
            if (args.CloseReason == CloseReason.WindowsShutDown) return;
            closeAfterStop = true;
            args.Cancel = true;
        };
        FormClosed += (_, _) => { polling.Dispose(); filterDelay.Dispose(); };
    }

    private StatusStrip BuildStatusBar()
    {
        var status = new StatusStrip { Dock = DockStyle.Fill, SizingGrip = false, BackColor = Panel };
        foreach (var item in new[] { listenStatus, localStatus, serverStatus, queue })
        {
            item.BorderSides = ToolStripStatusLabelBorderSides.Right;
            item.Padding = new Padding(5, 0, 7, 0);
        }
        replySync.Click += (_, _) => { if (replyConflicts.Length != 0) ShowGroupSettings(); };
        status.Items.AddRange([serverStatus, queue, wechatStatus, listenStatus, localStatus, rejected, replySync, notice]);
        return status;
    }

    private void ConfigureGrid()
    {
        log.BorderStyle = BorderStyle.None;
        log.BackgroundColor = Paper;
        log.GridColor = Line;
        log.CellBorderStyle = DataGridViewCellBorderStyle.SingleHorizontal;
        log.ColumnHeadersBorderStyle = DataGridViewHeaderBorderStyle.Single;
        log.RowHeadersVisible = false;
        log.AllowUserToAddRows = false;
        log.AllowUserToDeleteRows = false;
        log.AllowUserToResizeRows = false;
        log.ReadOnly = true;
        log.MultiSelect = false;
        log.SelectionMode = DataGridViewSelectionMode.FullRowSelect;
        log.EnableHeadersVisualStyles = false;
        log.ColumnHeadersHeight = 32;
        log.RowTemplate.Height = 33;
        log.ColumnHeadersDefaultCellStyle.BackColor = Panel;
        log.ColumnHeadersDefaultCellStyle.ForeColor = Muted;
        log.ColumnHeadersDefaultCellStyle.SelectionBackColor = Panel;
        log.ColumnHeadersDefaultCellStyle.SelectionForeColor = Muted;
        log.DefaultCellStyle.SelectionBackColor = Selected;
        log.DefaultCellStyle.SelectionForeColor = Ink;
        log.AlternatingRowsDefaultCellStyle.BackColor = Color.FromArgb(248, 250, 254);
        log.AccessibleName = "消息日志";
        foreach ((string header, int width) in new[] { ("时间", 79), ("群聊", 88), ("收发", 60), ("发件人", 88), ("消息", 0), ("结果", 93) })
        {
            var column = new DataGridViewTextBoxColumn { HeaderText = header, SortMode = DataGridViewColumnSortMode.NotSortable };
            if (width == 0) column.AutoSizeMode = DataGridViewAutoSizeColumnMode.Fill;
            else column.Width = width;
            log.Columns.Add(column);
        }
    }

    private void RenderScopes()
    {
        var selected = scopes.SelectedItem as Scope;
        updatingScopes = true;
        scopes.BeginUpdate();
        scopes.Items.Clear();
        scopes.Items.Add(new Scope(null, false, "全部会话"));
        foreach (var group in groups) scopes.Items.Add(new Scope(group.ChatId, false, group.ChatName));
        scopes.Items.Add(new Scope(null, true, $"回执待核对  {reviewCount}"));
        int index = Enumerable.Range(0, scopes.Items.Count)
            .FirstOrDefault(i => scopes.Items[i] is Scope scope && scope.ChatId == selected?.ChatId && scope.Review == selected?.Review);
        scopes.SelectedIndex = index;
        scopes.EndUpdate();
        updatingScopes = false;
    }

    private async Task RefreshData()
    {
        if (refreshing || IsDisposed || session is null || ending) return;
        refreshing = true;
        int revision = generation;
        bool canInitialize = false;
        try
        {
            var scope = (Scope)scopes.SelectedItem!;
            var selectedDirection = direction.SelectedIndex switch { 1 => "received", 2 => "sent", _ => "all" };
            var result = await reader.InspectAsync(dataFile, scope.ChatId, selectedDirection, search.Text, scope.Review, before, at);
            if (IsDisposed || ending || revision != generation) return;
            canInitialize = result.UnverifiedEmpty && result.HistoricalBindings is not null &&
                result.HistoricalBindings.All(room => session!.Grant.Groups.Any(g => g.ChatId == room.ChatId && g.WechatId == room.WechatId));
            if (!session!.Allows(result) || (!result.QueueAvailable && File.Exists(dataFile)))
                throw new InvalidOperationException("此队列的机器人、服务器或历史群不在当前授权内。请在设置中选择对应队列。");
            queueChecked = true;
            adapterButton.Enabled = File.Exists(adapterExecutable) && adapterButton.Text != "正在停止…";
            if (reviewCount != result.Review || !groups.SequenceEqual(result.Groups))
            {
                reviewCount = result.Review;
                groups = result.Groups;
                RenderScopes();
            }
            listTitle.Text = scope.Review ? "回执待核对" : "消息记录";
            nextBefore = result.NextBefore;
            older.Enabled = nextBefore.HasValue;
            newest.Enabled = before.HasValue || at.HasValue;
            total.Text = result.Events.Length == 0 ? "没有匹配的消息" : $"本页 {result.Events.Length} 条";
            localStatus.Text = result.QueueAvailable ? "本机队列可读" : "本机队列尚未建立";
            queueAvailable = result.QueueAvailable;
            queueAccount = result.QueueAccount;
            UpdateAccountStatus();
            bindings = result.Bindings ?? [];
            bindingReview = result.BindingReview ?? [];
            paused = result.Paused;
            var network = managedAdapter is null ? null : result.AdapterNetwork;
            bool recheck = network == "authorization_denied" && network != adapterNetwork;
            adapterNetwork = network;
            UpdateServerStatus();
            wechatStatus.Text = QueueAccountMismatch ? "队列账号待核对" : result.AdapterState switch
            {
                "verified" => "微信账号及群绑定已验证",
                "wechat_closed" => "微信未运行",
                "source_unavailable" => "微信暂不可读",
                "binding_mismatch" => $"群 ID 待核对 {bindingReview.Length}",
                "server_account_mismatch" => "服务器授权账号不符",
                "read_failed" => "微信读取待恢复",
                "stopped" => "微信适配器已停止",
                "stale" => "微信状态更新超时",
                _ => "微信状态未验证",
            };
            UpdatePauseStatus();
            RenderManagement();
            queue.Text = result.QueueAvailable ? $"待传 {result.Pending} 条" : "待传 —";
            rejected.Text = result.Rejected == 0 ? "" : $"上传待核对 {result.Rejected}";
            ShowReplySyncStatus(result.ReplyConflicts, result.Delivery);
            notice.Text = adapterNotice;
            if (requestedSelection.HasValue || !events.SequenceEqual(result.Events)) RenderRows(result.Events, requestedSelection);
            requestedSelection = null;
            if (recheck) _ = CheckServerAsync();
        }
        catch (Exception error) when (error is IOException or InvalidOperationException or TimeoutException or JsonException or Win32Exception)
        {
            if (IsDisposed || revision != generation) return;
            queueChecked = canInitialize;
            adapterButton.Enabled = managedAdapter is not null || (canInitialize && File.Exists(adapterExecutable));
            groups = []; reviewCount = 0; RenderScopes();
            RenderRows([]);
            localStatus.Text = "本机读取失败";
            wechatStatus.Text = "微信状态未验证";
            queueAvailable = false;
            queueAccount = null;
            UpdateAccountStatus();
            bindings = [];
            bindingReview = [];
            UpdatePauseStatus();
            queue.Text = "待传 —";
            rejected.Text = "";
            ShowReplySyncStatus(null);
            older.Enabled = false;
            RenderManagement();
            total.Text = "数据暂不可用";
            notice.Text = canInitialize ? "空队列待验证，请在微信列表启动适配器。" : OneLine(error.Message);
        }
        finally
        {
            refreshing = false;
            if (!IsDisposed && revision != generation) filterDelay.Start();
        }
    }

    private void RenderRows(MessageRow[] rows, long? preferred = null)
    {
        long? selected = preferred ?? (log.CurrentRow?.Tag is MessageRow prior ? prior.Id : null);
        events = rows;
        log.Rows.Clear();
        foreach (var row in rows)
        {
            int index = log.Rows.Add(row.ObservedAt.LocalDateTime.ToString("HH:mm:ss"),
                row.ChatName, row.DirectionLabel, row.Sender, row.Preview, row.Outcome);
            var displayed = log.Rows[index];
            displayed.Tag = row;
            displayed.Cells[2].Style.ForeColor = row.Direction == "received" ? Green : Color.FromArgb(48, 94, 125);
            if (row.State == "unknown" || row.UploadState == "rejected") displayed.Cells[5].Style.ForeColor = Amber;
            if (row.UploadState == "accepted") displayed.Cells[5].Style.ForeColor = Green;
            if (row.Id == selected) log.CurrentCell = displayed.Cells[4];
        }
        ShowSelection();
    }

    private void ShowSelection()
    {
        if (log.CurrentRow?.Tag is not MessageRow row)
        {
            related.Visible = false;
            uploadHint.Visible = false;
            details.Text = "选择一条消息查看详情。";
            preview.Text = "";
            return;
        }
        details.Text = $"序号　#{row.Id}\r\n时间　{row.ObservedAt.LocalDateTime:yyyy-MM-dd HH:mm:ss}\r\n群聊　{row.ChatName}\r\n"
            + $"收发　{row.DirectionLabel}\r\n发件人　{row.Sender}\r\n结果　{row.Outcome}";
        preview.Text = row.Preview;
        uploadHint.Text = row.UploadDetail ?? "";
        uploadHint.ForeColor = row.UploadState == "rejected" ? Amber : Muted;
        uploadHint.Visible = !string.IsNullOrEmpty(uploadHint.Text);
        related.Text = row.Direction == "sent" ? "查看关联来信" : "查看最新回执";
        related.Visible = row.RelatedEventId.HasValue;
    }

    private void OpenRelatedEvent()
    {
        if (log.CurrentRow?.Tag is not MessageRow row || row.RelatedEventId is not long id) return;
        foreach (DataGridViewRow displayed in log.Rows)
        {
            if (displayed.Tag is MessageRow target && target.Id == id)
            {
                log.CurrentCell = displayed.Cells[4];
                log.Focus();
                return;
            }
        }
        // The related event may be older than this page or hidden by the current filter.
        var groupIndex = Enumerable.Range(0, scopes.Items.Count)
            .FirstOrDefault(i => scopes.Items[i] is Scope scope && scope.ChatId == row.ChatId);
        scopes.SelectedIndex = groupIndex;
        direction.SelectedIndex = 0;
        search.Clear();
        before = null;
        at = id;
        requestedSelection = id;
        ScheduleRefresh();
    }

    private void ResetPage()
    {
        before = null;
        at = null;
        requestedSelection = null;
        ScheduleRefresh();
    }

    private void ScheduleRefresh()
    {
        if (session is null || ending) return;
        generation++;
        filterDelay.Stop();
        filterDelay.Start();
    }

    private void OpenDataFile()
    {
        if (!CanChangeAdapterInput()) return;
        using var picker = new OpenFileDialog { Title = "选择本机连接器队列文件", Filter = "SQLite 数据 (*.sqlite3;*.db)|*.sqlite3;*.db",
            FileName = Path.GetFileName(dataFile), InitialDirectory = Path.GetDirectoryName(dataFile),
            CheckFileExists = false, AddExtension = true, DefaultExt = "sqlite3" };
        if (picker.ShowDialog(this) != DialogResult.OK) return;
        dataFile = picker.FileName;
        queueChecked = false;
        adapterButton.Enabled = false;
        wechatStatus.Text = "微信状态未验证";
        groups = [];
        bindings = [];
        bindingReview = [];
        ShowReplySyncStatus(null);
        queueAvailable = false;
        queueAccount = null;
        UpdateAccountStatus();
        UpdatePauseStatus();
        reviewCount = 0;
        RenderScopes();
        RenderRows([]);
        RenderManagement();
        RememberSelection($"队列 {Path.GetFileName(dataFile)}");
        ResetPage();
    }

    private bool CanChangeAdapterInput()
    {
        if (managedAdapter is null) return true;
        MessageBox.Show(this, "请先停止正在运行的适配器。", Program.ProductName);
        return false;
    }

    private bool QueueAccountMismatch => selectedProfile is not null && queueAccount is not null
        && !string.Equals(selectedProfile.Account, queueAccount, StringComparison.Ordinal);

    private void UpdateAccountStatus()
    {
        if (selectedProfile is null)
        {
            robotAccount.Text = "机器人未配置";
            robotAccount.ForeColor = Muted;
            robotAccount.AccessibleDescription = "通过「连接配置」选择机器人微信账号。";
        }
        else
        {
            string name = string.IsNullOrEmpty(selectedProfile.AccountName) ? selectedProfile.Account : selectedProfile.AccountName;
            var display = new StringInfo(name);
            string caption = display.LengthInTextElements > 18 ? display.SubstringByTextElements(0, 17) + "…" : name;
            robotAccount.Text = QueueAccountMismatch ? $"{caption}（队列账号不符）" : caption;
            robotAccount.ForeColor = QueueAccountMismatch ? Amber : Green;
            robotAccount.AccessibleDescription = $"配置微信账号 {selectedProfile.Account}\n本机队列账号 {queueAccount ?? "尚未绑定"}";
        }

    }

    private void SelectProfile(AdapterProfile profile)
    {
        selectedProfile = profile;
        adapterConfig = profile.FileName;
        UpdateAccountStatus();
    }

    private void RememberSelection(string message)
    {
        if (selectionPath is not null)
        {
            try { new DesktopSelection(dataFile, adapterConfig).Save(selectionPath); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException)
            {
                message = "本次选择已应用，无法保存到下次启动。";
            }
        }
        notice.Text = adapterNotice = message;
    }

    private bool OpenAdapterProfile()
    {
        if (!CanChangeAdapterInput()) return false;
        using var dialog = new OpenFileDialog
        {
            Title = "选择微信连接配置", Filter = "微信连接配置 (*.json)|*.json",
            InitialDirectory = Path.GetDirectoryName(adapterConfig), FileName = Path.GetFileName(adapterConfig),
        };
        if (dialog.ShowDialog(loginWindow ?? this) != DialogResult.OK) return false;
        try
        {
            SelectProfile(AdapterProfile.Read(dialog.FileName));
            serverStatus.Text = "服务器待测试";
            RememberSelection($"配置 {Path.GetFileName(adapterConfig)}");
            ScheduleRefresh();
            return true;
        }
        catch (Exception error) when (IsReadError(error) || error is ArgumentException or UnauthorizedAccessException)
        {
            MessageBox.Show(loginWindow ?? this, OneLine(error.Message), "无法读取微信连接配置", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return false;
        }
    }

    private async Task ToggleAdapterAsync()
    {
        if (managedAdapter is not null)
        {
            StopAdapter();
            return;
        }
        if (!queueChecked || session is null || ending) return;
        try
        {
            var profile = session.Profile;
            if (QueueAccountMismatch)
            {
                MessageBox.Show(this, "当前本机队列属于另一微信账号。请从「打开本机数据」选择该账号的队列，或输入新的队列文件名。",
                    "本机队列账号不符", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            using var child = AdapterProcess.Start(adapterExecutable, profile, dataFile, session.Grant.Token);
            managedAdapter = child;
            adapterNetwork = "checking";
            UpdateServerStatus();
            adapterButton.Text = "停止适配器";
            notice.Text = adapterNotice = profile.ListenOnly ? "适配器已启动，当前只监听" : "适配器已启动";
            ScheduleRefresh();
            var exit = await child.Completion;
            if (!IsDisposed)
                notice.Text = adapterNotice = exit.Code == 0 ? "适配器已停止"
                    : exit.LastError.Length == 0 ? $"适配器异常退出（{exit.Code}）" : exit.LastError;
        }
        catch (Exception error) when (IsReadError(error) || error is UnauthorizedAccessException or ArgumentException)
        {
            if (!IsDisposed) notice.Text = adapterNotice = OneLine(error.Message);
        }
        finally
        {
            managedAdapter = null;
            if (!IsDisposed)
            {
                adapterNetwork = null;
                UpdateServerStatus();
                adapterButton.Text = "启动适配器";
                adapterButton.Enabled = queueChecked;
                if (closeAfterStop) Close();
                else ScheduleRefresh();
            }
        }
    }

    private void StopAdapter()
    {
        if (managedAdapter is null) return;
        managedAdapter.Stop();
        adapterButton.Text = "正在停止…";
        adapterButton.Enabled = false;
        notice.Text = adapterNotice = "等待当前处理结束";
    }

    private void ShowGroupSettings()
    {
        if (session is null || ending || !queueChecked || !queueAvailable) return;
        string state = dataFile;
        using var dialog = new GroupSettings(bindings, groups, replyConflicts, bindingReview,
            changes => reader.SetGroupsAsync(state, changes), conflict => reader.ResolveReplyConflictAsync(state, conflict), Font);
        dialog.ShowDialog(this);
        ScheduleRefresh();
    }

    private void ShowReplySyncStatus(ReplyConflict[]? conflicts, DeliveryProgress? delivery = null)
    {
        replyConflicts = conflicts ?? [];
        replySync.IsLink = replyConflicts.Length != 0;
        replySync.Text = replySync.IsLink ? $"回执同步待核对 {replyConflicts.Length}"
            : delivery?.State == "reporting" ? "回执结果待同步" : "";
        replySync.Visible = replySync.Text.Length != 0;
    }

    private void UpdatePauseStatus()
    {
        pauseButton.Enabled = queueAvailable && !changingPause;
        pauseButton.Text = paused && queueAvailable ? "恢复监听" : "暂停监听";
        listenStatus.Text = !queueAvailable ? "本机监听未配置" : paused ? "本机监听已暂停"
            : bindings.Length == 0 ? "等待登记群聊"
            : bindings.Any(group => group.Listening) ? "本机允许监听" : "群监听全部关闭";
    }

    private async Task TogglePauseAsync()
    {
        if (!queueAvailable || changingPause || ending || !queueChecked) return;
        string target = dataFile;
        bool next = !paused;
        changingPause = true;
        UpdatePauseStatus();
        try
        {
            await reader.SetPauseAsync(target, next);
            if (IsDisposed || target != dataFile) return;
            paused = next;
            ScheduleRefresh();
        }
        catch (Exception error) when (IsReadError(error))
        {
            if (!IsDisposed) MessageBox.Show(this, OneLine(error.Message), "无法修改监听设置", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        finally
        {
            if (!IsDisposed)
            {
                changingPause = false;
                UpdatePauseStatus();
            }
        }
    }

    private async Task CheckServerAsync(bool manual = false)
    {
        if (checkingAuth || session is null || ending || IsDisposed) return;
        checkingAuth = true;
        testServer.Enabled = false;
        if (manual) serverStatus.Text = "正在核对服务器授权…";
        try
        {
            bool authorized = await session.StillAuthorizedAsync();
            if (IsDisposed || ending) return;
            if (!authorized)
            {
                await EndSessionAsync(reason: "会话已失效或群授权已变更，请重新登录。待传消息已保存在本机。");
                return;
            }
            serverReachable = true;
            authorization.Interval = 30000;
        }
        catch (Exception error) when (error is HttpRequestException or TaskCanceledException or JsonException)
        {
            if (IsDisposed || ending) return;
            serverReachable = false;
            authorization.Interval = 5000;
        }
        finally
        {
            checkingAuth = false;
            if (!IsDisposed && !ending)
            {
                testServer.Enabled = true;
                UpdateServerStatus();
            }
        }
    }

    private void UpdateServerStatus()
    {
        (serverStatus.Text, serverStatus.ForeColor) = adapterNetwork switch
        {
            "authorization_denied" => ("服务器授权待核对", Amber),
            "offline" => ("服务器暂不可用 · 正在重连", Amber),
            "checking" => ("正在核对服务器授权…", Ink),
            _ => serverReachable ? ("服务器已连接", Green) : ("服务器暂不可用 · 正在重连", Amber),
        };
    }

    internal static bool IsReadError(Exception error) =>
        error is IOException or InvalidOperationException or TimeoutException or JsonException or Win32Exception;

    internal static string OneLine(string message) => message.Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault()?.Trim() ?? "操作失败";

    private sealed record Scope(long? ChatId, bool Review, string Label)
    {
        public override string ToString() => Label;
    }
}
