using System.Windows;

namespace SixCount.WpfPreview;

public partial class MainWindow : Window
{
    public MainWindow()
    {
        InitializeComponent();
        ShowLogin();
    }

    private void ShowLogin()
    {
        var login = new LoginView();
        login.SignedIn += ShowWorkbench;
        PageHost.Content = login;
    }

    private void ShowWorkbench()
    {
        var workbench = new WorkbenchView();
        workbench.SignedOut += ShowLogin;
        PageHost.Content = workbench;
    }
}
