namespace SixCount.DesignPreview;

internal sealed partial class DeskWindow
{
    private string serverUrl = "https://demo.example.invalid";

    private Control GroupPage()
    {
        var view = Grid([100], [0, 42, -1, 48]);
        view.BackColor = Color.White;
        int[] columns = [23, 34, 14, 16, 13];
        var headers = Grid(columns, [-1]);
        headers.BackColor = Surface;
        string[] headings = ["群名称", "绑定群 ID", "客户账号", "监听", "自动回执"];
        for (int i = 0; i < headings.Length; i++) headers.Controls.Add(Inset(headings[i], strong, Quiet), i, 0);
        view.Controls.Add(headers, 0, 1);
        var stack = Grid([100], [.. data.Chats.SelectMany(_ => new[] { 60, 1 }), -1]);
        view.Controls.Add(stack, 0, 2);
        var edits = new List<(Chat Chat, TextBox Name, CheckBox Listen, CheckBox Replies)>();
        foreach (var chat in data.Chats)
        {
            var line = Grid(columns, [-1]);
            int index = edits.Count;
            var name = Input("群显示名称 " + chat.Name, chat.Name);
            name.MaxLength = 48;
            line.Controls.Add(name, 0, 0);
            line.Controls.Add(Inset(chat.Id, body, Quiet), 1, 0);
            line.Controls.Add(Inset("demo"), 2, 0);
            var listen = Flag(chat.Name + "监听", chat.Listening);
            var replies = Flag(chat.Name + "自动回执", chat.Replies);
            replies.Enabled = chat.Listening;
            listen.CheckedChanged += (_, _) => {
                replies.Enabled = listen.Checked;
                if (!listen.Checked) replies.Checked = false;
            };
            line.Controls.Add(listen, 3, 0);
            line.Controls.Add(replies, 4, 0);
            stack.Controls.Add(line, 0, index * 2);
            stack.Controls.Add(Line(), 0, index * 2 + 1);
            edits.Add((chat, name, listen, replies));
        }
        var actions = Grid([100, -124], [-1]);
        var feedback = Caption("群名称仅用于显示，绑定关系按群 ID 识别。", small, Quiet);
        actions.Controls.Add(feedback, 0, 0);
        actions.Controls.Add(ActionButton("保存更改", () => {
            foreach (var e in edits)
                if (string.IsNullOrWhiteSpace(e.Name.Text)) {
                    feedback.ForeColor = Amber; feedback.Text = "请填写群显示名称。"; e.Name.Focus(); return;
                }
            foreach (var e in edits) {
                int i = data.Chats.FindIndex(c => c.Id == e.Chat.Id);
                data.Chats[i] = e.Chat with { Name = e.Name.Text.Trim(), Listening = e.Listen.Checked, Replies = e.Replies.Checked };
            }
            feedback.Text = "已保存本次预览的群设置。"; feedback.ForeColor = Good;
        }, primary: true), 1, 0);
        view.Controls.Add(actions, 0, 3);
        if (data.Chats.Count == 0) stack.Controls.Add(Inset("当前微信还没有绑定群聊。", body, Quiet), 0, 0);
        return Card(view, Color.White, 8);
    }

    private CheckBox Flag(string label, bool value)
    {
        var box = new ToggleBox { AccessibleName = label, Checked = value, Text = value ? "开启" : "关闭",
            BackColor = Color.White, Cursor = Cursors.Hand,
            Dock = DockStyle.Fill, Margin = new Padding(D(9), 0, 0, 0) };
        box.CheckedChanged += (_, _) => box.Text = box.Checked ? "开启" : "关闭";
        return box;
    }
    private Label Inset(string text, Font? font = null, Color? color = null)
    {
        var label = Caption(text, font, color);
        label.Padding = new Padding(D(10), 0, D(5), 0);
        return label;
    }
    private TextBox Input(string name, string value) => new() {
        AccessibleName = name, Text = value, Anchor = AnchorStyles.Left | AnchorStyles.Right,
        Margin = new Padding(D(9), 0, D(14), 0), MaxLength = 256
    };

