using System.Windows;
using System.Windows.Automation.Peers;
using System.Windows.Controls;

namespace SixCount.WpfPreview;

public partial class LoginView : UserControl
{
    internal event Action? SignedIn;

    public LoginView()
    {
        InitializeComponent();
        DemoCredentials.Text = $"{PreviewSession.Username}  /  {PreviewSession.Password}";
    }

    private void FocusAccount(object sender, RoutedEventArgs e) => AccountField.Focus();

    private void FillDemo(object sender, RoutedEventArgs e)
    {
        AccountField.Text = PreviewSession.Username;
        PasswordField.Password = PreviewSession.Password;
        SignInButton.Focus();
    }

    private void SignIn(object sender, RoutedEventArgs e)
    {
        var account = AccountField.Text.Trim();
        if (account == PreviewSession.Username && PasswordField.Password == PreviewSession.Password)
        {
            PasswordField.Clear();
            SignedIn?.Invoke();
            return;
        }

        if (account != PreviewSession.Username)
        {
            AccountField.Focus();
            AccountField.SelectAll();
        }
        else
        {
            PasswordField.Focus();
            PasswordField.SelectAll();
        }

        LoginError.Text = account.Length == 0 || PasswordField.Password.Length == 0
            ? "请输入演示账号和密码。"
            : "账号或密码有误，可以点下方按钮填入演示账号。";
        LoginError.Visibility = Visibility.Visible;
        UIElementAutomationPeer.FromElement(LoginError)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private void ClearError(object sender, RoutedEventArgs e)
    {
        if (LoginError is not null)
            LoginError.Visibility = Visibility.Collapsed;
    }
}
