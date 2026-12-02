using System.Runtime.InteropServices;
using System.Security.Cryptography;
using SixCount.DesignPreview;

namespace SixCount.Windows;

internal sealed partial class MainWindow
{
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

    private void ShowLogin()
    {
        if (loginWindow != null || IsDisposed) return;
        using var login = new Form {
            Text = Text, Font = body, AutoScaleMode = AutoScaleMode.Dpi, AutoScaleDimensions = new SizeF(96, 96),
            StartPosition = FormStartPosition.Manual, MinimumSize = MinimumSize,
            Bounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds,
            WindowState = WindowState, ShowInTaskbar = false, BackColor = Panel
        };
        loginWindow = login;
        try {
            login.Controls.Add(LoginPage(login));
            DisableTransitionAnimation(this);
            DisableTransitionAnimation(login);
            if (login.ShowDialog(this) == DialogResult.OK) { Activate(); polling.Start(); authorization.Start(); _ = RefreshData(); }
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


    private Control LoginPage(Form dialog)
    {
        var backdrop = new LoginBackdrop { Dock = DockStyle.Fill };
        var frame = Grid([50, -438, 50], [-1, 88, 377, -1]);
        frame.BackColor = Color.Transparent;
        backdrop.Controls.Add(frame);
        var brand = Grid([50,-60,-244,50], [-1]);
        brand.BackColor = Color.Transparent;
        brand.Controls.Add(new RobotMark { Dock = DockStyle.Fill, ForeColor = Blue }, 1, 0);
        brand.Controls.Add(Caption("六叔统计机器人", title), 2, 0);
        frame.Controls.Add(brand, 1, 1);
        var fields = Grid([100], [48, 29, 35, 29, 35, 52, 46, -1]);
        frame.Controls.Add(Card(fields, Paper, 20), 1, 2);
        var heading = Caption("客户端登录", title);
        heading.TextAlign = ContentAlignment.MiddleCenter;
        fields.Controls.Add(heading, 0, 0);
        var username = new TextBox { AccessibleName = "客户账号", MaxLength = 64, Dock = DockStyle.Fill };
        var password = new TextBox { AccessibleName = "密码", MaxLength = 128, Dock = DockStyle.Fill, UseSystemPasswordChar = true };
        fields.Controls.Add(Caption("客户账号", strong), 0, 1);
        fields.Controls.Add(username, 0, 2);
        fields.Controls.Add(Caption("密码", strong), 0, 3);
        fields.Controls.Add(password, 0, 4);
        var info = Caption("", small, Quiet);
        info.TextAlign = ContentAlignment.MiddleCenter;
        info.AutoEllipsis = false;
        var choose = new LinkLabel { Text = "选择连接配置…", Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter };
        void ConnectionHint() => info.Text = selectedProfile is null ? "首次使用，请选择管理员提供的连接配置。" : selectedProfile.Server;
        ConnectionHint();
        if (adapterNotice.Length != 0) info.Text = adapterNotice;
        choose.LinkClicked += (_, _) => { if (OpenAdapterProfile()) ConnectionHint(); };
        var signIn = ActionButton("登录", () => { }, primary: true);
        signIn.Click += async (_, _) => {
            if (selectedProfile is null) { if (!OpenAdapterProfile()) return; ConnectionHint(); }
            if (username.Text.Trim().Length == 0 || password.Text.Length == 0) { info.Text = "请输入客户账号和密码。"; return; }
            choose.Enabled = signIn.Enabled = username.Enabled = password.Enabled = false;
            signIn.Text = "正在登录…";
            DesktopSession? authenticated = null;
            try {
                authenticated = await DesktopSession.LoginAsync(selectedProfile!, username.Text.Trim(), password.Text);
                if (dialog.IsDisposed || IsDisposed) { await authenticated.LogoutAsync(); authenticated.Dispose(); return; }
                session = authenticated;
                password.Clear();
                serverReachable = true;
                UpdateServerStatus();
                RenderManagement();
                EnterDashboard();
            } catch (Exception e) when (IsReadError(e) || e is HttpRequestException or TaskCanceledException or CryptographicException or UnauthorizedAccessException) {
                if (dialog.IsDisposed || IsDisposed) return;
                info.Text = e is HttpRequestException or TaskCanceledException ? "连接失败，请核对服务器地址、证书和网络。" : OneLine(e.Message);
                info.ForeColor = Amber;
                password.SelectAll();
            } finally {
                if (!dialog.IsDisposed) {
                    choose.Enabled = signIn.Enabled = username.Enabled = password.Enabled = true;
                    signIn.Text = "登录";
                    if (session is null) password.Focus();
                }
            }
        };
        fields.Controls.Add(signIn, 0, 5);
        fields.Controls.Add(info, 0, 6);
        fields.Controls.Add(choose, 0, 7);
        dialog.AcceptButton = signIn;
        return backdrop;
    }
}
