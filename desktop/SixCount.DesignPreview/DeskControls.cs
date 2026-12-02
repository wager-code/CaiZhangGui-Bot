using System.Drawing.Drawing2D;

namespace SixCount.DesignPreview;

internal static class DeskDrawing
{
    internal static GraphicsPath Round(RectangleF r, float radius)
    {
        var path = new GraphicsPath();
        float d = Math.Max(1, Math.Min(radius * 2, Math.Min(r.Width, r.Height)));
        path.AddArc(r.X, r.Y, d, d, 180, 90);
        path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }
}

internal sealed class DeskCard : Panel
{
    public Color Fill { get; init; } = Color.White;
    public Color Stroke { get; init; } = Color.FromArgb(215, 226, 240);
    public DeskCard() { DoubleBuffered = true; ResizeRedraw = true; }
    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        if (Width < 3 || Height < 3) return;
        e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
        using var path = DeskDrawing.Round(new RectangleF(0.7f, 0.7f, Width - 1.5f, Height - 1.5f), LogicalToDeviceUnits(10));
        using var brush = new SolidBrush(Fill);
        using var line = new Pen(Stroke);
        e.Graphics.FillPath(brush, path);
        e.Graphics.DrawPath(line, path);
    }
}

internal sealed class RobotMark : Control
{
    public RobotMark() { SetStyle(ControlStyles.SupportsTransparentBackColor, true); BackColor = Color.Transparent; }
    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float unit = Math.Min(Width, Height) / 56f;
        if (unit <= 0) return;
        g.TranslateTransform((Width - unit * 56) / 2, (Height - unit * 56) / 2);
        g.ScaleTransform(unit, unit);
        using var pen = new Pen(ForeColor, 3.4f) { StartCap = LineCap.Round, EndCap = LineCap.Round };
        using var ink = new SolidBrush(ForeColor);
        using var face = DeskDrawing.Round(new RectangleF(10, 17, 36, 29), 8);
        g.DrawPath(pen, face);
        g.DrawLine(pen, 28, 11, 28, 16); g.FillEllipse(ink, 24.8f, 6, 6.4f, 6.4f);
        g.DrawLine(pen, 6, 27, 6, 34); g.DrawLine(pen, 50, 27, 50, 34);
        g.FillEllipse(ink, 18.5f, 24, 5, 5); g.FillEllipse(ink, 32.5f, 24, 5, 5);
        g.DrawLine(pen, 23, 36, 33, 36);
    }
}

internal sealed class DeskButton : Button
{
    public Color Canvas { get; set; } = Color.White;
    private bool hot, down;
    public DeskButton() { DoubleBuffered = true; }
    protected override void OnMouseEnter(EventArgs e) { base.OnMouseEnter(e); hot = true; Invalidate(); }
    protected override void OnMouseLeave(EventArgs e) { base.OnMouseLeave(e); hot = down = false; Invalidate(); }
    protected override void OnMouseDown(MouseEventArgs e) { base.OnMouseDown(e); down = true; Invalidate(); }
    protected override void OnMouseUp(MouseEventArgs e) { base.OnMouseUp(e); down = false; Invalidate(); }
    protected override void OnPaint(PaintEventArgs e)
    {
        if (Width < 3 || Height < 3) return;
        var g = e.Graphics; g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Canvas);
        var fill = !Enabled ? SystemColors.Control : down ? FlatAppearance.MouseDownBackColor :
            hot ? FlatAppearance.MouseOverBackColor : BackColor;
        using var brush = new SolidBrush(fill);
        using var path = DeskDrawing.Round(new RectangleF(.6f,.6f,Width-1.2f,Height-1.2f), LogicalToDeviceUnits(6));
        g.FillPath(brush, path);
        if (FlatAppearance.BorderSize > 0) { using var pen = new Pen(FlatAppearance.BorderColor); g.DrawPath(pen, path); }
        var rect = ClientRectangle;
        if (Image is Image icon) {
            int x = LogicalToDeviceUnits(15);
            g.DrawImage(icon, x, (Height - icon.Height)/2, icon.Width, icon.Height);
            rect.X = x + icon.Width + LogicalToDeviceUnits(13);
            rect.Width = Math.Max(0, Width - rect.X - 3);
        }
        var align = Image != null ? TextFormatFlags.Left : TextFormatFlags.HorizontalCenter;
        TextRenderer.DrawText(g, Text, Font, rect, Enabled ? ForeColor : SystemColors.GrayText,
            align | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
        if (Focused && ShowFocusCues) ControlPaint.DrawFocusRectangle(g, Rectangle.Inflate(ClientRectangle,-4,-4), ForeColor, fill);
    }
    protected override void Dispose(bool disposing) { if (disposing) Image?.Dispose(); base.Dispose(disposing); }
}

internal sealed class ToggleBox : CheckBox
{
    public ToggleBox() { DoubleBuffered = true; }
    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics; g.Clear(BackColor); g.SmoothingMode = SmoothingMode.AntiAlias;
        int w = LogicalToDeviceUnits(42), h = LogicalToDeviceUnits(23), pad = LogicalToDeviceUnits(3);
        int y = (Height - h) / 2;
        var bar = new RectangleF(2, y, w, h);
        using var path = DeskDrawing.Round(bar, h / 2f);
        using var fill = new SolidBrush(!Enabled ? Color.Silver : Checked ? Color.FromArgb(0,98,238) : Color.SlateGray);
        g.FillPath(fill, path);
        int d = h - 2 * pad;
        g.FillEllipse(Brushes.White, Checked ? 2 + w - d - pad : 2 + pad, y + pad, d, d);
        if (Focused && ShowFocusCues) ControlPaint.DrawFocusRectangle(g, new Rectangle(0,y-2,w+5,h+4));
    }
}

internal sealed class LoginBackdrop : Panel
{
    public LoginBackdrop() { DoubleBuffered = true; ResizeRedraw = true; BackColor = Color.FromArgb(238,244,254); }
    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        var g = e.Graphics; g.SmoothingMode = SmoothingMode.AntiAlias;
        for (int layer = 0; layer < 2; layer++) {
            float w = Width, h = Height, offset = layer * h * .11f;
            using var wave = new GraphicsPath();
            wave.StartFigure();
            wave.AddBezier(0, h * .77f + offset, w*.32f, h*.85f + offset,
                w*.41f,h*1.05f + offset,w*.66f,h*.78f + offset);
            wave.AddBezier(w*.66f,h*.78f + offset,w*.80f,h*.63f + offset,w*.89f,h*.57f + offset,w,h*.53f + offset);
            wave.AddLine(w,h*.53f+offset,w,h); wave.AddLine(w,h,0,h); wave.CloseFigure();
            using var brush = new SolidBrush(layer == 0 ? Color.FromArgb(224,236,253) : Color.FromArgb(213,230,252));
            g.FillPath(brush,wave);
        }
    }
}
