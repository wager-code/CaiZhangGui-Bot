using System.Windows;

namespace SixCount.WpfPreview;

public partial class LogDetailsWindow : Window
{
    internal LogDetailsWindow(LogEntry message)
    {
        InitializeComponent();
        TimeAndGroup.Text = $"{message.Time:MM-dd HH:mm:ss}  ·  {message.Group}";
        Sender.Text = $"消息来源  {message.Sender}";
        Direction.Text = $"收发方向  {message.DirectionLabel}";
        Delivery.Text = $"处理状态  {message.Status}";
        Body.Text = message.Body;
    }
}
