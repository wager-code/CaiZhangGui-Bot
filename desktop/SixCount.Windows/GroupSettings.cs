namespace SixCount.Windows;

internal sealed class GroupSettings : Form
{
    private readonly DataGridView grid = new()
    {
        Dock = DockStyle.Fill, AutoSizeColumnsMode = DataGridViewAutoSizeColumnsMode.Fill,
        RowHeadersVisible = false, AllowUserToAddRows = false, AllowUserToDeleteRows = false,
        BackgroundColor = Color.White, EditMode = DataGridViewEditMode.EditOnEnter,
    };
    private readonly Button save = new() { Text = "保存", AutoSize = true };
    private readonly Button cancel = new() { Text = "关闭", AutoSize = true, DialogResult = DialogResult.Cancel };
    private readonly Button resolve = new() { Text = "已核对，恢复回执", AutoSize = true, Visible = false };
    private readonly Label note = new() { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };

    public GroupSettings(GroupBinding[] bindings, Group[] groups, ReplyConflict[] conflicts, long[] bindingReview,
        Func<GroupBinding[], Task> persist, Func<ReplyConflict, Task> resolveConflict, Font font)
    {
        Text = "群设置";
        StartPosition = FormStartPosition.CenterParent;
        ClientSize = new Size(566, 323);
        MinimumSize = new Size(475, 240);
        Font = font;
        MinimizeBox = false;
        MaximizeBox = false;
        ShowInTaskbar = false;
        BackColor = Color.White;

        grid.AccessibleName = "微信群监听和自动回执";
        grid.Columns.Add(new DataGridViewTextBoxColumn { HeaderText = "群聊", ReadOnly = true, FillWeight = 58,
            SortMode = DataGridViewColumnSortMode.NotSortable });
        grid.Columns.Add(new DataGridViewCheckBoxColumn { HeaderText = "监听", FillWeight = 19,
            SortMode = DataGridViewColumnSortMode.NotSortable });
        grid.Columns.Add(new DataGridViewCheckBoxColumn { HeaderText = "自动回执", FillWeight = 23,
            SortMode = DataGridViewColumnSortMode.NotSortable });
        var names = groups.ToDictionary(group => group.ChatId, group => group.ChatName);
        var conflictsByGroup = conflicts.ToDictionary(conflict => (conflict.ChatId, conflict.WechatId));
        var missingIds = bindingReview.ToHashSet();
        string GroupLabel(long chatId, string wechatId)
        {
            string name = names.GetValueOrDefault(chatId, $"群聊 #{chatId}");
            if (missingIds.Contains(chatId)) name += " · 群 ID 待核对";
            if (conflictsByGroup.ContainsKey((chatId, wechatId))) name += " · 回执待核对";
            return name;
        }
        foreach (var group in bindings)
        {
            int index = grid.Rows.Add(GroupLabel(group.ChatId, group.WechatId), group.Listening, group.Replies);
            grid.Rows[index].Tag = group;
            grid.Rows[index].Cells[2].ReadOnly = !group.Listening;
        }
        grid.CurrentCellDirtyStateChanged += (_, _) =>
        {
            if (grid.IsCurrentCellDirty) grid.CommitEdit(DataGridViewDataErrorContexts.Commit);
        };
        grid.CellValueChanged += (_, eventArgs) =>
        {
            if (eventArgs.RowIndex < 0 || eventArgs.ColumnIndex != 1) return;
            var row = grid.Rows[eventArgs.RowIndex];
            if (row.Cells[1].Value is not bool listening) return;
            if (!listening) row.Cells[2].Value = false;
            row.Cells[2].ReadOnly = !listening;
        };

        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, RowCount = 3, ColumnCount = 1, Padding = new Padding(12) };
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, missingIds.Count > 0 ? 53 : 38));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 37));
        var buttons = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.RightToLeft };
        buttons.Controls.AddRange([cancel, save, resolve]);
        layout.Controls.Add(grid, 0, 0);
        layout.Controls.Add(note, 0, 1);
        layout.Controls.Add(buttons, 0, 2);
        Controls.Add(layout);
        CancelButton = cancel;

        save.Enabled = bindings.Length != 0;
        ReplyConflict? SelectedConflict() => grid.CurrentRow?.Tag is GroupBinding group
            ? conflictsByGroup.GetValueOrDefault((group.ChatId, group.WechatId)) : null;
        void ShowConflict()
        {
            var conflict = SelectedConflict();
            resolve.Visible = conflict is not null;
            var lines = new List<string>();
            if (grid.CurrentRow?.Tag is GroupBinding group && missingIds.Contains(group.ChatId))
                lines.Add("当前微信账号找不到配置中的群 ID，该群暂未监听。请检查连接配置。");
            if (conflict is not null)
                lines.Add((conflict.Result == "sent" ? "本机已确认发送。" : "本机发送结果不明。")
                    + "该群回执已暂停，请在原群及工作台核对后恢复。");
            if (lines.Count == 0)
                lines.Add(bindings.Length == 0 ? "等待连接器登记群聊。" : "开关保存到当前电脑。服务器仍需授权这些群聊。");
            note.Text = string.Join(Environment.NewLine, lines);
        }
        grid.CurrentCellChanged += (_, _) => ShowConflict();
        resolve.Click += async (_, _) =>
        {
            if (SelectedConflict() is not { } conflict || grid.CurrentRow is not { } row) return;
            grid.Enabled = save.Enabled = cancel.Enabled = resolve.Enabled = false;
            try
            {
                await resolveConflict(conflict);
                if (IsDisposed) return;
                conflictsByGroup.Remove((conflict.ChatId, conflict.WechatId));
                row.Cells[0].Value = GroupLabel(conflict.ChatId, conflict.WechatId);
                ShowConflict();
            }
            catch (Exception error) when (MainWindow.IsReadError(error))
            {
                if (!IsDisposed) note.Text = MainWindow.OneLine(error.Message);
            }
            finally
            {
                if (!IsDisposed) grid.Enabled = save.Enabled = cancel.Enabled = resolve.Enabled = true;
            }
        };
        ShowConflict();
        save.Click += async (_, _) => await SaveAsync(persist);
    }

    private async Task SaveAsync(Func<GroupBinding[], Task> persist)
    {
        grid.EndEdit();
        var changes = grid.Rows.Cast<DataGridViewRow>().Select(row =>
        {
            var original = (GroupBinding)row.Tag!;
            return (Original: original, Updated: original with { Listening = row.Cells[1].Value is true,
                Replies = row.Cells[1].Value is true && row.Cells[2].Value is true });
        }).Where(pair => pair.Original != pair.Updated).Select(pair => pair.Updated).ToArray();
        if (changes.Length == 0)
        {
            DialogResult = DialogResult.OK;
            return;
        }
        grid.Enabled = save.Enabled = cancel.Enabled = false;
        try
        {
            await persist(changes);
            if (!IsDisposed) DialogResult = DialogResult.OK;
        }
        catch (Exception error) when (MainWindow.IsReadError(error))
        {
            if (!IsDisposed) note.Text = MainWindow.OneLine(error.Message);
        }
        finally
        {
            if (!IsDisposed) grid.Enabled = save.Enabled = cancel.Enabled = true;
        }
    }
}
