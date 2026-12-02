namespace SixCount.DesignPreview;

internal sealed partial class DeskWindow
{
    private Control LogPage(bool review)
    {
        var pageGrid = Grid([100], [78, 64, -1, 28]);
        var strip = Grid([-50, -153, 100, -130], [-1]);
        strip.Padding = new Padding(D(12), D(7), D(10), D(7));
        strip.Controls.Add(Caption(Glyph("微信列表"), symbols, Good), 0, 0);
        var account = Grid([100], [-1, -1]);
        account.BackColor = Surface;
        var subtitle = Caption("绑定机器人微信", small, Quiet);
        subtitle.TextAlign = ContentAlignment.BottomLeft;
        account.Controls.Add(subtitle, 0, 0);
        account.Controls.Add(Caption(data.Robot, strong), 0, 1);
        strip.Controls.Add(account, 1, 0);
        var state = Caption(data.Paused ? "●  监听已暂停" : "●  监听中", body, data.Paused ? Amber : Good);
        strip.Controls.Add(state, 2, 0);
        DeskButton? listen = null;
        listen = ActionButton(data.Paused ? "恢复监听" : "暂停监听", () =>
        {
            data.Paused = !data.Paused;
            state.Text = data.Paused ? "●  监听已暂停" : "●  监听中";
            state.ForeColor = data.Paused ? Amber : Good;
            listen!.Text = listen.AccessibleName = data.Paused ? "恢复监听" : "暂停监听";
        }, primary: true);
        listen.Canvas = Surface;
        strip.Controls.Add(listen, 3, 0);
        pageGrid.Controls.Add(Card(strip, Surface, 6), 0, 0);
        var filters = Grid(review ? [100, -140] : [100, -118, -182, -137], [-1]);
        filters.Controls.Add(Caption(review ? "待核对回执" : "消息记录", tabFont), 0, 0);
        if (review)
            filters.Controls.Add(ActionButton("返回消息记录", () => Navigate("运行台"), plain: true), 1, 0);
        else
        {
            var groups = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList,
                AccessibleName = "筛选群聊", Anchor = AnchorStyles.Left | AnchorStyles.Right,
                Margin = new Padding(D(5), 0, D(9), 0), Font = body };
            groups.Items.Add(new GroupChoice(null, "全部群聊"));
            foreach (var chat in data.Chats) groups.Items.Add(new GroupChoice(chat.Id, chat.Name));
            groups.SelectedIndex = Enumerable.Range(0, groups.Items.Count)
                .FirstOrDefault(i => ((GroupChoice)groups.Items[i]!).Id == groupFilter);
            groups.SelectedIndexChanged += (_, _) =>
            {
                groupFilter = ((GroupChoice)groups.SelectedItem!).Id;
                RenderLog(false);
            };
            var search = new TextBox { Text = query, PlaceholderText = "搜索消息或发件人",
                AccessibleName = "搜索消息或发件人", Anchor = AnchorStyles.Left | AnchorStyles.Right,
                Margin = new Padding(D(4), 0, D(6), 0) };
            search.TextChanged += (_, _) => { query = search.Text; RenderLog(false); };
            filters.Controls.Add(groups, 1, 0);
            filters.Controls.Add(search, 2, 0);
            var pending = ActionButton($"{data.Messages.Count(m => m.NeedsReview)} 条回执待核对  ›",
                () => Navigate("待核对"), plain: true);
            pending.ForeColor = Amber;
            pending.Anchor = AnchorStyles.Left | AnchorStyles.Right;
            pending.Height = D(34);
            filters.Controls.Add(pending, 3, 0);
        }
        pageGrid.Controls.Add(filters, 0, 1);
        var head = MessageLine();
        head.BackColor = Surface;
        string[] captions = ["", "时间", "群聊", "方向", "消息内容", "状态"];
        for (int i = 1; i < captions.Length; i++)
            head.Controls.Add(Caption(captions[i], strong, Quiet), i, 0);
        var records = Grid([100], [38, -1]);
        records.Controls.Add(head, 0, 0);
        var scroll = new Panel { Dock = DockStyle.Fill, AutoScroll = true, Margin = Padding.Empty };
        logBody = new TableLayoutPanel { Dock = DockStyle.Top, AutoSize = true, ColumnCount = 1,
            AutoSizeMode = AutoSizeMode.GrowAndShrink, Margin = Padding.Empty };
        logBody.ColumnStyles.Add(new(SizeType.Percent, 100));
        scroll.Controls.Add(logBody);
        void AlignHeader() => head.Padding = new Padding(0, 0,
            Math.Max(0, scroll.Width - scroll.ClientSize.Width), 0);
        scroll.ClientSizeChanged += (_, _) => AlignHeader();
        logBody.SizeChanged += (_, _) => AlignHeader();
        records.Controls.Add(scroll, 0, 1);
        pageGrid.Controls.Add(Card(records, Color.White, 5), 0, 2);
        matchCount = Caption("", small, Quiet);
        matchCount.TextAlign = ContentAlignment.MiddleRight;
        pageGrid.Controls.Add(matchCount, 0, 3);
        RenderLog(review);
        return pageGrid;
    }

    private TableLayoutPanel MessageLine() => Grid([-37, 14, 16, 10, 41, 19], [-1]);

    private void RenderLog(bool review)
    {
        if (logBody == null || matchCount == null) return;
        var records = data.Messages.Where(m => review ? m.NeedsReview :
            (groupFilter == null || groupFilter == m.GroupId) &&
            (m.Content.Contains(query, StringComparison.CurrentCultureIgnoreCase)
            || m.Sender.Contains(query, StringComparison.CurrentCultureIgnoreCase))).ToList();
        logBody.SuspendLayout();
        Clear(logBody);
        logBody.RowStyles.Clear();
        logBody.RowCount = 0;
        void Add(Control child, int height)
        {
            int index = logBody.RowCount++;
            logBody.RowStyles.Add(new(SizeType.Absolute, D(height)));
            logBody.Controls.Add(child, 0, index);
        }
        foreach (var m in records)
        {
            bool open = review || expanded == m.Id;
            var row = MessageLine();
            row.BackColor = open ? Picked : Color.White;
            Add(row, 36);
            var toggle = ActionButton(open ? "⌄" : "›", () => Toggle(m.Id), plain: true);
            toggle.AccessibleName = $"{(open ? "收起" : "展开")} {m.Time} {m.Content}";
            toggle.Tag = m.Id;
            toggle.Margin = Padding.Empty;
            toggle.BackColor = row.BackColor;
            if (!review) row.Controls.Add(toggle, 0, 0);
            else toggle.Dispose();
            string[] values = [m.Time, data.GroupName(m), m.Outgoing ? "发出" : "收到", m.Content, m.Status];
            for (int i = 0; i < values.Length; i++)
            {
                var color = i switch { 2 => m.Outgoing ? Blue : Good,
                    4 => m.NeedsReview || m.Status == "待上传" ? Amber : Good, _ => Ink };
                var cell = Caption(values[i], body, color);
                if (i == 4) {
                    cell.Dock = DockStyle.None; cell.Anchor = AnchorStyles.Left; cell.AutoSize = true;
                    cell.Font = small;
                    cell.Padding = new Padding(D(8),D(2),D(8),D(2));
                    cell.BackColor = color == Amber ? Color.FromArgb(255,241,221) : Color.FromArgb(225,245,233);
                }
                if (!review) { cell.Click += (_, _) => Toggle(m.Id); cell.Cursor = Cursors.Hand; }
                row.Controls.Add(cell, i + 1, 0);
            }
            if (open) Add(Detail(m, review), 65);
            Add(Line(), 1);
        }
        if (records.Count == 0) Add(Caption("没有符合条件的消息", body, Quiet), 64);
        matchCount.Text = $"共 {records.Count} 条记录";
        logBody.ResumeLayout(true);
    }

    private void Toggle(int id)
    {
        expanded = expanded == id ? null : id;
        RenderLog(false);
        if (logBody != null)
        {
            var button = logBody.Controls.OfType<TableLayoutPanel>().SelectMany(p => p.Controls.OfType<Button>())
                .FirstOrDefault(b => Equals(b.Tag, id));
            button?.Focus();
        }
    }

    private Control Detail(Entry m, bool review)
    {
        var pair = data.Messages.FirstOrDefault(x => x.Id == m.Related);
        var incoming = m.Outgoing ? pair : m;
        var outgoing = m.Outgoing ? m : pair;
        var panel = Grid([-64, 100, -128], [-1, -1]);
        panel.Padding = new Padding(D(38), D(3), D(8), D(3));
        panel.BackColor = Surface;
        panel.Controls.Add(Caption("来信", small, Quiet), 0, 0);
        panel.Controls.Add(Caption(incoming == null ? "暂无关联来信" : $"{incoming.Sender}　 {incoming.Content}"), 1, 0);
        panel.Controls.Add(Caption("回执", small, Quiet), 0, 1);
        panel.Controls.Add(Caption(outgoing?.Content ?? "暂无关联回执"), 1, 1);
        if (review && incoming != null)
        {
            var jump = ActionButton("查看关联来信", () => {
                expanded = incoming.Id;
                groupFilter = incoming.GroupId;
                query = "";
                Navigate("运行台");
            }, plain: true);
            panel.Controls.Add(jump, 2, 0);
            panel.SetRowSpan(jump, 2);
        }
        return panel;
    }
}
