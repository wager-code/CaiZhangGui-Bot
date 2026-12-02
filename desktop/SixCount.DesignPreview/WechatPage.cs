namespace SixCount.DesignPreview;

internal sealed partial class DeskWindow
{
    private Control WechatPage()
    {
        var view = Grid([100], [48, 8, -1]);
        var top = Grid([100, -138], [-1]);
        var add = ActionButton("＋  添加微信", AddAccount, primary: true);
        top.Controls.Add(add, 1, 0);
        view.Controls.Add(top, 0, 0);
        var list = Grid([100], [40, .. data.Accounts.SelectMany(_ => new[] { 56, 1 }), -1]);
        int[] columns = [20, 21, 18, 15, 16, 10];
        var headerRow = Grid(columns, [-1]);
        string[] labels = ["名称", "微信号", "微信 ID", "状态", "最后活跃", "操作"];
        headerRow.BackColor = Surface;
        for (int i = 0; i < labels.Length; i++)
            headerRow.Controls.Add(Inset(labels[i], strong), i, 0);
        list.Controls.Add(headerRow, 0, 0);
        int index = 1;
        foreach (var account in data.Accounts) {
            var row = Grid(columns, [-1]);
            row.Controls.Add(Inset(account.Name, strong), 0, 0);
            row.Controls.Add(Inset(account.Handle), 1, 0);
            row.Controls.Add(Inset(account.Id, small, Quiet), 2, 0);
            bool bound = account.Id == data.Active.Id;
            row.Controls.Add(StateTag(bound ? "已绑定" : "可绑定", bound), 3, 0);
            row.Controls.Add(Inset(account.LastActive, small, Quiet), 4, 0);
            var inspect = ActionButton("查看", () => ShowAccount(account), plain: true);
            inspect.AccessibleName = "查看 " + account.Name;
            row.Controls.Add(inspect, 5, 0);
            list.Controls.Add(row, 0, index++);
            list.Controls.Add(Line(), 0, index++);
        }
        view.Controls.Add(Card(list, Color.White, 8), 0, 2);
        return view;
    }

    private Label StateTag(string text, bool good)
    {
        var tag = Caption(text, small, good ? Good : Blue);
        tag.AutoSize = true;
        tag.Dock = DockStyle.None;
        tag.Anchor = AnchorStyles.Left;
        tag.Padding = new Padding(D(8), D(2), D(8), D(2));
        tag.Margin = new Padding(D(8),0,0,0);
        tag.BackColor = good ? Color.FromArgb(225, 245, 233) : Picked;
        return tag;
    }

    private Form AccountDialog(string caption, Size size) => new() { Text = caption, Font = body,
        AutoScaleMode = AutoScaleMode.Dpi, BackColor = Color.White, ForeColor = Ink, ClientSize = size,
        Padding = new Padding(D(22)), StartPosition = FormStartPosition.CenterParent,
        FormBorderStyle = FormBorderStyle.FixedDialog, MinimizeBox = false, MaximizeBox = false,
        ShowInTaskbar = false };

    private void ShowAccount(DemoAccount account)
    {
        using var dialog = AccountDialog("微信详情", new Size(476, 288));
        var grid = Grid([100], [54, 40, 40, 40, -1, 49]);
        grid.Controls.Add(Caption(account.Name, title), 0, 0);
        grid.Controls.Add(Caption("微信号　　" + account.Handle), 0, 1);
        grid.Controls.Add(Caption("微信 ID　　" + account.Id), 0, 2);
        grid.Controls.Add(Caption($"绑定群聊　{account.Chats.Count} 个"), 0, 3);
        bool current = account.Id == data.Active.Id;
        grid.Controls.Add(ActionButton(current ? "返回微信列表" : "绑定为机器人", () => {
            SelectAccount(account);
            dialog.DialogResult = DialogResult.OK;
        }, primary: true), 0, 5);
        dialog.Controls.Add(grid);
        if (dialog.ShowDialog(this) == DialogResult.OK) Navigate("微信列表");
    }

    private void AddAccount()
    {
        using var dialog = AccountDialog("添加演示微信", new Size(468, 278));
        var fields = Grid([100], [39, 38, 34, 38, -1, 48]);
        var name = Input("显示名称", "");
        var handle = Input("演示微信号", "");
        name.MaxLength = 32; handle.MaxLength = 48;
        var hint = Caption("账号仅加入本次预览。", small, Quiet);
        fields.Controls.Add(Caption("显示名称", strong), 0, 0);
        fields.Controls.Add(name, 0, 1);
        fields.Controls.Add(Caption("演示微信号", strong), 0, 2);
        fields.Controls.Add(handle, 0, 3);
        fields.Controls.Add(hint, 0, 4);
        var add = ActionButton("添加到微信列表", () => {
            string display = name.Text.Trim(), value = handle.Text.Trim();
            if (display.Length == 0 || value.Length == 0) {
                hint.ForeColor = Amber; hint.Text = "请填写名称和演示微信号。"; return;
            }
            if (data.Accounts.Any(a => string.Equals(a.Handle, value, StringComparison.OrdinalIgnoreCase))) {
                hint.ForeColor = Amber; hint.Text = "这个微信号已经在列表中。"; return;
            }
            data.Accounts.Add(new DemoAccount($"demo_wx_{data.Accounts.Count + 1:00}", display, value, "暂无记录", [], []));
            dialog.DialogResult = DialogResult.OK;
        }, primary: true);
        fields.Controls.Add(add, 0, 5);
        dialog.AcceptButton = add;
        dialog.Controls.Add(fields);
        if (dialog.ShowDialog(this) == DialogResult.OK) Navigate("微信列表");
    }
}