    private Control SettingsPage()
    {
        var view = Grid([100], [225, 18, 104, -1]);
        var connection = Grid([100], [38, 53, 53, -1]);
        view.Controls.Add(Card(connection, Color.White, 8), 0, 0);
        var section = Inset("连接设置", strong);
        section.BackColor = Surface;
        connection.Controls.Add(section, 0, 0);
        var robot = new ComboBox { AccessibleName = "机器人微信", DropDownStyle = ComboBoxStyle.DropDownList,
            Anchor = AnchorStyles.Left | AnchorStyles.Right, Margin = new Padding(D(9), 0, D(14), 0) };
        robot.Items.AddRange(data.Accounts.ToArray());
        robot.SelectedItem = data.Active;
        connection.Controls.Add(FieldRow("机器人微信", robot), 0, 1);
        var address = Input("服务器地址", serverUrl);
        connection.Controls.Add(FieldRow("服务器地址", address), 0, 2);
        var feedback = Caption("连接配置仅在本次演示中生效。", small, Quiet);
        var save = Grid([-140, -132, 100], [-1]);
        save.Padding = new Padding(0, D(4), 0, D(5));
        save.Controls.Add(ActionButton("保存设置", () => {
            if (!Uri.TryCreate(address.Text.Trim(), UriKind.Absolute, out var endpoint) ||
                endpoint.Scheme != Uri.UriSchemeHttps || endpoint.Host.Length == 0 || endpoint.UserInfo.Length > 0) {
                feedback.Text = "请输入有效的 HTTPS 服务器地址。"; feedback.ForeColor = Amber; address.Focus(); return;
            }
            serverUrl = address.Text.Trim(); SelectAccount((DemoAccount)robot.SelectedItem!);
            feedback.Text = "已保存本次预览的连接设置。"; feedback.ForeColor = Good;
        }, primary: true), 1, 0);
        feedback.Padding = new Padding(D(14), 0, 0, 0);
        save.Controls.Add(feedback, 2, 0);
        connection.Controls.Add(save, 0, 3);
        var customer = Grid([100], [38, -1]);
        view.Controls.Add(Card(customer, Color.White, 8), 0, 2);
        var user = Inset("客户账号", strong);
        user.BackColor = Surface;
        customer.Controls.Add(user, 0, 0);
        var account = Grid([-140, 100, -136], [-1]);
        account.Controls.Add(Inset("当前账号"), 0, 0);
        account.Controls.Add(Inset("demo   ·   演示客户"), 1, 0);
        account.Controls.Add(ActionButton("退出演示账号", SignOut, plain: true), 2, 0);
        customer.Controls.Add(account, 0, 1);
        return view;
    }

    private Control FieldRow(string name, Control field)
    {
        var row = Grid([-140, 58, 42], [-1]);
        row.Controls.Add(Inset(name), 0, 0);
        row.Controls.Add(field, 1, 0);
        return row;
    }

    private Control LoginPage(Form loginWindow)
    {
        var backdrop = new LoginBackdrop { Dock = DockStyle.Fill };
        var frame = Grid([50, -438, 50], [-1, 88, 360, -1]);
        frame.BackColor = Color.Transparent;
        backdrop.Controls.Add(frame);
        var brand = Grid([50,-62,-250,50], [-1]);
        brand.BackColor = Color.Transparent;
        brand.Controls.Add(new RobotMark { Dock = DockStyle.Fill, ForeColor = Blue }, 1, 0);
        brand.Controls.Add(Caption("六叔统计机器人", title), 2, 0);
        frame.Controls.Add(brand, 1, 1);
        var form = Grid([100], [56, 34, 38, 34, 38, 13, 50, -1]);
        var card = Card(form, Color.White, 22);
        frame.Controls.Add(card, 1, 2);
        var loginHeading = Caption("客户端登录", title);
        loginHeading.TextAlign = ContentAlignment.MiddleCenter;
        form.Controls.Add(loginHeading, 0, 0);
        form.Controls.Add(Caption("客户账号", strong), 0, 1);
        var username = Input("客户账号", "demo");
        var password = Input("密码", "");
        username.Margin = password.Margin = Padding.Empty;
        password.UseSystemPasswordChar = true;
        form.Controls.Add(username, 0, 2);
        form.Controls.Add(Caption("密码", strong), 0, 3);
        form.Controls.Add(password, 0, 4);
        var info = Caption("试用账号 demo，演示密码 demo。", small, Quiet);
        info.TextAlign = ContentAlignment.MiddleCenter;
        form.Controls.Add(info, 0, 7);
        var login = ActionButton("登录演示账号", () => {
            if (username.Text.Trim() != "demo" || password.Text != "demo") {
                password.Clear(); password.Focus();
                info.Text = "演示账号和密码均为 demo，请重新输入。"; info.ForeColor = Amber;
                return;
            }
            EnterDashboard();
        }, primary: true);
        login.Margin = new Padding(0, D(6), 0, D(5));
        form.Controls.Add(login, 0, 6);
        loginWindow.AcceptButton = login;
        return backdrop;
    }
}
