#include "pch.h"
#include "MainWindow.xaml.h"
#include "resource.h"
#include <winrt/Windows.ApplicationModel.DataTransfer.h>
#include <winrt/Windows.Globalization.h>
#include <winrt/Windows.Graphics.Imaging.h>
#include <winrt/Windows.Media.Ocr.h>
#include <winrt/Windows.Storage.h>
#include <winrt/Windows.Storage.Pickers.h>
#include <winrt/Windows.Storage.Streams.h>
#include <winrt/Microsoft.UI.Xaml.Media.Imaging.h>
#if __has_include("MainWindow.g.cpp")
#include "MainWindow.g.cpp"
#endif

#include <commctrl.h>
#include <shellapi.h>
#include <shobjidl.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <ctime>
#include <filesystem>

using namespace winrt;
using namespace Microsoft::UI::Xaml;
using Microsoft::UI::Xaml::Automation::AutomationProperties;
using namespace Microsoft::UI::Xaml::Controls;
using namespace Microsoft::UI::Xaml::Input;
using namespace Windows::Data::Json;
using Microsoft::UI::Xaml::Controls::Primitives::ToggleButton;
using Microsoft::UI::Xaml::Media::SolidColorBrush;
using Microsoft::UI::Xaml::Media::ThemeShadow;

namespace
{
    hstring CopyHistoryExport(hstring const& source, hstring const& folder, hstring const& name)
    {
        std::filesystem::path base{folder.c_str()}, filename{name.c_str()};
        auto destination = base / filename;
        for (unsigned suffix = 2; ; ++suffix)
        {
            if (CopyFileW(source.c_str(), destination.c_str(), TRUE))
                return hstring{destination.filename().native()};
            auto const error = GetLastError();
            if (error != ERROR_FILE_EXISTS && error != ERROR_ALREADY_EXISTS)
                throw_hresult(HRESULT_FROM_WIN32(error));
            destination = base / (filename.stem().native() + L" (" + std::to_wstring(suffix) + L")" + filename.extension().native());
        }
    }

    JsonObject AuthorizationRequest(hstring const& operation, std::optional<preview::ServerAuthorizationRequest> const& scheduled)
    {
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(operation));
        if (!scheduled)
            return request;
        request.SetNamedValue(L"wechat_account_id", JsonValue::CreateStringValue(hstring{scheduled->account}));
        if (auto const& change = scheduled->change)
        {
            request.SetNamedValue(L"group_id", JsonValue::CreateStringValue(hstring{change->groupId}));
            request.SetNamedValue(L"revision", JsonValue::CreateStringValue(hstring{change->revision}));
            request.SetNamedValue(L"operation_id", JsonValue::CreateStringValue(hstring{change->operationId}));
            request.SetNamedValue(L"operation", JsonValue::CreateStringValue(hstring{change->operation}));
            if (change->days > 0)
                request.SetNamedValue(L"days", JsonValue::CreateNumberValue(change->days));
        }
        return request;
    }

    SolidColorBrush Brush(uint32_t rgb, uint8_t alpha = 255)
    {
        return SolidColorBrush{Windows::UI::Color{
            alpha,
            static_cast<uint8_t>(rgb >> 16),
            static_cast<uint8_t>(rgb >> 8),
            static_cast<uint8_t>(rgb),
        }};
    }

    constexpr uint32_t Ink = 0x10203B;
    constexpr uint32_t Muted = 0x465978;
    constexpr uint32_t Blue = 0x124ACF;
    constexpr uint32_t Green = 0x126443;
    constexpr uint32_t Amber = 0x89530B;
    constexpr uint32_t Line = 0xD4E0F2;

    hstring FormatTime(preview::TimePoint time, wchar_t const* format = L"%H:%M:%S")
    {
        auto value = std::chrono::system_clock::to_time_t(time);
        std::tm local{};
        localtime_s(&local, &value);
        wchar_t result[32]{};
        std::wcsftime(result, std::size(result), format, &local);
        return hstring{result};
    }

    TextBlock Text(hstring const& value, double size = 13, uint32_t color = Ink)
    {
        TextBlock text;
        text.Text(value);
        text.FontSize(size);
        text.Foreground(Brush(color));
        text.VerticalAlignment(VerticalAlignment::Center);
        text.TextTrimming(TextTrimming::CharacterEllipsis);
        return text;
    }

    Grid Columns(std::initializer_list<double> widths)
    {
        Grid grid;
        for (auto width : widths)
        {
            ColumnDefinition column;
            column.Width(width == 0. ? GridLength{1., GridUnitType::Star} : GridLength{width, GridUnitType::Pixel});
            grid.ColumnDefinitions().Append(column);
        }
        return grid;
    }

    void AddCell(Grid const& row, FrameworkElement const& element, int column, double inset = 12.)
    {
        element.Margin({inset, 0., 4., 0.});
        Grid::SetColumn(element, column);
        row.Children().Append(element);
    }

    constexpr std::initializer_list<double> LogWidths{83., 108., 62., 0., 100., 68.};
    constexpr std::initializer_list<double> AccountWidths{176., 0., 116., 142.};
    constexpr std::initializer_list<double> GroupWidths{0., 104., 164., 106., 90.};
    constexpr std::initializer_list<double> HistoryWidths{62., 96., 126., 0., 70., 93., 65.};
    constexpr std::initializer_list<double> BoardRiskWidths{64., 70., 67., 0., 117., 118.};
    constexpr std::initializer_list<double> CombinationWidths{108., 0., 88., 102., 92.};
    constexpr std::initializer_list<double> CashWidths{64., 86., 88., 0., 72., 66.};
    constexpr std::array RegionKeys{L"Macau", L"OldMacau", L"HK"};
    constexpr std::size_t GroupsPerPage = 25;
    constexpr std::size_t GroupShortcutLimit = 3;

    bool RobotRepliesConfigured()
    {
        wchar_t flag[2]{};
        return GetEnvironmentVariableW(L"SIXCOUNT_ROBOT_SERVER_URL", nullptr, 0) != 0 &&
            GetEnvironmentVariableW(L"SIXCOUNT_ROBOT_DEVICE_TOKEN", nullptr, 0) != 0 &&
            GetEnvironmentVariableW(L"SIXCOUNT_ROBOT_ENABLE_REPLIES", flag, 2) == 1 && flag[0] == L'1';
    }

    hstring LocalDate()
    {
        SYSTEMTIME now{};
        GetLocalTime(&now);
        wchar_t text[16]{};
        swprintf_s(text, L"%04u-%02u-%02u", static_cast<unsigned>(now.wYear), static_cast<unsigned>(now.wMonth),
                   static_cast<unsigned>(now.wDay));
        return hstring{text};
    }

    hstring NumberLabel(int number)
    {
        auto value = to_hstring(number);
        return number < 10 ? L"0" + value : value;
    }

    uint32_t WaveColor(hstring const& wave)
    {
        if (wave == L"红")
            return 0xA5243C;
        if (wave == L"绿")
            return 0x146246;
        return wave == L"蓝" ? Blue : Muted;
    }

    void FillNumberGrid(Grid const& grid, JsonArray const& rows, JsonArray const& annotations)
    {
        grid.Children().Clear();
        if (!grid.ColumnDefinitions().Size())
        {
            grid.RowSpacing(3.);
            grid.ColumnSpacing(3.);
            for (int index = 0; index < 7; ++index)
            {
                ColumnDefinition column;
                column.Width({1., GridUnitType::Star});
                grid.ColumnDefinitions().Append(column);
                RowDefinition row;
                row.Height({0., GridUnitType::Auto});
                grid.RowDefinitions().Append(row);
            }
        }
        for (uint32_t index = 0; index < rows.Size(); ++index)
        {
            auto data = rows.GetAt(index).GetObject();
            auto annotation = annotations.GetAt(index).GetObject();
            auto const number = NumberLabel(static_cast<int>(data.GetNamedNumber(L"number")));
            auto const amount = data.GetNamedString(L"amount");
            auto const wave = annotation.GetNamedString(L"wave");
            auto const active = amount != L"0";
            Border tile;
            tile.Background(Brush(active ? 0xE1EDFF : 0xF7FAFF));
            tile.BorderThickness({1., 1., 1., 1.});
            tile.BorderBrush(Brush(active ? 0xA9C5F1 : 0xE0E8F4));
            tile.CornerRadius({6., 6., 6., 6.});
            tile.Padding({2., 2., 2., 2.});
            auto numberText = Text(number, 11, WaveColor(wave));
            numberText.HorizontalAlignment(HorizontalAlignment::Center);
            numberText.FontWeight(Windows::UI::Text::FontWeight{650});
            auto amountText = Text(amount, 12, active ? Ink : Muted);
            amountText.HorizontalAlignment(HorizontalAlignment::Center);
            amountText.FontWeight(Windows::UI::Text::FontWeight{static_cast<uint16_t>(active ? 650 : 400)});
            StackPanel lines;
            lines.Spacing(3.);
            lines.Children().Append(numberText);
            lines.Children().Append(amountText);
            tile.Child(lines);
            ToolTipService::SetToolTip(tile, box_value(number + L"号 · " + annotation.GetNamedString(L"zodiac") + L" · " +
                                                        wave + L"波 · 金额 " + amount));
            Grid::SetRow(tile, index / 7);
            Grid::SetColumn(tile, index % 7);
            grid.Children().Append(tile);
        }
    }

    Grid Header(std::initializer_list<double> widths, std::initializer_list<wchar_t const*> names)
    {
        auto header = Columns(widths);
        int column = 0;
        for (auto name : names)
        {
            auto label = Text(name, 13, Muted);
            label.FontWeight(Windows::UI::Text::FontWeight{600});
            AddCell(header, label, column++);
        }
        return header;
    }

    Border RowDivider(Grid const& row, double minHeight = 0.)
    {
        Border line;
        line.MinHeight(minHeight);
        line.BorderThickness({0., 0., 0., 1.});
        line.BorderBrush(Brush(Line));
        line.Child(row);
        return line;
    }

    StackPanel TwoLines(FrameworkElement const& first, FrameworkElement const& second)
    {
        StackPanel panel;
        panel.Spacing(3.);
        panel.VerticalAlignment(VerticalAlignment::Center);
        panel.Children().Append(first);
        panel.Children().Append(second);
        return panel;
    }

    Border Badge(hstring const& label, uint32_t foreground, uint32_t background)
    {
        Border badge;
        badge.CornerRadius({12., 12., 12., 12.});
        badge.Padding({9., 3., 9., 3.});
        badge.Background(Brush(background));
        badge.HorizontalAlignment(HorizontalAlignment::Left);
        badge.VerticalAlignment(VerticalAlignment::Center);
        auto text = Text(label, 12, foreground);
        text.FontWeight(Windows::UI::Text::FontWeight{600});
        badge.Child(text);
        return badge;
    }

    FontIcon Glyph(hstring const& icon, double size, uint32_t color)
    {
        FontIcon result;
        result.Glyph(icon);
        result.FontSize(size);
        result.Foreground(Brush(color));
        return result;
    }

    void SetActionLabel(Button const& button, hstring const& label, hstring const& icon, uint32_t color)
    {
        if (AutomationProperties::GetName(button) == label)
            return;
        StackPanel content;
        content.Orientation(Orientation::Horizontal);
        content.Spacing(7.);
        content.Children().Append(Glyph(icon, 14., color));
        auto caption = Text(label, 13, color);
        caption.FontWeight(Windows::UI::Text::FontWeight{600});
        content.Children().Append(caption);
        button.Content(content);
        AutomationProperties::SetName(button, label);
    }

    wchar_t const* MonitorLabel(preview::MonitorState state)
    {
        using enum preview::MonitorState;
        switch (state)
        {
        case preview::MonitorState::AuthorizationUnavailable: return L"授权待同步";
        case Monitoring: return L"监听中";
        case Starting: return L"正在读取";
        case Retrying: return L"读取中断 · 重试中";
        case Paused: return L"全局暂停";
        case StopPending: return L"已停听 · 等待确认";
        case NoPeriod: return L"待设置授权期";
        case OutsidePeriod: return L"未在授权期";
        case NotAuthorized: return L"未授权";
        case Unreadable: return L"暂不可读取";
        case InactiveAccount: return L"账号未启用";
        default: return L"本群未开启";
        }
    }

    LRESULT CALLBACK LimitWindowSize(HWND hwnd, UINT message, WPARAM wParam, LPARAM lParam, UINT_PTR id, DWORD_PTR)
    {
        if (message == WM_NCDESTROY)
            RemoveWindowSubclass(hwnd, LimitWindowSize, id);
        auto const result = DefSubclassProc(hwnd, message, wParam, lParam);
        if (message == WM_GETMINMAXINFO)
        {
            auto const dpi = static_cast<int>(GetDpiForWindow(hwnd));
            auto const bounds = reinterpret_cast<MINMAXINFO*>(lParam);
            bounds->ptMinTrackSize.x = MulDiv(840, dpi, 96);
            bounds->ptMinTrackSize.y = MulDiv(510, dpi, 96);
        }
        return result;
    }

    std::wstring_view TrimAccount(hstring const& raw)
    {
        std::wstring_view value{raw};
        auto const first = value.find_first_not_of(L" \t\r\n");
        if (first == std::wstring_view::npos)
            return {};
        return value.substr(first, value.find_last_not_of(L" \t\r\n") - first + 1);
    }

    JsonObject TrialTransferRequest(hstring const& operation, hstring const& day, int id, hstring const& region)
    {
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(operation));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(day));
        request.SetNamedValue(L"id", JsonValue::CreateNumberValue(id));
        request.SetNamedValue(L"region", JsonValue::CreateStringValue(region));
        return request;
    }
}

namespace winrt::SixCountCppPreview::implementation
{
    struct MainWindow::OrderDetailView
    {
        ContentDialog dialog;
        TextBox body;
        TextBlock counter;
        TextBlock status;
        Button transfers;
        std::array<Button, 4> buttons;
        hstring day;
        int id = 0;
        int revision = 0;
        int page = 0;
        int pages = 1;
        bool editable = false;
        bool open = true;

        void UpdateButtons(bool loading) const
        {
            buttons[0].IsEnabled(!loading && page > 0);
            buttons[1].IsEnabled(!loading && page > 0);
            buttons[2].IsEnabled(!loading && page + 1 < pages);
            buttons[3].IsEnabled(!loading && page + 1 < pages);
            transfers.IsEnabled(!loading);
            dialog.IsPrimaryButtonEnabled(!loading && editable);
            dialog.IsSecondaryButtonEnabled(!loading && editable);
        }

        void ShowPage(JsonObject const& reply)
        {
            page = static_cast<int>(reply.GetNamedNumber(L"page"));
            pages = static_cast<int>(reply.GetNamedNumber(L"pages"));
            editable = reply.GetNamedBoolean(L"editable");
            body.Text(reply.GetNamedString(L"text"));
            body.Select(0, 0);
            counter.Text(L"第 " + to_hstring(page + 1) + L" / " + to_hstring(pages) + L" 页");
        }
    };

    void MainWindow::Setup()
    {
        Title(L"彩掌柜机器人");
        if (RobotRepliesConfigured())
        {
            UseLocalWechat().Content(box_value(L"连接本机微信并启用自动回复"));
        }
        SetupTitleBar();
        SizeWindow();
        HWND hwnd{};
        check_hresult(m_inner.as<::IWindowNative>()->get_WindowHandle(&hwnd));
        auto const dpi = GetDpiForWindow(hwnd);
        auto setIcon = [&](WPARAM slot, int width, int height)
        {
            auto const icon = LoadImageW(GetModuleHandleW(nullptr), MAKEINTRESOURCEW(IDI_ROBOT), IMAGE_ICON,
                GetSystemMetricsForDpi(width, dpi), GetSystemMetricsForDpi(height, dpi), LR_SHARED);
            if (icon)
                SendMessageW(hwnd, WM_SETICON, slot, reinterpret_cast<LPARAM>(icon));
        };
        setIcon(ICON_SMALL, SM_CXSMICON, SM_CYSMICON);
        setIcon(ICON_BIG, SM_CXICON, SM_CYICON);
        ApplyCardShadows();
        Root().PreviewKeyDown([weak = get_weak()](IInspectable const&, KeyRoutedEventArgs const& args)
        {
            auto window = weak.get();
            if (!window || window->m_page != Page::Lab)
                return;
            using Windows::System::VirtualKey;
            if (args.Key() == VirtualKey::F5)
            {
                args.Handled(true);
                window->RunLab(L"preview");
            }
            else if (args.Key() == VirtualKey::Enter && (GetKeyState(VK_CONTROL) & 0x8000))
            {
                args.Handled(true);
                if (!window->m_labDraft.empty())
                    window->RunLab(L"commit");
            }
        });
        Root().SizeChanged([weak = get_weak()](IInspectable const&, SizeChangedEventArgs const& args)
        {
            if (auto window = weak.get())
            {
                auto const compact = args.NewSize().Width < 960.;
                auto const shortWindow = args.NewSize().Height < 580.;
                auto const compactNav = compact || shortWindow;
                auto const side = compact ? 166. : 202.;
                if (window->SidebarColumn().Width().Value != side)
                    window->SidebarColumn().Width({side, GridUnitType::Pixel});
                window->m_compactSidebar = compactNav;
                window->SidebarLayout().Padding({13, compactNav ? 10. : 19., 13, 14});
                window->SidebarNavigation().Spacing(compactNav ? 2. : 4.);
                window->SidebarBrand().Margin({3, 0, 0, compactNav ? 4. : 21.});
                window->SidebarDivider().Margin({3, compactNav ? 5. : 12., 3, compactNav ? 4. : 8.});
                window->SidebarFooter().Margin({3, compactNav ? 6. : 10., 3, 0});
                for (auto const& item : {window->WorkbenchNav(), window->AccountsNav(), window->GroupsNav(), window->LabNav(),
                                         window->HistoryNav(), window->NumberBoardNav(), window->CombinationsNav(), window->RecipientsNav()})
                {
                    item.MinHeight(compactNav ? 27. : 42.);
                    item.Padding({13, compactNav ? 3. : 6., 13, compactNav ? 3. : 6.});
                }
                for (auto const& child : window->GroupShortcuts().Children())
                {
                    auto shortcut = child.as<ToggleButton>();
                    shortcut.MinHeight(compactNav ? 26. : 35.);
                    shortcut.Padding({11, compactNav ? 3. : 5., 11, compactNav ? 3. : 5.});
                }
                auto const margin = compact ? 16. : 24.;
                window->PageHeader().Padding({margin, 0, margin, 0});
                for (auto const& page : {window->ConsolePage(), window->AccountsPage(), window->GroupsPage(), window->LabPage(),
                                         window->HistoryPage(), window->NumberBoardPage(), window->CombinationsPage(), window->RecipientsPage()})
                    page.Margin({margin, compact ? 11. : 17., margin, compact ? 14. : 20.});
                auto const loginPadding = shortWindow ? 16. : 24.;
                auto const loginMargin = shortWindow ? 10. : 20.;
                window->LoginCard().Padding({26., loginPadding, 26., loginPadding});
                window->LoginCard().Margin({20., loginMargin, 20., loginMargin});
                window->LogSearch().Width(compact ? 108. : 132.);
                window->LabInput().MinHeight(shortWindow ? 92. : 124.);
            }
        });
        HistoryHeader().Child(Header(HistoryWidths, {L"单号", L"客户", L"地区", L"原文", L"总额", L"状态", L"操作"}));
        BoardRiskHeader().Child(Header(BoardRiskWidths, {L"号码", L"生肖", L"波色", L"金额", L"预计赔付", L"预计盈亏"}));
        ComboHeader().Child(Header(CombinationWidths, {L"玩法", L"号码或组合", L"本金", L"中奖派彩", L"结果"}));
        CashHeader().Child(Header(CashWidths, {L"编号", L"项目", L"金额", L"说明", L"状态", L"操作"}));
        ConnectionCard().SizeChanged([weak = get_weak()](IInspectable const&, SizeChangedEventArgs const& args)
        {
            if (auto window = weak.get())
            {
                auto const visibility = args.NewSize().Width >= 228. ? Visibility::Visible : Visibility::Collapsed;
                window->ConnectionArt().Visibility(visibility);
                window->ListeningArt().Visibility(visibility);
                window->QueueArt().Visibility(visibility);
            }
        });
        Credentials().Text(hstring{preview::DemoAccount} + L"  /  " + hstring{preview::DemoPassword});
        CurrentAccount().Text(hstring{preview::DemoAccount});
        std::error_code markerError;
        m_newDeployment = std::filesystem::exists(preview::ProgramDirectory() / L"portable-deployment.json", markerError)
            || markerError.value() != 0;
        if (m_newDeployment)
        {
            DemoCredentialsPanel().Visibility(Visibility::Collapsed);
            LoginModeFooter().Visibility(Visibility::Collapsed);
            UseDesktopServer().IsChecked(true);
            UseLocalWechat().IsChecked(false);
            UseLocalWechat().Visibility(Visibility::Collapsed);
            LoadConnectionSetup();
        }
        else if (GetEnvironmentVariableW(L"SIXCOUNT_DESKTOP_SERVER_URL", nullptr, 0))
        {
            UseDesktopServer().Visibility(Visibility::Visible);
            UseDesktopServer().IsChecked(true);
            LoginHint().Text(L"使用服务器账号登录，或填入本机演示账号。");
            LoginHint().Visibility(Visibility::Visible);
        }

        for (auto direction : {preview::Direction::All, preview::Direction::Incoming, preview::Direction::Outgoing})
            DirectionFilter().Items().Append(box_value(hstring{preview::DirectionName(direction)}));
        DirectionFilter().SelectedIndex(0);
        GroupFilter().SelectionChanged({this, &MainWindow::ChangeFilter});
        DirectionFilter().SelectionChanged({this, &MainWindow::ChangeFilter});
        GroupAccountPicker().SelectionChanged([weak = get_weak()](IInspectable const&, SelectionChangedEventArgs const&)
        {
            if (auto window = weak.get(); window && window->m_session && !window->m_updatingGroups)
            {
                auto const index = window->GroupAccountPicker().SelectedIndex();
                if (index >= 0)
                    window->SelectWechat(window->m_session->Accounts()[index].key);
            }
        });
        GroupSearch().TextChanged([weak = get_weak()](IInspectable const&, TextChangedEventArgs const&)
        {
            if (auto window = weak.get(); window && window->m_session && !window->m_updatingGroups)
            {
                window->m_groupPage = 0;
                window->RenderGroups();
            }
        });
        GroupPrevious().Click([weak = get_weak()](IInspectable const&, RoutedEventArgs const&)
        {
            if (auto window = weak.get(); window && window->m_session && window->m_groupPage > 0)
            {
                --window->m_groupPage;
                window->RenderGroups();
            }
        });
        GroupNext().Click([weak = get_weak()](IInspectable const&, RoutedEventArgs const&)
        {
            if (auto window = weak.get(); window && window->m_session)
            {
                ++window->m_groupPage;
                window->RenderGroups();
            }
        });

        LogHeader().Child(Header(LogWidths, {L"时间", L"群聊", L"方向", L"消息内容", L"状态", L"操作"}));
        AccountsHeader().Child(Header(AccountWidths, {L"微信名称", L"微信 ID", L"监控授权", L"操作"}));
        GroupsHeader().Child(Header(GroupWidths, {L"群名和群 ID", L"读取与授权", L"授权有效期", L"本群开关", L"操作"}));

        m_periodTimer = DispatcherQueue().CreateTimer();
        m_periodTimer.Interval(std::chrono::seconds{1});
        m_periodTimer.Tick([weak = get_weak()](IInspectable const&, IInspectable const&)
        {
            if (auto window = weak.get())
            {
                if (window->m_setupBusy)
                    return;
                window->CheckDesktopSession();
                auto now = preview::Clock::now();
                if (window->m_nextExpiry && now >= *window->m_nextExpiry)
                {
                    if (window->m_page == Page::Groups)
                        window->RenderGroups();
                    window->RenderState(L"到期的群已自动停止监听。", now);
                }
                if (window->m_authorizationSource)
                {
                    window->SaveServerAuthorizationChanges();
                    window->SyncServerAuthorization();
                }
                if (window->m_uploadSource)
                    window->SyncUploadQueue();
                if (window->m_localWechat)
                    window->PollLocalWechat();
            }
        });
    }

    Style MainWindow::ViewStyle(hstring const& name)
    {
        return Root().Resources().Lookup(box_value(name)).as<Style>();
    }

    void MainWindow::SetupTitleBar()
    {
        if (!Microsoft::UI::Windowing::AppWindowTitleBar::IsCustomizationSupported())
        {
            AppCaption().Visibility(Visibility::Collapsed);
            return;
        }

        CaptionText().Text(Title());
        ExtendsContentIntoTitleBar(true);
        SetTitleBar(AppCaption());

        auto const transparent = Windows::UI::Color{0, 0, 0, 0};
        auto const dark = Windows::UI::Color{255, 16, 32, 59};
        auto const muted = Windows::UI::Color{255, 70, 89, 120};
        auto titleBar = AppWindow().TitleBar();
        titleBar.ButtonBackgroundColor(transparent);
        titleBar.ButtonInactiveBackgroundColor(transparent);
        titleBar.ButtonForegroundColor(dark);
        titleBar.ButtonInactiveForegroundColor(muted);
    }

    void MainWindow::ApplyCardShadows()
    {
        ThemeShadow shadow;
        shadow.Receivers().Append(WorkspaceLayer());
        for (auto const& card : {ConnectionCard(), ListeningCard(), QueueCard(), LogPanel(), AccountPanel(), GroupsPanel(),
                                 LabInputCard(), LabOutputCard(), HistoryCard()})
        {
            card.Shadow(shadow);
            card.Translation({0, 0, 9});
        }
        ThemeShadow loginShadow;
        loginShadow.Receivers().Append(LoginBackdrop());
        LoginCard().Shadow(loginShadow);
        LoginCard().Translation({0, 0, 9});
    }

    void MainWindow::SizeWindow()
    {
        HWND hwnd{};
        check_hresult(m_inner.as<::IWindowNative>()->get_WindowHandle(&hwnd));
        SetWindowSubclass(hwnd, LimitWindowSize, 1, 0);

        auto window = AppWindow();
        auto area = Microsoft::UI::Windowing::DisplayArea::GetFromWindowId(
            window.Id(), Microsoft::UI::Windowing::DisplayAreaFallback::Primary).WorkArea();
        auto dpi = static_cast<int>(GetDpiForWindow(hwnd));
        auto width = std::min(MulDiv(1120, dpi, 96), area.Width);
        auto height = std::min(MulDiv(720, dpi, 96), area.Height);
        window.MoveAndResize({area.X + (area.Width - width) / 2, area.Y + (area.Height - height) / 2, width, height});
    }

    void MainWindow::FocusLogin(IInspectable const&, RoutedEventArgs const&)
    {
        Account().Focus(FocusState::Programmatic);
    }

    void MainWindow::FillDemo(IInspectable const&, RoutedEventArgs const&)
    {
        UseDesktopServer().IsChecked(false);
        Account().Text(hstring{preview::DemoAccount});
        Password().Password(hstring{preview::DemoPassword});
        LoginMessage().Visibility(Visibility::Collapsed);
        LoginButton().Focus(FocusState::Programmatic);
    }

    void MainWindow::Login(IInspectable const&, RoutedEventArgs const&)
    {
        AttemptLogin();
    }

    void MainWindow::LoginKey(IInspectable const&, KeyRoutedEventArgs const& args)
    {
        if (args.Key() == Windows::System::VirtualKey::Enter)
        {
            args.Handled(true);
            AttemptLogin();
        }
    }

    void MainWindow::SetLoginBusy(bool busy)
    {
        m_loginBusy = busy;
        LoginButton().Content(box_value(hstring{busy ? L"正在登录…" : L"登录"}));
        LoginButton().IsEnabled(!busy && !m_setupBusy);
        CaptureSetupButton().IsEnabled(!busy && !m_setupBusy && !m_sharedBusy);
        Account().IsEnabled(!busy);
        Password().IsEnabled(!busy);
        UseDesktopServer().IsEnabled(!busy);
        UseLocalWechat().IsEnabled(!busy);
        FillDemoButton().IsEnabled(!busy);
    }

    Windows::Foundation::IAsyncOperation<JsonObject> MainWindow::RequestConnectionSetup(JsonObject request)
    {
        co_await resume_background();
        try
        {
            preview::LocalWechat settings{L"portable_settings.py"};
            co_return settings.Request(request);
        }
        catch (...)
        {
            JsonObject failure;
            failure.SetNamedValue(L"status", JsonValue::CreateStringValue(L"profile"));
            co_return failure;
        }
    }

    void MainWindow::ApplyConnectionSetup(JsonObject const& result)
    {
        auto const status = result.GetNamedString(L"status", L"profile");
        auto const value = result.GetNamedValue(L"profile", nullptr);
        m_setupProfile = status == L"ok" && value && value.ValueType() == JsonValueType::Object ?
            value.GetObject() : JsonObject{nullptr};
        m_setupBusy = false;
        SetLoginBusy(false);
    }

    bool MainWindow::HasCaptureSetup() const
    {
        return m_setupProfile && !m_setupProfile.GetNamedString(L"robot", L"").empty();
    }

    bool MainWindow::IsCaptureAccount(hstring const& account) const
    {
        if (!HasCaptureSetup() || account.empty())
            return false;
        auto const configured = m_setupProfile.GetNamedString(L"desktop_account", L"");
        return !configured.empty() && CompareStringOrdinal(account.c_str(), -1, configured.c_str(), -1, TRUE) == CSTR_EQUAL;
    }

    fire_and_forget MainWindow::LoadConnectionSetup()
    {
        auto keepAlive = get_strong();
        m_setupBusy = true;
        SetLoginBusy(false);
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"read"));
        ApplyConnectionSetup(co_await RequestConnectionSetup(request));
    }

    fire_and_forget MainWindow::ShowCaptureSetup(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_newDeployment || !m_desktopSource || m_loginBusy || m_setupBusy || m_sharedBusy)
            co_return;
        auto keepAlive = get_strong();
        m_setupBusy = true;
        SetLoginBusy(false);
        ContentDialog dialog;
        StyleDialog(dialog, L"采集设置", L"\uE713", L"保存后需重新登录");
        dialog.PrimaryButtonText(L"保存并启用");
        dialog.CloseButtonText(L"取消");
        dialog.DefaultButton(ContentDialogButton::Close);
        TextBox robot;
        auto const captureAccount = CurrentAccount().Text();
        bool const reusable = HasCaptureSetup() && (IsCaptureAccount(captureAccount) ||
            m_setupProfile.GetNamedString(L"desktop_account", L"").empty());
        robot.Style(ViewStyle(L"SoftTextBox"));
        robot.Header(box_value(hstring{L"机器人标识"}));
        robot.MaxLength(120);
        AutomationProperties::SetName(robot, L"机器人标识");
        if (reusable)
            robot.Text(m_setupProfile.GetNamedString(L"robot"));
        PasswordBox credential;
        credential.Style(ViewStyle(L"SoftPasswordBox"));
        credential.Header(box_value(hstring{L"设备凭证"}));
        credential.MaxLength(128);
        AutomationProperties::SetName(credential, L"设备凭证");
        if (reusable)
            credential.PlaceholderText(L"连接信息相同时可留空");

        ComboBox imageKind;
        imageKind.Style(ViewStyle(L"SoftCombo"));
        imageKind.Header(box_value(L"原图 OCR 类型"));
        AutomationProperties::SetName(imageKind, L"原图 OCR 类型");
        imageKind.HorizontalAlignment(HorizontalAlignment::Stretch);
        imageKind.Items().Append(box_value(L"手写图片"));
        imageKind.Items().Append(box_value(L"通用图片"));
        imageKind.SelectedIndex(m_setupProfile && m_setupProfile.GetNamedString(L"image_kind", L"handwritten") == L"general" ? 1 : 0);

        CheckBox replies, textAi;
        replies.Content(box_value(hstring{L"启用授权群自动回复"}));
        textAi.Content(box_value(hstring{L"允许后台按规则使用文字 AI"}));
        replies.IsChecked(m_setupProfile && m_setupProfile.GetNamedBoolean(L"replies", false));
        textAi.IsChecked(m_setupProfile && m_setupProfile.GetNamedBoolean(L"text_ai", false));
        StackPanel alternate;
        alternate.Spacing(8);
        for (auto const& item : {replies, textAi})
            alternate.Children().Append(item);
        Expander advanced;
        advanced.Header(box_value(hstring{L"收发选项"}));
        advanced.HorizontalContentAlignment(HorizontalAlignment::Stretch);
        advanced.Content(alternate);
        auto alert = Text(L"", 13, 0xAC2A39);
        alert.TextWrapping(TextWrapping::Wrap);
        AutomationProperties::SetLiveSetting(alert, Microsoft::UI::Xaml::Automation::Peers::AutomationLiveSetting::Assertive);
        StackPanel fields;
        fields.Spacing(8);
        fields.Children().Append(robot);
        fields.Children().Append(credential);
        fields.Children().Append(imageKind);
        fields.Children().Append(advanced);
        fields.Children().Append(alert);
        ScrollViewer scroll;
        scroll.Content(fields);
        scroll.MaxHeight(400);
        scroll.HorizontalScrollMode(ScrollMode::Disabled);
        scroll.VerticalScrollBarVisibility(ScrollBarVisibility::Auto);
        dialog.Content(scroll);

        while (co_await dialog.ShowAsync() == ContentDialogResult::Primary)
        {
            JsonObject request;
            request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"save"));
            request.SetNamedValue(L"robot", JsonValue::CreateStringValue(robot.Text()));
            request.SetNamedValue(L"desktop_account", JsonValue::CreateStringValue(captureAccount));
            request.SetNamedValue(L"credential", JsonValue::CreateStringValue(credential.Password()));
            request.SetNamedValue(L"image_kind", JsonValue::CreateStringValue(imageKind.SelectedIndex() == 1 ? L"general" : L"handwritten"));
            request.SetNamedValue(L"replies", JsonValue::CreateBooleanValue(replies.IsChecked().Value()));
            request.SetNamedValue(L"text_ai", JsonValue::CreateBooleanValue(textAi.IsChecked().Value()));
            credential.Password(L"");
            auto result = co_await RequestConnectionSetup(request);
            request.Clear();
            auto const status = result.GetNamedString(L"status");
            if (status == L"ok")
            {
                ApplyConnectionSetup(result);
                Logout(nullptr, nullptr);
                Account().Text(captureAccount);
                LoginHint().Text(L"采集配置已保存。请重新登录以启用采集。");
                LoginHint().Visibility(Visibility::Visible);
                Account().Focus(FocusState::Programmatic);
                co_return;
            }
            alert.Text(status == L"robot" ? L"请输入后台发放的机器人标识。" :
                status == L"image_kind" ? L"请选择手写图片或通用图片。" :
                status == L"credential" ? L"请输入有效的新设备凭证，或重新填写后保存。" :
                L"无法保存采集配置，请核对本机目录权限。");
        }
        credential.Password(L"");
        m_setupBusy = false;
        SetLoginBusy(false);
    }

    fire_and_forget MainWindow::AttemptLogin()
    {
        if (m_loginBusy || m_setupBusy)
            co_return;
        auto const raw = Account().Text();
        hstring const account{TrimAccount(raw)};
        auto password = Password().Password();
        bool const server = UseDesktopServer().IsChecked().Value();
        bool local = m_newDeployment ? IsCaptureAccount(account) : UseLocalWechat().IsChecked().Value();
        bool scopeDenied = false;
        if (!server && (account != preview::DemoAccount || std::wstring_view{password} != preview::DemoPassword))
        {
            LoginMessage().Text(account.empty() || password.empty()
                ? L"请输入演示账号和密码。" : L"账号或密码有误，可以点下方按钮填入演示账号。");
            LoginMessage().Visibility(Visibility::Visible);
            if (account != preview::DemoAccount)
            {
                Account().Focus(FocusState::Programmatic);
                Account().SelectAll();
            }
            else
            {
                Password().Focus(FocusState::Programmatic);
                Password().SelectAll();
            }
            co_return;
        }

        if (server)
        {
            if (account.empty() || password.empty())
            {
                LoginMessage().Text(L"请输入服务器账号和密码。");
                LoginMessage().Visibility(Visibility::Visible);
                co_return;
            }
            auto lifetime = get_strong();
            auto source = std::make_shared<preview::LocalWechat>(L"desktop_cloud.py");
            JsonObject request;
            request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"login"));
            request.SetNamedValue(L"username", JsonValue::CreateStringValue(account));
            request.SetNamedValue(L"password", JsonValue::CreateStringValue(password));
            if (m_newDeployment)
            {
                request.SetNamedValue(L"bind_robot", JsonValue::CreateBooleanValue(local));
                request.SetNamedValue(L"allow_unbound", JsonValue::CreateBooleanValue(local));
            }
            password.clear();
            winrt::apartment_context ui;
            LoginMessage().Visibility(Visibility::Collapsed);
            Password().Password(L"");
            SetLoginBusy(true);
            co_await resume_background();
            hstring status;
            bool bound = false;
            try
            {
                auto result = source->Request(request);
                status = result.GetNamedString(L"status");
                bound = result.GetNamedBoolean(L"robot_bound", !m_newDeployment);
                scopeDenied = result.GetNamedBoolean(L"capture_scope_denied", false);
            }
            catch (...) { status = L"offline"; }
            request.Clear();
            co_await ui;
            SetLoginBusy(false);
            if (status != L"ok")
            {
                LoginMessage().Text(status == L"denied" ? L"账号密码有误，或机器人授权已停用或到期。" :
                    status == L"limited" ? L"登录请求较多，请稍后再试。" :
                    status == L"configuration" ? L"连接配置无法读取，请重试。" :
                    status == L"invalid" ? L"服务器返回的登录数据无效。" : L"暂时无法连接服务器，请重试。");
                LoginMessage().Visibility(Visibility::Visible);
                Password().Focus(FocusState::Programmatic);
                co_return;
            }
            m_desktopBound = bound;
            m_nextDesktopCheck = std::chrono::steady_clock::now() + std::chrono::seconds{20};
            m_desktopSource = std::move(source);
            if (m_newDeployment)
                local = bound;
        }
        Password().Password(L"");
        EnterWorkbench(account, local);
        if (scopeDenied)
            RenderState(L"群授权不可用，采集未启用。");
    }

    void MainWindow::EnterWorkbench(hstring const& account, bool local)
    {
        bool const serverAuthorization = m_newDeployment ? (m_desktopBound && HasCaptureSetup()) :
            GetEnvironmentVariableW(L"SIXCOUNT_ROBOT_SERVER_URL", nullptr, 0) != 0 ||
            GetEnvironmentVariableW(L"SIXCOUNT_ROBOT_DEVICE_TOKEN", nullptr, 0) != 0;
        if (serverAuthorization)
            m_queueAuditSource = std::make_shared<preview::LocalWechat>(L"robot_server.py");
        if (local)
        {
            m_session.emplace(true, serverAuthorization);
            m_localWechat = std::make_shared<preview::LocalWechat>();
            if (serverAuthorization)
            {
                m_authorizationSource = std::make_shared<preview::LocalWechat>(L"robot_server.py");
                m_authorizationJournal = std::make_shared<preview::LocalWechat>(L"robot_server.py");
                m_uploadSource = std::make_shared<preview::LocalWechat>(L"robot_server.py");
                m_replyEnabled = m_newDeployment ? m_setupProfile.GetNamedBoolean(L"replies", false) : RobotRepliesConfigured();
                m_authorizationLabel = L"等待授权同步";
            }
        }
        else if (m_newDeployment)
        {
            m_session.emplace(true, serverAuthorization);
        }
        else
        {
            m_session.emplace();
        }
        CurrentAccount().Text(account);
        auto const scoped = !m_newDeployment || m_desktopBound;
        for (auto const& item : {AccountsNav(), GroupsNav(), LabNav(), HistoryNav(), NumberBoardNav(), CombinationsNav(), RecipientsNav()})
            item.Visibility(scoped ? Visibility::Visible : Visibility::Collapsed);
        CaptureSetupButton().Visibility(m_newDeployment && m_desktopSource ? Visibility::Visible : Visibility::Collapsed);
        SharedServerPanel().Visibility(m_desktopSource && scoped ? Visibility::Visible : Visibility::Collapsed);
        PortableUpdateButton().Visibility(m_desktopSource && scoped ? Visibility::Visible : Visibility::Collapsed);
        LedgerPortalButton().Visibility(m_desktopSource && scoped ? Visibility::Visible : Visibility::Collapsed);
        QueueAuditButton().Visibility(m_queueAuditSource ? Visibility::Visible : Visibility::Collapsed);
        QueueAuditButton().IsEnabled(true);
        ClientMode().Text(m_replyEnabled ? L"本机微信 · 自动回复" : local ? L"本机微信" :
            m_newDeployment ? L"服务器账号" : L"本机演示");
        ConnectionButton().Visibility(m_newDeployment && !local ? Visibility::Collapsed : Visibility::Visible);
        ListeningButton().Visibility(m_newDeployment && !local ? Visibility::Collapsed : Visibility::Visible);
        LabDay().Text(LocalDate());
        HistoryDay().Text(LabDay().Text());
        NumberBoardDay().Text(LabDay().Text());
        ComboDay().Text(LabDay().Text());
        CashDay().Text(LabDay().Text());
        DetectionSummary().Text(local ? L"正在检测已登录的微信。" :
            m_newDeployment ? L"本次登录未连接本机微信。" : L"已载入 2 个演示微信账号。");
        GroupNotice().Text(m_authorizationSource ? L"等待同步服务器群授权。" :
            local ? L"群设置在本次登录内有效。" :
            m_newDeployment ? L"连接本机微信后可查看已授权的群。" : L"演示设置在本次登录内有效。");
        UpdateGroupChoices();
        DirectionFilter().SelectedIndex(0);
        RenderState(local ? L"正在检测本机微信。" :
            m_newDeployment ? L"采集未启用。" : L"已载入两个测试群的演示记录。");
        RenderLog();
        LoginView().Visibility(Visibility::Collapsed);
        Workbench().Visibility(Visibility::Visible);
        Navigate(local ? Page::Accounts : Page::Runtime);
        m_periodTimer.Start();
        if (local)
        {
            RefreshLocalWechat();
            AccountsNav().Focus(FocusState::Programmatic);
        }
        else
        {
            WorkbenchNav().Focus(FocusState::Programmatic);
        }
    }

    fire_and_forget MainWindow::Logout(IInspectable const&, RoutedEventArgs const&)
    {
        if (m_sharedBusy)
            co_return;
        auto desktop = std::exchange(m_desktopSource, nullptr);
        m_desktopBound = false;
        if (m_newDeployment)
            LoginHint().Visibility(Visibility::Collapsed);
        SharedServerPanel().IsExpanded(false);
        SharedServerPanel().Visibility(Visibility::Collapsed);
        SharedYear().Text(L"");
        SharedStatus().Text(L"");
        m_periodTimer.Stop();
        m_nextExpiry.reset();
        m_localWatches.clear();
        m_localWechat.reset();
        m_authorizationSource.reset();
        m_authorizationJournal.reset();
        m_uploadSource.reset();
        m_queueAuditSource.reset();
        m_nextUploadPoll = {};
        m_uploadVersion.clear();
        m_uploadStatus.clear();
        m_uploadPending = m_uploadRejected = 0;
        m_uploadBusy = false;
        m_replyEnabled = false;
        m_authorizationQueue = {};
        m_nextAuthorizationRestore = {};
        m_authorizationRestored = false;
        m_authorizationBusy = m_authorizationOnline = false;
        m_authorizationJournalBusy = false;
        m_authorizationLabel.clear();
        m_localBusy = m_localDiscover = m_localOffline = m_localHadWatches = false;
        m_accountRefreshBusy = false;
        RefreshAccountsButton().IsEnabled(true);
        GroupRefreshButton().IsEnabled(true);
        m_session.reset();
        m_groupPage = 0;
        GroupSearch().Text(L"");
        m_labSource.reset();
        m_labDraft.clear();
        m_labImagePaths.clear();
        SetLabAmend(std::nullopt);
        SetLabBusy(false);
        LabRegion().SelectedIndex(0);
        LabCustomer().Text(L"本机试算");
        LabInput().Text(L"");
        LabDraw().Text(L"");
        LabOutput().Foreground(Brush(Muted));
        LabOutput().Text(L"");
        LabImages().Children().Clear();
        HistoryRows().Items().Clear();
        HistoryEmpty().Visibility(Visibility::Visible);
        HistoryCustomer().Text(L"");
        HistorySearch().Text(L"");
        HistoryRegion().SelectedIndex(0);
        m_historyFilter = nullptr;
        m_historyNext = 0;
        HistoryNext().Visibility(Visibility::Collapsed);
        ClearNumberBoards();
        NumberBoardStatus().Text(L"按统计日和地区读取已入账特码。");
        ClearCombinations();
        ComboRegion().SelectedIndex(0);
        ComboStatus().Text(L"查询已入账的连码、复式和其他玩法。");
        ClearRecipients();
        CashRegion().SelectedIndex(0);
        CashSection().SelectedIndex(0);
        CashStatus().Text(L"选择统计日和地区以查看接手对账。");
        LogSearch().Text(L"");
        Logs().Items().Clear();
        DetectedAccounts().Items().Clear();
        ManagedGroups().Items().Clear();
        m_groupIndicators.clear();
        Account().Text(L"");
        Password().Password(L"");
        LoginMessage().Visibility(Visibility::Collapsed);
        Workbench().Visibility(Visibility::Collapsed);
        LoginView().Visibility(Visibility::Visible);
        Account().Focus(FocusState::Programmatic);
        if (desktop)
        {
            co_await resume_background();
            try
            {
                JsonObject request;
                request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"logout"));
                desktop->Request(request);
            }
            catch (...) {}
        }
    }

    fire_and_forget MainWindow::CheckDesktopSession()
    {
        auto const now = std::chrono::steady_clock::now();
        if (!m_newDeployment || !m_desktopSource || m_setupBusy || m_sharedBusy || now < m_nextDesktopCheck)
            co_return;
        m_nextDesktopCheck = now + std::chrono::seconds{20};
        auto lifetime = get_strong();
        auto source = m_desktopSource;
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"profile"));
        winrt::apartment_context ui;
        co_await resume_background();
        bool denied = false;
        try { denied = source->Request(request).GetNamedString(L"status") == L"denied"; }
        catch (...) {}
        co_await ui;
        if (denied && source == m_desktopSource)
        {
            if (m_sharedBusy || m_setupBusy)
            {
                m_nextDesktopCheck = {};
                co_return;
            }
            auto const notice = m_desktopBound ? L"采集登录授权已失效，请重新登录或联系管理员。" :
                L"机器人登录授权已到期或停用，请联系管理员。";
            Logout(nullptr, nullptr);
            LoginMessage().Text(notice);
            LoginMessage().Visibility(Visibility::Visible);
        }
    }

    void MainWindow::ShowAll(IInspectable const&, RoutedEventArgs const&)
    {
        Navigate(Page::Runtime);
    }

    void MainWindow::ShowAccounts(IInspectable const&, RoutedEventArgs const&)
    {
        Navigate(Page::Accounts);
    }

    void MainWindow::ShowGroups(IInspectable const&, RoutedEventArgs const&)
    {
        Navigate(Page::Groups);
    }

    void MainWindow::ShowLab(IInspectable const&, RoutedEventArgs const&)
    {
        Navigate(Page::Lab);
        LabInput().Focus(FocusState::Programmatic);
    }

    void MainWindow::ShowHistory(IInspectable const&, RoutedEventArgs const&)
    {
        Navigate(Page::History);
        QueryHistory(nullptr, nullptr);
    }

    void MainWindow::ShowNumberBoards(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_boardData)
        {
            NumberBoardDay().Text(LabDay().Text());
            NumberBoardRegion().SelectedIndex(LabRegion().SelectedIndex());
        }
        Navigate(Page::NumberBoards);
        QueryNumberBoards(nullptr, nullptr);
    }

    void MainWindow::QueryNumberBoards(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_session || m_labBusy)
            return;
        auto const selected = NumberBoardCustomer().SelectedItem();
        auto const customer = selected ? unbox_value<hstring>(selected) : LabCustomer().Text();
        auto const regionIndex = std::max(0, NumberBoardRegion().SelectedIndex());
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"number_boards"));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(NumberBoardDay().Text()));
        request.SetNamedValue(L"region", JsonValue::CreateStringValue(RegionKeys[regionIndex]));
        request.SetNamedValue(L"customer", JsonValue::CreateStringValue(customer));
        RunLedgerPage(request);
    }

    void MainWindow::ChangeBoardCustomer(IInspectable const&, SelectionChangedEventArgs const&)
    {
        if (m_session && !m_settingBoardCustomer && m_page == Page::NumberBoards)
            QueryNumberBoards(nullptr, nullptr);
    }

    void MainWindow::ChangeBoardRisk(IInspectable const&, SelectionChangedEventArgs const&)
    {
        if (m_boardData)
            RenderBoardRisk();
    }

    void MainWindow::ShowCombinations(IInspectable const&, RoutedEventArgs const&)
    {
        if (!ComboCustomer().Items().Size())
        {
            ComboDay().Text(LabDay().Text());
            ComboRegion().SelectedIndex(LabRegion().SelectedIndex());
        }
        Navigate(Page::Combinations);
        RequestCombinations(0);
    }

    void MainWindow::QueryCombinations(IInspectable const&, RoutedEventArgs const&)
    {
        RequestCombinations(0);
    }

    void MainWindow::TurnCombinationPage(IInspectable const& sender, RoutedEventArgs const&)
    {
        auto const offset = sender == ComboPrevious() ? m_comboPrevious : m_comboNext;
        if (offset >= 0)
            RequestCombinations(offset);
    }

    void MainWindow::ChangeComboDate(IInspectable const&, TextChangedEventArgs const&)
    {
        if (!m_session || m_page != Page::Combinations)
            return;
        m_comboPrevious = m_comboNext = -1;
        ComboPrevious().Visibility(Visibility::Collapsed);
        ComboNext().Visibility(Visibility::Collapsed);
    }

    void MainWindow::ChangeComboFilter(IInspectable const&, SelectionChangedEventArgs const&)
    {
        if (m_settingComboFilters || m_page != Page::Combinations || !m_session)
            return;
        Root().DispatcherQueue().TryEnqueue([weak = get_weak()]
        {
            // Finish the selection event before changing the popup's enabled state or items.
            if (auto window = weak.get(); window && window->m_page == Page::Combinations)
                window->RequestCombinations(0);
        });
    }

    void MainWindow::RequestCombinations(int offset)
    {
        if (!m_session || m_labBusy)
            return;
        auto const customer = ComboCustomer().SelectedIndex() > 0 ? unbox_value<hstring>(ComboCustomer().SelectedItem()) : hstring{};
        auto const playIndex = ComboPlay().SelectedIndex();
        auto const play = playIndex > 0 ? m_comboPlayKeys.at(playIndex) : hstring{};
        auto const regionIndex = std::clamp(ComboRegion().SelectedIndex(), 0, 2);
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"combinations"));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(ComboDay().Text()));
        request.SetNamedValue(L"region", JsonValue::CreateStringValue(RegionKeys[regionIndex]));
        request.SetNamedValue(L"customer", JsonValue::CreateStringValue(customer));
        request.SetNamedValue(L"play", JsonValue::CreateStringValue(play));
        request.SetNamedValue(L"offset", JsonValue::CreateNumberValue(offset));
        RunLedgerPage(request);
    }

    void MainWindow::ClearCombinations()
    {
        m_settingComboFilters = true;
        ComboCustomer().Items().Clear();
        ComboPlay().Items().Clear();
        m_comboPlayKeys.clear();
        m_settingComboFilters = false;
        ComboCustomer().IsEnabled(false);
        ComboPlay().IsEnabled(false);
        ComboRows().Items().Clear();
        ComboEmpty().Visibility(Visibility::Collapsed);
        ComboSummary().Text(L"");
        ComboCount().Text(L"");
        m_comboPrevious = m_comboNext = -1;
        ComboPrevious().Visibility(Visibility::Collapsed);
        ComboNext().Visibility(Visibility::Collapsed);
    }

    void MainWindow::ApplyCombinations(JsonObject const& board)
    {
        auto const customer = board.GetNamedString(L"customer");
        auto const play = board.GetNamedString(L"play");
        auto const settled = board.GetNamedBoolean(L"settled");
        auto const showFilter = [](ComboBox const& filter, std::vector<hstring> const& captions, int selected)
        {
            auto items = filter.Items();
            bool const unchanged = items.Size() == captions.size() && std::equal(items.begin(), items.end(), captions.begin(),
                [](auto const& item, hstring const& caption) { return unbox_value<hstring>(item) == caption; });
            if (!unchanged)
            {
                items.Clear();
                for (auto const& caption : captions)
                    items.Append(box_value(caption));
            }
            if (filter.SelectedIndex() != selected)
                filter.SelectedIndex(selected);
            filter.IsEnabled(captions.size() > 1);
        };
        std::vector<hstring> customers{L"全部客户"};
        int customerIndex = 0;
        for (auto const& item : board.GetNamedArray(L"customers"))
        {
            auto const name = item.GetString();
            if (name == customer)
                customerIndex = static_cast<int>(customers.size());
            customers.push_back(name);
        }
        std::vector<hstring> plays{L"全部玩法"};
        m_comboPlayKeys.assign(1, hstring{});
        int playIndex = 0;
        for (auto const& item : board.GetNamedArray(L"plays"))
        {
            auto const entry = item.GetObject();
            auto const key = entry.GetNamedString(L"id");
            if (key == play)
                playIndex = static_cast<int>(plays.size());
            m_comboPlayKeys.push_back(key);
            plays.push_back(entry.GetNamedString(L"name"));
        }
        m_settingComboFilters = true;
        showFilter(ComboCustomer(), customers, customerIndex);
        showFilter(ComboPlay(), plays, playIndex);
        m_settingComboFilters = false;

        auto summary = L"本金 " + board.GetNamedString(L"bet");
        auto status = board.GetNamedString(L"day") + L" · " + board.GetNamedString(L"region");
        if (settled)
        {
            summary = summary + L" · 中奖派彩 " + board.GetNamedString(L"payout") + L" · 庄家盈亏 " + board.GetNamedString(L"net");
            auto numbers = board.GetNamedArray(L"numbers");
            status = status + L" · 开奖";
            for (uint32_t index = 0; index < numbers.Size(); ++index)
                status = status + (index == 6 ? L" + " : L" ") + NumberLabel(static_cast<int>(numbers.GetAt(index).GetNumber()));
            status = status + L" · 组合盈亏未扣返水";
        }
        else
        {
            status = status + L" · 待录入试算开奖";
        }
        ComboSummary().Text(summary);
        ComboStatus().Text(status);

        auto items = ComboRows().Items();
        items.Clear();
        for (auto const& value : board.GetNamedArray(L"rows"))
        {
            auto entry = value.GetObject();
            auto const objects = entry.GetNamedString(L"objects");
            auto const hit = entry.GetNamedBoolean(L"hit");
            auto row = Columns(CombinationWidths);
            AddCell(row, Text(entry.GetNamedString(L"play")), 0);
            auto selection = Text(objects);
            ToolTipService::SetToolTip(selection, box_value(objects));
            AddCell(row, selection, 1);
            AddCell(row, Text(entry.GetNamedString(L"bet")), 2);
            AddCell(row, Text(settled ? entry.GetNamedString(L"payout") : hstring{L"—"}), 3);
            AddCell(row, Text(settled ? (hit ? L"中奖" : L"未中") : L"待开奖", 13, settled && hit ? Green : Muted), 4);
            items.Append(RowDivider(row, 36.));
        }
        auto const count = static_cast<int>(board.GetNamedNumber(L"count"));
        ComboEmpty().Visibility(count ? Visibility::Collapsed : Visibility::Visible);
        if (count)
            ComboRows().ScrollIntoView(items.GetAt(0));
        ComboCount().Text(count ? L"第 " + to_hstring(static_cast<int>(board.GetNamedNumber(L"first"))) + L"–" +
            to_hstring(static_cast<int>(board.GetNamedNumber(L"last"))) + L" 组 · 共 " + to_hstring(count) + L" 组" : hstring{L"共 0 组"});
        m_comboPrevious = static_cast<int>(board.GetNamedNumber(L"previous"));
        m_comboNext = static_cast<int>(board.GetNamedNumber(L"next"));
        bool const paged = m_comboPrevious >= 0 || m_comboNext >= 0;
        ComboPrevious().Visibility(paged ? Visibility::Visible : Visibility::Collapsed);
        ComboNext().Visibility(paged ? Visibility::Visible : Visibility::Collapsed);
        ComboPrevious().IsEnabled(m_comboPrevious >= 0);
        ComboNext().IsEnabled(m_comboNext >= 0);
    }

    void MainWindow::ShowRecipients(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_cashBoard)
        {
            CashDay().Text(LabDay().Text());
            CashRegion().SelectedIndex(LabRegion().SelectedIndex());
        }
        Navigate(Page::Recipients);
        QueryRecipients(nullptr, nullptr);
    }

    void MainWindow::QueryRecipients(IInspectable const&, RoutedEventArgs const&)
    {
        m_cashFeedback.clear();
        RequestRecipients();
    }

    void MainWindow::ChangeCashDay(IInspectable const&, TextChangedEventArgs const&)
    {
        if (m_session && m_page == Page::Recipients)
            UpdateCashActions();
    }

    void MainWindow::ChangeCashFilter(IInspectable const&, SelectionChangedEventArgs const&)
    {
        if (m_updatingCashFilters || !m_session || m_page != Page::Recipients)
            return;
        UpdateCashActions();
        Root().DispatcherQueue().TryEnqueue([weak = get_weak()]
        {
            if (auto window = weak.get(); window && window->m_page == Page::Recipients)
                window->QueryRecipients(nullptr, nullptr);
        });
    }

    void MainWindow::TurnCashPage(IInspectable const& sender, RoutedEventArgs const&)
    {
        if (!m_cashBoard)
            return;
        auto const page = static_cast<int>(m_cashBoard.GetNamedNumber(L"page")) + (sender == CashPrevious() ? -1 : 1);
        if (page >= 0 && page < static_cast<int>(m_cashBoard.GetNamedNumber(L"pages")))
            RequestRecipients(page);
    }

    void MainWindow::RequestRecipients(int page)
    {
        if (!m_session || m_labBusy)
            return;
        auto const day = CashDay().Text();
        hstring const region{RegionKeys[std::clamp(CashRegion().SelectedIndex(), 0, 2)]};
        hstring recipient;
        if (m_cashBoard && day == m_cashBoard.GetNamedString(L"day") && region == m_cashBoard.GetNamedString(L"region"))
        {
            if (auto const selection = CashRecipient().SelectedItem())
                recipient = unbox_value<hstring>(selection);
        }
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"recipient_board"));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(day));
        request.SetNamedValue(L"region", JsonValue::CreateStringValue(region));
        request.SetNamedValue(L"recipient", JsonValue::CreateStringValue(recipient));
        request.SetNamedValue(L"section", JsonValue::CreateStringValue(CashSection().SelectedIndex() == 1 ? L"transfers" : L"cash"));
        request.SetNamedValue(L"page", JsonValue::CreateNumberValue(page));
        RunLedgerPage(request);
    }

    void MainWindow::ClearRecipients()
    {
        m_cashBoard = nullptr;
        m_cashFeedback.clear();
        m_updatingCashFilters = true;
        CashRecipient().Items().Clear();
        m_updatingCashFilters = false;
        CashRecipient().IsEnabled(false);
        CashRows().Items().Clear();
        CashSummary().Text(L"");
        CashPaidSummary().Text(L"");
        CashCount().Text(L"");
        CashEmpty().Visibility(Visibility::Collapsed);
        CashPrevious().Visibility(Visibility::Collapsed);
        CashNext().Visibility(Visibility::Collapsed);
        UpdateCashActions();
    }

    void MainWindow::UpdateCashActions()
    {
        auto const selection = CashRecipient().SelectedItem();
        auto const sameResult = m_cashBoard && selection &&
            m_cashBoard.GetNamedString(L"recipient") == unbox_value<hstring>(selection) &&
            m_cashBoard.GetNamedString(L"day") == CashDay().Text() &&
            m_cashBoard.GetNamedString(L"region") == RegionKeys[std::clamp(CashRegion().SelectedIndex(), 0, 2)] &&
            m_cashBoard.GetNamedString(L"section") == (CashSection().SelectedIndex() == 1 ? L"transfers" : L"cash");
        bool const ready = m_session.has_value() && !m_labBusy && sameResult;
        CashAdd().IsEnabled(ready);
        CashRows().IsEnabled(ready);
        CashPrevious().IsEnabled(ready && m_cashBoard.GetNamedNumber(L"page") > 0);
        CashNext().IsEnabled(ready && m_cashBoard.GetNamedNumber(L"page") + 1 < m_cashBoard.GetNamedNumber(L"pages"));
    }

    void MainWindow::ApplyRecipientBoard(JsonObject const& board)
    {
        m_cashBoard = board;
        auto const recipient = board.GetNamedString(L"recipient");
        auto const cash = board.GetNamedString(L"section") == L"cash";
        auto options = CashRecipient().Items();
        auto const names = board.GetNamedArray(L"recipients");
        bool const sameOptions = options.Size() == names.Size() && std::equal(options.begin(), options.end(), names.begin(),
            [](auto const& option, auto const& name) { return unbox_value<hstring>(option) == name.GetString(); });
        m_updatingCashFilters = true;
        if (!sameOptions)
        {
            options.Clear();
            for (auto const& name : names)
                options.Append(box_value(name.GetString()));
        }
        int chosen = -1;
        for (uint32_t index = 0; index < names.Size(); ++index)
            if (names.GetAt(index).GetString() == recipient)
                chosen = static_cast<int>(index);
        if (CashRecipient().SelectedIndex() != chosen)
            CashRecipient().SelectedIndex(chosen);
        m_updatingCashFilters = false;
        CashRecipient().IsEnabled(options.Size() > 1);

        auto const scope = board.GetNamedString(L"day") + L" · " + board.GetNamedString(L"region_name");
        auto const numbers = board.GetNamedArray(L"numbers");
        CashStatus().Text(m_cashFeedback.empty() ? scope + (numbers.Size() ? L" · 已开奖" : L" · 待开奖") : scope + L" · " + m_cashFeedback);
        if (recipient.empty())
        {
            CashSummary().Text(L"暂无接手人");
            CashPaidSummary().Text(L"");
        }
        else
        {
            auto const totals = board.GetNamedObject(L"totals");
            auto const payout = numbers.Size() ? totals.GetNamedString(L"payout") : hstring{L"待开奖"};
            CashSummary().Text(L"飞出本金 " + totals.GetNamedString(L"principal") + L" · 预计返水 " +
                totals.GetNamedString(L"estimated_rebate") + L" · 派彩 " + payout + L" · " + board.GetNamedString(L"settlement"));
            CashPaidSummary().Text(L"已收 " + totals.GetNamedString(L"received") + L" · 已付 " + totals.GetNamedString(L"paid") +
                L" · 净收 " + totals.GetNamedString(L"cash_net") + L" · " + board.GetNamedString(L"outstanding"));
        }
        auto items = CashRows().Items();
        items.Clear();
        for (auto const& value : board.GetNamedArray(L"rows"))
        {
            auto const entry = value.GetObject();
            auto const id = static_cast<int>(entry.GetNamedNumber(L"id"));
            auto const canceled = entry.GetNamedBoolean(L"voided");
            auto row = Columns(CashWidths);
            AddCell(row, Text(L"#" + to_hstring(id)), 0, 7.);
            AddCell(row, Text(entry.GetNamedString(L"kind")), 1, 7.);
            AddCell(row, Text(entry.GetNamedString(L"amount")), 2, 7.);
            auto note = Text(entry.GetNamedString(L"details"));
            note.TextWrapping(TextWrapping::Wrap);
            AddCell(row, note, 3, 7.);
            AddCell(row, Text(canceled ? L"已撤销" : L"已登记", 13, canceled ? Amber : Green), 4, 7.);
            if (cash && !canceled)
            {
                Button undo;
                undo.Style(ViewStyle(L"SoftButton"));
                undo.Content(box_value(L"撤销"));
                AutomationProperties::SetName(undo, L"撤销往来 #" + to_hstring(id));
                undo.Click([weak = get_weak(), board, id](IInspectable const&, RoutedEventArgs const&)
                {
                    if (auto window = weak.get(); window && window->m_cashBoard == board && window->CashAdd().IsEnabled())
                        window->EditRecipientCash(board, id);
                });
                AddCell(row, undo, 5, 4.);
            }
            items.Append(RowDivider(row, 42.));
        }
        auto const count = static_cast<int>(board.GetNamedNumber(L"count"));
        auto const page = static_cast<int>(board.GetNamedNumber(L"page"));
        auto const pages = static_cast<int>(board.GetNamedNumber(L"pages"));
        CashCount().Text(L"共 " + to_hstring(count) + L" 条" + (pages > 1 ? L" · 第 " + to_hstring(page + 1) + L" / " + to_hstring(pages) + L" 页" : hstring{}));
        CashEmpty().Text(recipient.empty() ? L"当前统计日和地区暂无接手人。" : cash ? L"暂无实际收付款记录。" : L"暂无飞单明细。");
        CashEmpty().Visibility(count ? Visibility::Collapsed : Visibility::Visible);
        CashPrevious().Visibility(pages > 1 ? Visibility::Visible : Visibility::Collapsed);
        CashNext().Visibility(pages > 1 ? Visibility::Visible : Visibility::Collapsed);
        if (count)
            CashRows().ScrollIntoView(items.GetAt(0));
        UpdateCashActions();
    }

    void MainWindow::AddRecipientCash(IInspectable const&, RoutedEventArgs const&)
    {
        if (m_cashBoard && CashAdd().IsEnabled())
            EditRecipientCash(m_cashBoard, 0);
    }

    fire_and_forget MainWindow::EditRecipientCash(JsonObject board, int recordId)
    {
        auto lifetime = get_strong();
        auto const source = m_labSource;
        auto const day = board.GetNamedString(L"day");
        auto const region = board.GetNamedString(L"region");
        auto const recipient = board.GetNamedString(L"recipient");
        bool const revoke = recordId != 0;
        hstring amount, note, error, token, lastAmount, lastNote;
        int direction = 0;
        int lastDirection = -1;
        while (m_session && source == m_labSource && m_page == Page::Recipients)
        {
            ContentDialog dialog;
            StyleDialog(dialog, revoke ? L"撤销往来 #" + to_hstring(recordId) : hstring{L"登记实际收付款"}, L"\uE8A1",
                recipient + L" · " + board.GetNamedString(L"region_name") + L" · " + day);
            dialog.PrimaryButtonText(revoke ? L"确认撤销" : L"确认登记");
            dialog.CloseButtonText(L"返回");
            StackPanel content;
            content.MinWidth(386.);
            content.Spacing(8.);
            ComboBox movement;
            TextBox value;
            if (!revoke)
            {
                auto fields = Columns({0., 0.});
                fields.ColumnSpacing(8.);
                movement.Style(ViewStyle(L"SoftCombo"));
                movement.Header(box_value(L"实际方向"));
                movement.HorizontalAlignment(HorizontalAlignment::Stretch);
                movement.Items().Append(box_value(L"从接手人收款"));
                movement.Items().Append(box_value(L"向接手人付款"));
                movement.SelectedIndex(direction);
                AutomationProperties::SetName(movement, L"实际收付方向");
                fields.Children().Append(movement);
                value.Style(ViewStyle(L"SoftTextBox"));
                value.Header(box_value(L"金额"));
                value.MaxLength(37);
                value.Text(amount);
                AutomationProperties::SetName(value, L"实际收付金额");
                Grid::SetColumn(value, 1);
                fields.Children().Append(value);
                content.Children().Append(fields);
            }
            TextBox explanation;
            explanation.Style(ViewStyle(L"SoftTextBox"));
            explanation.Header(box_value(revoke ? L"撤销原因" : L"往来说明"));
            explanation.MaxLength(240);
            explanation.Text(note);
            AutomationProperties::SetName(explanation, revoke ? L"往来撤销原因" : L"实际往来说明");
            content.Children().Append(explanation);
            auto hint = Text(revoke ? L"撤销后重新计算实际收付款，原登记记录会保留。" :
                L"请填写已经实际发生的收款或付款。", 13, Muted);
            hint.TextWrapping(TextWrapping::Wrap);
            content.Children().Append(hint);
            if (!error.empty())
            {
                auto status = Text(error, 13, Amber);
                status.TextWrapping(TextWrapping::Wrap);
                content.Children().Append(status);
            }
            dialog.Content(content);
            if (co_await dialog.ShowAsync() != ContentDialogResult::Primary || !m_session || source != m_labSource)
                co_return;
            note = explanation.Text();
            auto request = TrialTransferRequest(revoke ? L"cash_void" : L"cash_record", day, recordId, region);
            request.SetNamedValue(L"recipient", JsonValue::CreateStringValue(recipient));
            if (revoke)
            {
                request.SetNamedValue(L"reason", JsonValue::CreateStringValue(note));
            }
            else
            {
                amount = value.Text();
                direction = movement.SelectedIndex();
                if (token.empty() || direction != lastDirection || note != lastNote || amount != lastAmount)
                {
                    GUID id{};
                    check_hresult(CoCreateGuid(&id));
                    token = to_hstring(guid{id});
                    lastDirection = direction;
                    lastNote = note;
                    lastAmount = amount;
                }
                request.SetNamedValue(L"direction", JsonValue::CreateStringValue(direction == 1 ? L"paid" : L"received"));
                request.SetNamedValue(L"note", JsonValue::CreateStringValue(note));
                request.SetNamedValue(L"amount", JsonValue::CreateStringValue(amount));
                request.SetNamedValue(L"request_id", JsonValue::CreateStringValue(token));
            }
            CashStatus().Text(revoke ? L"正在撤销往来…" : L"正在记录实际收付款…");
            auto const result = co_await RequestTrialLedger(request);
            if (!m_session || source != m_labSource || m_page != Page::Recipients)
                co_return;
            error = result.GetNamedString(L"error", L"");
            if (error.empty())
            {
                m_cashFeedback = result.GetNamedString(L"text");
                m_updatingCashFilters = true;
                CashSection().SelectedIndex(0);
                m_updatingCashFilters = false;
                RequestRecipients();
                co_return;
            }
            CashStatus().Text(error);
        }
    }

    void MainWindow::ClearNumberBoards()
    {
        m_boardData = nullptr;
        SingleNumberGrid().Children().Clear();
        GlobalNumberGrid().Children().Clear();
        BoardRiskRows().Items().Clear();
        BoardRiskSummary().Text(L"");
        SingleNumberTotal().Text(L"");
        GlobalNumberTotal().Text(L"");
        m_settingBoardCustomer = true;
        NumberBoardCustomer().Items().Clear();
        m_settingBoardCustomer = false;
        NumberBoardCustomer().IsEnabled(false);
    }

    void MainWindow::ApplyNumberBoards(JsonObject const& board)
    {
        m_boardData = board;
        auto const selected = board.GetNamedString(L"selected");
        auto const labels = board.GetNamedArray(L"labels");
        auto const single = board.GetNamedObject(L"customer");
        auto const global = board.GetNamedObject(L"global");
        auto customer = NumberBoardCustomer();
        m_settingBoardCustomer = true;
        customer.Items().Clear();
        for (auto const& item : board.GetNamedArray(L"customers"))
        {
            auto const value = box_value(item.GetString());
            customer.Items().Append(value);
            if (item.GetString() == selected)
                customer.SelectedItem(value);
        }
        m_settingBoardCustomer = false;
        customer.IsEnabled(customer.Items().Size() > 0);

        auto const customerSummary = selected.empty() ? hstring{L"暂无客户"} : selected + L" · 合计 " + single.GetNamedString(L"total");
        SingleNumberTotal().Text(customerSummary);
        ToolTipService::SetToolTip(SingleNumberTotal(), box_value(customerSummary));
        GlobalNumberTotal().Text(L"合计 " + global.GetNamedString(L"total"));
        FillNumberGrid(SingleNumberGrid(), single.GetNamedArray(L"numbers"), labels);
        FillNumberGrid(GlobalNumberGrid(), global.GetNamedArray(L"numbers"), labels);
        NumberBoardStatus().Text(board.GetNamedString(L"day") + L" · " + board.GetNamedString(L"region") +
                                 (selected.empty() ? L" · 暂无试算记录" : L" · 仅统计已入账特码"));
        RenderBoardRisk();
    }

    void MainWindow::RenderBoardRisk()
    {
        auto const scope = m_boardData.GetNamedObject(BoardRiskScope().SelectedIndex() == 1 ? L"customer" : L"global");
        auto const rows = scope.GetNamedArray(L"numbers");
        auto const labels = m_boardData.GetNamedArray(L"labels");
        auto const sort = BoardRiskSort().SelectedIndex();
        JsonArray ranking{nullptr};
        if (sort == 1 || sort == 2)
            ranking = scope.GetNamedArray(sort == 1 ? L"risk_ascending" : L"risk_descending");

        auto items = BoardRiskRows().Items();
        items.Clear();
        for (uint32_t position = 0; position < rows.Size(); ++position)
        {
            auto const index = ranking ? static_cast<uint32_t>(ranking.GetAt(position).GetNumber()) - 1 : position;
            auto const data = rows.GetAt(index).GetObject();
            auto const label = labels.GetAt(index).GetObject();
            auto const wave = label.GetNamedString(L"wave");
            auto const net = data.GetNamedString(L"net");
            auto const negative = std::wstring_view{net}.starts_with(L'-');
            auto const positive = !negative && net != L"0";
            auto row = Columns(BoardRiskWidths);
            AddCell(row, Text(NumberLabel(static_cast<int>(data.GetNamedNumber(L"number"))), 13, WaveColor(wave)), 0);
            AddCell(row, Text(label.GetNamedString(L"zodiac"), 13), 1);
            AddCell(row, Text(wave + L"波", 13, WaveColor(wave)), 2);
            AddCell(row, Text(data.GetNamedString(L"amount"), 13), 3);
            AddCell(row, Text(data.GetNamedString(L"payout"), 13), 4);
            AddCell(row, Text(positive ? L"+" + net : net, 13, positive ? Green : negative ? 0xA5243C : Muted), 5);
            items.Append(RowDivider(row, 31.));
        }
        auto const profit = static_cast<int>(scope.GetNamedNumber(L"profit"));
        auto const loss = static_cast<int>(scope.GetNamedNumber(L"loss"));
        BoardRiskSummary().Text(L"盈 " + to_hstring(profit) + L" · 亏 " + to_hstring(loss) +
                               L" · 持平 " + to_hstring(static_cast<int>(rows.Size()) - profit - loss));
    }

    JsonObject MainWindow::HistoryRequest(hstring const& operation)
    {
        auto const regionIndex = HistoryRegion().SelectedIndex();
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(operation));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(HistoryDay().Text()));
        request.SetNamedValue(L"region", JsonValue::CreateStringValue(regionIndex > 0 ? RegionKeys[regionIndex - 1] : L""));
        request.SetNamedValue(L"customer", JsonValue::CreateStringValue(HistoryCustomer().Text()));
        request.SetNamedValue(L"query", JsonValue::CreateStringValue(HistorySearch().Text()));
        return request;
    }

    void MainWindow::QueryHistory(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_labBusy)
            RunLedgerPage(HistoryRequest(L"history"));
    }

    void MainWindow::ExportHistory(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_labBusy)
            RunLedgerPage(HistoryRequest(L"history_export"));
    }

    void MainWindow::MoreHistory(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_historyFilter || !m_historyNext)
            return;
        auto query = JsonObject::Parse(m_historyFilter.Stringify());
        query.SetNamedValue(L"before", JsonValue::CreateNumberValue(m_historyNext));
        RunLedgerPage(query);
    }

    void MainWindow::SetLabAmend(std::optional<DraftRevision> order)
    {
        m_labEditing = order;
        InvalidateLabDraft();
        if (!order && m_labEntryBeforeAmend)
        {
            auto previous = std::move(*m_labEntryBeforeAmend);
            m_labEntryBeforeAmend.reset();
            if (m_session)
            {
                LabRegion().SelectedIndex(previous.region);
                LabInput().Text(previous.raw);
                LabCustomer().Text(previous.customer);
                LabDay().Text(previous.day);
            }
        }
        LabMode().Text(order ? L"正在修改订单 #" + to_hstring(order->id) : hstring{});
        LabMode().Visibility(order ? Visibility::Visible : Visibility::Collapsed);
        LabCommit().Content(box_value(order ? L"确认改单" : L"记入试算"));
        CancelLabAmend().Visibility(order ? Visibility::Visible : Visibility::Collapsed);
        LabDay().IsEnabled(!m_labBusy && !order);
        LabCustomer().IsEnabled(!m_labBusy && !order);
        LabRegion().IsEnabled(!m_labBusy && !order);
    }

    void MainWindow::CancelAmend(IInspectable const&, RoutedEventArgs const&)
    {
        SetLabAmend(std::nullopt);
        LabOutput().Text(L"已退出改单，可继续处理原来的草稿。");
        LabInput().Focus(FocusState::Programmatic);
    }

    fire_and_forget MainWindow::RunLedgerPage(JsonObject request)
    {
        if (!m_session || m_labBusy)
            co_return;
        if (!m_labSource)
            m_labSource = std::make_shared<preview::LocalWechat>(L"local_workbench.py");
        auto lifetime = get_strong();
        auto source = m_labSource;
        auto const operation = request.GetNamedString(L"op");
        bool const board = operation == L"number_boards";
        bool const combinations = operation == L"combinations";
        bool const recipientBoard = operation == L"recipient_board";
        bool const exportOriginals = operation == L"history_export";
        auto const status = recipientBoard ? CashStatus() : combinations ? ComboStatus() : board ? NumberBoardStatus() : HistoryStatus();
        winrt::apartment_context ui;
        SetLabBusy(true);
        status.Text(exportOriginals ? L"正在整理符合条件的订单原文…" : L"正在读取本机试算账本…");
        co_await resume_background();
        JsonObject reply{nullptr};
        hstring error;
        try
        {
            reply = source->Request(request);
            error = reply.GetNamedString(L"error", L"");
        }
        catch (hresult_error const& exception)
        {
            error = exception.message();
        }
        catch (...)
        {
            error = L"本机试算账本暂不可用，请重试。";
        }
        co_await ui;
        if (source != m_labSource)
            co_return;
        if (exportOriginals && error.empty())
        {
            hstring message;
            try
            {
                auto const count = static_cast<int>(reply.GetNamedNumber(L"count"));
                if (count == 0)
                {
                    message = L"当前条件下没有可导出的订单原文。";
                }
                else
                {
                    ContentDialog dialog;
                    StyleDialog(dialog, L"导出订单原文", L"\uE74E", to_hstring(count) + L" 笔 · TXT");
                    dialog.PrimaryButtonText(L"保存");
                    dialog.CloseButtonText(L"取消");
                    dialog.DefaultButton(ContentDialogButton::Primary);
                    TextBox folder;
                    folder.Style(ViewStyle(L"SoftTextBox"));
                    folder.Header(box_value(L"保存文件夹"));
                    folder.PlaceholderText(L"输入或粘贴文件夹路径");
                    AutomationProperties::SetName(folder, L"原文保存文件夹");
                    std::error_code folderError;
                    auto const initialFolder = std::filesystem::current_path(folderError);
                    if (!folderError)
                        folder.Text(hstring{initialFolder.native()});
                    dialog.Content(folder);
                    auto const selected = co_await dialog.ShowAsync();
                    message = L"已取消导出。";
                    if (selected == ContentDialogResult::Primary && source == m_labSource)
                    {
                        hstring const path{TrimAccount(folder.Text())};
                        if (path.empty())
                        {
                            message = L"请输入保存文件夹。";
                        }
                        else
                        {
                            auto const file = reply.GetNamedString(L"path");
                            auto const name = reply.GetNamedString(L"name");
                            co_await resume_background();
                            try
                            {
                                auto const saved = CopyHistoryExport(file, path, name);
                                message = L"已导出 " + to_hstring(count) + L" 笔原文 · " + saved;
                            }
                            catch (...)
                            {
                                message = L"导出原文失败，请检查文件夹是否存在且可写入。";
                            }
                            co_await ui;
                        }
                    }
                }
            }
            catch (hresult_error const&)
            {
                message = L"导出原文失败，请重试。";
            }
            if (source == m_labSource)
            {
                SetLabBusy(false);
                status.Text(message);
            }
            co_return;
        }
        SetLabBusy(false);
        if (!error.empty())
        {
            if (board)
            {
                ClearNumberBoards();
            }
            else if (combinations)
            {
                ClearCombinations();
            }
            else if (recipientBoard)
            {
                ClearRecipients();
            }
            else if (operation == L"history" && !request.HasKey(L"before"))
            {
                HistoryRows().Items().Clear();
                HistoryEmpty().Visibility(Visibility::Visible);
                HistoryNext().Visibility(Visibility::Collapsed);
                m_historyNext = 0;
                m_historyFilter = nullptr;
            }
            status.Text(error);
            co_return;
        }
        if (combinations)
        {
            ApplyCombinations(reply);
            co_return;
        }
        if (recipientBoard)
        {
            ApplyRecipientBoard(reply);
            co_return;
        }
        if (board)
        {
            ApplyNumberBoards(reply);
            co_return;
        }
        if (operation == L"order")
        {
            HistoryStatus().Text(L"已打开订单明细。");
            if (m_page == Page::History)
                PresentOrder(reply);
            co_return;
        }
        if (operation == L"void")
        {
            InvalidateLabDraft();
            HistoryStatus().Text(reply.GetNamedString(L"text"));
            QueryHistory(nullptr, nullptr);
            co_return;
        }

        auto items = HistoryRows().Items();
        if (!request.HasKey(L"before"))
        {
            m_historyFilter = request;
            items.Clear();
        }
        for (auto const& item : reply.GetNamedArray(L"orders"))
        {
            auto order = item.GetObject();
            auto const id = static_cast<int>(order.GetNamedNumber(L"id"));
            auto const day = order.GetNamedString(L"day");
            auto row = Columns(HistoryWidths);
            AddCell(row, Text(L"#" + to_hstring(id)), 0, 7.);
            AddCell(row, Text(order.GetNamedString(L"customer")), 1, 7.);
            auto regionText = Text(order.GetNamedString(L"regions"));
            ToolTipService::SetToolTip(regionText, box_value(regionText.Text()));
            AddCell(row, regionText, 2, 7.);
            std::wstring raw{order.GetNamedString(L"raw")};
            std::ranges::replace(raw, L'\r', L' ');
            std::ranges::replace(raw, L'\n', L' ');
            AddCell(row, Text(hstring{raw}), 3, 7.);
            AddCell(row, Text(order.GetNamedString(L"amount")), 4, 7.);
            bool const voided = order.GetNamedString(L"status") == L"void";
            AddCell(row, Badge(voided ? L"已撤销" : L"已记入", voided ? Amber : Green, voided ? 0xFFF0D6 : 0xDDF2E4), 5, 6.);
            Button details;
            details.Content(box_value(L"明细"));
            details.Style(ViewStyle(L"SoftButton"));
            details.VerticalAlignment(VerticalAlignment::Center);
            AutomationProperties::SetName(details, L"查看订单 #" + to_hstring(id));
            details.Click([weak = get_weak(), id, day](IInspectable const&, RoutedEventArgs const&)
            {
                if (auto window = weak.get())
                {
                    JsonObject detail;
                    detail.SetNamedValue(L"op", JsonValue::CreateStringValue(L"order"));
                    detail.SetNamedValue(L"day", JsonValue::CreateStringValue(day));
                    detail.SetNamedValue(L"id", JsonValue::CreateNumberValue(id));
                    window->RunLedgerPage(detail);
                }
            });
            AddCell(row, details, 6, 5.);
            items.Append(RowDivider(row, 44.));
        }
        m_historyNext = static_cast<int>(reply.GetNamedNumber(L"next", 0));
        HistoryNext().Visibility(m_historyNext ? Visibility::Visible : Visibility::Collapsed);
        HistoryEmpty().Visibility(items.Size() ? Visibility::Collapsed : Visibility::Visible);
        HistoryStatus().Text(request.GetNamedString(L"day") + L" · 已显示 " + to_hstring(items.Size()) + L" 笔");
        if (m_page == Page::History && !request.HasKey(L"before"))
            HistorySearch().Focus(FocusState::Programmatic);
    }

    fire_and_forget MainWindow::PresentOrder(JsonObject order)
    {
        auto lifetime = get_strong();
        auto const id = static_cast<int>(order.GetNamedNumber(L"id"));
        auto const revision = static_cast<int>(order.GetNamedNumber(L"revision"));
        auto const day = order.GetNamedString(L"day");
        auto const view = std::make_shared<OrderDetailView>();
        view->id = id;
        view->revision = revision;
        view->day = day;
        auto const dialog = view->dialog;
        StyleDialog(dialog, L"订单 #" + to_hstring(id), L"\uE8FD", order.GetNamedString(L"customer") + L" · " + day);
        if (order.GetNamedBoolean(L"editable"))
        {
            if (!m_labEditing)
                dialog.PrimaryButtonText(L"转入改单");
            dialog.SecondaryButtonText(L"撤销订单");
            dialog.SecondaryButtonStyle(ViewStyle(L"SoftButton"));
        }
        dialog.CloseButtonText(L"关闭");
        auto const body = view->body;
        body.Style(ViewStyle(L"SoftTextBox"));
        body.AcceptsReturn(true);
        body.IsReadOnly(true);
        body.TextWrapping(TextWrapping::Wrap);
        body.MinWidth(410.);
        body.MaxHeight(220.);
        AutomationProperties::SetName(body, L"订单原文与入账记录");

        StackPanel content;
        content.Spacing(7.);
        Grid summary = Columns({0., 92., 92.});
        summary.ColumnSpacing(6.);
        auto const total = Text(L"合计 " + order.GetNamedString(L"amount"), 15);
        total.FontWeight(Windows::UI::Text::FontWeight{650});
        summary.Children().Append(total);
        Button copy;
        copy.Style(ViewStyle(L"SoftButton"));
        copy.Content(box_value(L"复制原文"));
        copy.HorizontalAlignment(HorizontalAlignment::Stretch);
        bool openTransfers = false;
        auto const transfers = view->transfers;
        transfers.Style(ViewStyle(L"SoftButton"));
        transfers.Content(box_value(L"飞单登记"));
        transfers.HorizontalAlignment(HorizontalAlignment::Stretch);
        Grid::SetColumn(transfers, 1);
        transfers.Click([popup = make_weak(dialog), &openTransfers](IInspectable const&, RoutedEventArgs const&)
        {
            if (auto visible = popup.get())
            {
                openTransfers = true;
                visible.Hide();
            }
        });
        summary.Children().Append(transfers);
        Grid::SetColumn(copy, 2);
        copy.Click([original = order.GetNamedString(L"original")](IInspectable const& sender, RoutedEventArgs const&)
        {
            auto const button = sender.as<Button>();
            try
            {
                using namespace Windows::ApplicationModel::DataTransfer;
                DataPackage data;
                data.SetText(original);
                Clipboard::SetContent(data);
                button.Content(box_value(L"已复制"));
            }
            catch (hresult_error const&)
            {
                button.Content(box_value(L"重试复制"));
            }
        });
        summary.Children().Append(copy);
        content.Children().Append(summary);
        content.Children().Append(body);

        view->ShowPage(order);
        view->UpdateButtons(false);
        if (view->pages > 1)
        {
            StackPanel paging;
            paging.Orientation(Orientation::Horizontal);
            paging.HorizontalAlignment(HorizontalAlignment::Right);
            paging.Spacing(6.);
            view->counter.Foreground(Brush(Muted));
            view->counter.VerticalAlignment(VerticalAlignment::Center);
            AutomationProperties::SetLiveSetting(view->counter, Automation::Peers::AutomationLiveSetting::Polite);
            paging.Children().Append(view->counter);
            std::array const captions{L"首页", L"上一页", L"下一页", L"末页"};
            for (int index = 0; index < static_cast<int>(view->buttons.size()); ++index)
            {
                auto const button = view->buttons[index];
                button.Content(box_value(captions[index]));
                button.Style(ViewStyle(L"SoftButton"));
                button.Click([weak = get_weak(), state = std::weak_ptr<OrderDetailView>{view}, index]
                    (IInspectable const&, RoutedEventArgs const&)
                {
                    auto const window = weak.get();
                    auto const current = state.lock();
                    if (window && current)
                    {
                        auto const page = index == 0 ? 0 : index == 3 ? current->pages - 1 :
                            current->page + (index == 1 ? -1 : 1);
                        window->ReadOrderDetailPage(current, page);
                    }
                });
                paging.Children().Append(button);
            }
            content.Children().Append(paging);
            view->status.FontSize(13);
            view->status.Foreground(Brush(Muted));
            view->status.TextWrapping(TextWrapping::Wrap);
            view->status.Visibility(Visibility::Collapsed);
            AutomationProperties::SetLiveSetting(view->status, Automation::Peers::AutomationLiveSetting::Polite);
            content.Children().Append(view->status);
        }
        dialog.Content(content);
        auto const result = co_await dialog.ShowAsync();
        view->open = false;
        if (openTransfers && m_session && !m_labBusy)
        {
            ShowTrialTransfers(day, id);
            co_return;
        }
        if (result == ContentDialogResult::Primary && m_session && !m_labBusy && !m_labEditing)
        {
            m_labEntryBeforeAmend = LabEntry{LabInput().Text(), LabCustomer().Text(), LabDay().Text(), LabRegion().SelectedIndex()};
            auto const region = order.GetNamedString(L"region");
            auto const where = std::ranges::find_if(RegionKeys, [&](auto key) { return region == key; });
            LabRegion().SelectedIndex(where == RegionKeys.end() ? 0 : static_cast<int>(where - RegionKeys.begin()));
            LabDay().Text(day);
            LabCustomer().Text(order.GetNamedString(L"customer"));
            LabInput().Text(order.GetNamedString(L"raw"));
            SetLabAmend(DraftRevision{id, revision});
            LabImages().Children().Clear();
            m_labImagePaths.clear();
            LabSave().Visibility(Visibility::Collapsed);
            LabOutput().Text(L"修改原文后重新识别，核对结果再确认改单。");
            Navigate(Page::Lab);
            LabInput().Focus(FocusState::Programmatic);
        }
        if (result == ContentDialogResult::Secondary && m_session)
        {
            ContentDialog confirm;
            StyleDialog(confirm, L"撤销订单 #" + to_hstring(id), L"\uE7BA", day);
            confirm.Content(box_value(L"撤销后不再计入试算统计，原文和操作记录会保留。"));
            confirm.PrimaryButtonText(L"确认撤销");
            confirm.CloseButtonText(L"返回");
            confirm.DefaultButton(ContentDialogButton::Close);
            if (co_await confirm.ShowAsync() == ContentDialogResult::Primary && m_session)
            {
                JsonObject request;
                request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"void"));
                request.SetNamedValue(L"day", JsonValue::CreateStringValue(day));
                request.SetNamedValue(L"id", JsonValue::CreateNumberValue(id));
                request.SetNamedValue(L"revision", JsonValue::CreateNumberValue(revision));
                RunLedgerPage(request);
            }
        }
    }

    fire_and_forget MainWindow::ReadOrderDetailPage(std::shared_ptr<OrderDetailView> view, int page)
    {
        if (!view->open || !m_session || m_labBusy || !m_labSource || page < 0 || page >= view->pages || page == view->page)
            co_return;
        auto lifetime = get_strong();
        auto const source = m_labSource;
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"order"));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(view->day));
        request.SetNamedValue(L"id", JsonValue::CreateNumberValue(view->id));
        request.SetNamedValue(L"page", JsonValue::CreateNumberValue(page));
        request.SetNamedValue(L"revision", JsonValue::CreateNumberValue(view->revision));

        SetLabBusy(true);
        view->UpdateButtons(true);
        view->status.Text(L"正在读取明细…");
        view->status.Visibility(Visibility::Visible);
        winrt::apartment_context ui;
        co_await resume_background();
        JsonObject reply{nullptr};
        hstring error;
        try
        {
            reply = source->Request(request);
            error = reply.GetNamedString(L"error", L"");
        }
        catch (hresult_error const& exception)
        {
            error = exception.message();
        }
        catch (...)
        {
            error = L"本机试算账本暂不可用，请重试。";
        }
        co_await ui;
        if (source != m_labSource)
            co_return;
        SetLabBusy(false);
        if (!view->open)
            co_return;
        if (error.empty())
            view->ShowPage(reply);
        view->status.Text(error);
        view->status.Visibility(error.empty() ? Visibility::Collapsed : Visibility::Visible);
        view->UpdateButtons(false);
        view->body.Focus(FocusState::Programmatic);
    }

    Windows::Foundation::IAsyncOperation<JsonObject> MainWindow::RequestTrialLedger(JsonObject request)
    {
        JsonObject reply;
        if (!m_session || m_labBusy || !m_labSource)
        {
            reply.SetNamedValue(L"error", JsonValue::CreateStringValue(L"本机试算账本暂不可用，请重试。"));
            co_return reply;
        }
        auto lifetime = get_strong();
        auto const source = m_labSource;
        SetLabBusy(true);
        winrt::apartment_context ui;
        co_await resume_background();
        try
        {
            reply = source->Request(request);
        }
        catch (hresult_error const& error)
        {
            reply.SetNamedValue(L"error", JsonValue::CreateStringValue(error.message()));
        }
        catch (...)
        {
            reply.SetNamedValue(L"error", JsonValue::CreateStringValue(L"本机试算账本暂不可用，请重试。"));
        }
        co_await ui;
        if (source == m_labSource)
            SetLabBusy(false);
        co_return reply;
    }

    fire_and_forget MainWindow::ShowTrialTransfers(hstring day, int id)
    {
        auto lifetime = get_strong();
        auto const source = m_labSource;
        hstring region;
        hstring section{L"items"};
        hstring feedback;
        int page = 0;
        while (m_session && source == m_labSource && m_page == Page::History)
        {
            auto request = TrialTransferRequest(L"transfer_view", day, id, region);
            request.SetNamedValue(L"section", JsonValue::CreateStringValue(section));
            request.SetNamedValue(L"page", JsonValue::CreateNumberValue(page));
            HistoryStatus().Text(L"正在读取飞单记录…");
            auto const board = co_await RequestTrialLedger(request);
            if (!m_session || source != m_labSource || m_page != Page::History)
                co_return;
            if (auto const error = board.GetNamedString(L"error", L""); !error.empty())
            {
                HistoryStatus().Text(error);
                co_return;
            }

            region = board.GetNamedString(L"region");
            page = static_cast<int>(board.GetNamedNumber(L"page"));
            auto const pageCount = static_cast<int>(board.GetNamedNumber(L"pages"));
            auto const editable = board.GetNamedBoolean(L"editable");
            ContentDialog dialog;
            StyleDialog(dialog, L"飞单登记 · 订单 #" + to_hstring(id), L"\uE8EF",
                board.GetNamedString(L"customer") + L" · " + day);
            if (board.GetNamedBoolean(L"can_register"))
                dialog.PrimaryButtonText(L"登记飞单");
            if (board.GetNamedBoolean(L"can_void"))
            {
                dialog.SecondaryButtonText(L"撤销登记");
                dialog.SecondaryButtonStyle(ViewStyle(L"SoftButton"));
            }
            dialog.CloseButtonText(L"关闭");

            StackPanel content;
            content.MinWidth(400.);
            content.Spacing(7.);
            auto filter = Columns({0., 0., 72.});
            filter.ColumnSpacing(7.);
            ComboBox regions;
            regions.Style(ViewStyle(L"SoftCombo"));
            regions.Header(box_value(L"地区"));
            regions.HorizontalAlignment(HorizontalAlignment::Stretch);
            AutomationProperties::SetName(regions, L"飞单地区");
            std::vector<hstring> regionKeys;
            hstring regionName;
            for (auto const& item : board.GetNamedArray(L"regions"))
            {
                auto const option = item.GetObject();
                auto const key = option.GetNamedString(L"id");
                auto const name = option.GetNamedString(L"name");
                regions.Items().Append(box_value(name));
                if (key == region)
                {
                    regions.SelectedIndex(static_cast<int>(regionKeys.size()));
                    regionName = name;
                }
                regionKeys.push_back(key);
            }
            filter.Children().Append(regions);
            ComboBox sections;
            sections.Style(ViewStyle(L"SoftCombo"));
            sections.Header(box_value(L"查看"));
            sections.HorizontalAlignment(HorizontalAlignment::Stretch);
            sections.Items().Append(box_value(L"可飞明细"));
            sections.Items().Append(box_value(L"登记记录"));
            sections.SelectedIndex(section == L"items" ? 0 : 1);
            AutomationProperties::SetName(sections, L"飞单视图");
            Grid::SetColumn(sections, 1);
            filter.Children().Append(sections);

            int requestedPage = -1;
            auto navigate = [&](hstring const& caption, int target)
            {
                Button button;
                button.Style(ViewStyle(L"SoftButton"));
                button.Content(box_value(caption));
                button.Click([popup = make_weak(dialog), &requestedPage, target](IInspectable const&, RoutedEventArgs const&)
                {
                    if (auto visible = popup.get())
                    {
                        requestedPage = target;
                        visible.Hide();
                    }
                });
                return button;
            };
            auto query = navigate(L"查看", 0);
            query.VerticalAlignment(VerticalAlignment::Bottom);
            Grid::SetColumn(query, 2);
            filter.Children().Append(query);
            content.Children().Append(filter);

            auto summary = Text(regionName + L" · " + (section == L"items" ? L"可飞明细" : L"登记记录") + L" · 已飞 " +
                board.GetNamedString(L"allocated") + L" · 自留 " + board.GetNamedString(L"retained"), 14);
            summary.TextWrapping(TextWrapping::Wrap);
            content.Children().Append(summary);
            TextBox body;
            body.Style(ViewStyle(L"SoftTextBox"));
            body.AcceptsReturn(true);
            body.IsReadOnly(true);
            body.TextWrapping(TextWrapping::Wrap);
            body.Height(135.);
            body.Text(board.GetNamedString(L"text"));
            AutomationProperties::SetName(body, L"飞单明细或登记记录");
            content.Children().Append(body);
            if (pageCount > 1)
            {
                StackPanel paging;
                paging.Orientation(Orientation::Horizontal);
                paging.Spacing(6.);
                paging.HorizontalAlignment(HorizontalAlignment::Right);
                paging.Children().Append(Text(L"第 " + to_hstring(page + 1) + L" / " + to_hstring(pageCount) + L" 页", 12, Muted));
                auto previous = navigate(L"上一页", page - 1);
                previous.IsEnabled(page > 0);
                paging.Children().Append(previous);
                auto next = navigate(L"下一页", page + 1);
                next.IsEnabled(page + 1 < pageCount);
                paging.Children().Append(next);
                content.Children().Append(paging);
            }
            if (!feedback.empty() || !editable)
            {
                auto status = Text(feedback.empty() ? hstring{L"本地区记录已锁定。"} : feedback, 13, Muted);
                status.TextWrapping(TextWrapping::Wrap);
                content.Children().Append(status);
            }
            dialog.Content(content);
            HistoryStatus().Text(feedback.empty() ? hstring{L"已打开飞单登记。"} : feedback);
            auto const action = co_await dialog.ShowAsync();
            if (!m_session || source != m_labSource)
                co_return;
            if (action == ContentDialogResult::None && requestedPage < 0)
                co_return;

            auto const targetRegion = regionKeys.at(static_cast<size_t>(regions.SelectedIndex()));
            auto const targetSection = sections.SelectedIndex() == 0 ? hstring{L"items"} : hstring{L"transfers"};
            if (targetRegion != region || targetSection != section)
            {
                region = targetRegion;
                section = targetSection;
                page = 0;
            }
            else if (requestedPage >= 0)
            {
                page = requestedPage;
            }
            else
            {
                auto const result = co_await EditTrialTransfer(board, action == ContentDialogResult::Secondary);
                if (!result.empty())
                {
                    feedback = result;
                    section = L"transfers";
                    page = 0;
                    InvalidateLabDraft();
                }
            }
        }
    }

    Windows::Foundation::IAsyncOperation<hstring> MainWindow::EditTrialTransfer(JsonObject board, bool revoke)
    {
        auto lifetime = get_strong();
        auto const source = m_labSource;
        auto const day = board.GetNamedString(L"day");
        auto const id = static_cast<int>(board.GetNamedNumber(L"id"));
        auto const region = board.GetNamedString(L"region");
        hstring recipient, allocation, lastRecipient, lastAllocation, requestId, error;
        while (m_session && source == m_labSource && m_page == Page::History)
        {
            ContentDialog dialog;
            StyleDialog(dialog, revoke ? L"撤销飞单登记" : L"登记飞单", L"\uE8EF",
                L"订单 #" + to_hstring(id) + L" · " + board.GetNamedString(L"region_name") + L" · " + day);
            dialog.PrimaryButtonText(revoke ? L"确认撤销" : L"确认登记");
            dialog.CloseButtonText(L"返回");
            StackPanel content;
            content.Spacing(8.);
            content.MinWidth(386.);
            TextBox target;
            target.Style(ViewStyle(L"SoftTextBox"));
            target.Header(box_value(revoke ? L"飞单编号" : L"接手人"));
            target.PlaceholderText(revoke ? L"例如 #1" : L"填写接手人名称");
            target.MaxLength(revoke ? 11 : 100);
            target.Text(recipient);
            AutomationProperties::SetName(target, revoke ? L"飞单编号" : L"接手人");
            content.Children().Append(target);
            TextBox detail;
            detail.Style(ViewStyle(L"SoftTextBox"));
            detail.Header(box_value(revoke ? L"撤销原因" : L"分配明细"));
            detail.AcceptsReturn(!revoke);
            detail.TextWrapping(TextWrapping::Wrap);
            detail.MaxLength(revoke ? 240 : 20000);
            detail.Height(revoke ? 56. : 111.);
            detail.Text(allocation);
            AutomationProperties::SetName(detail, revoke ? L"撤销原因" : L"分配明细");
            content.Children().Append(detail);
            auto hint = Text(revoke ? L"撤销后恢复可飞金额并保留记录。" :
                L"每行填明细序号和金额或比例，可继续填赔率和返水。例 2 50% 46 4。比例按原明细金额计算。", 13, Muted);
            hint.TextWrapping(TextWrapping::Wrap);
            content.Children().Append(hint);
            if (!error.empty())
            {
                auto status = Text(error, 13, Amber);
                status.TextWrapping(TextWrapping::Wrap);
                content.Children().Append(status);
            }
            dialog.Content(content);
            if (co_await dialog.ShowAsync() != ContentDialogResult::Primary || !m_session || source != m_labSource)
                co_return hstring{};
            recipient = target.Text();
            allocation = detail.Text();
            auto request = TrialTransferRequest(revoke ? L"transfer_void" : L"transfer_register", day, id, region);
            if (revoke)
            {
                request.SetNamedValue(L"transfer_id", JsonValue::CreateStringValue(recipient));
                request.SetNamedValue(L"reason", JsonValue::CreateStringValue(allocation));
            }
            else
            {
                if (requestId.empty() || recipient != lastRecipient || allocation != lastAllocation)
                {
                    GUID token{};
                    check_hresult(CoCreateGuid(&token));
                    requestId = to_hstring(guid{token});
                    lastRecipient = recipient;
                    lastAllocation = allocation;
                }
                request.SetNamedValue(L"revision", board.GetNamedValue(L"revision"));
                request.SetNamedValue(L"recipient", JsonValue::CreateStringValue(recipient));
                request.SetNamedValue(L"allocations", JsonValue::CreateStringValue(allocation));
                request.SetNamedValue(L"request_id", JsonValue::CreateStringValue(requestId));
            }
            HistoryStatus().Text(revoke ? L"正在撤销飞单…" : L"正在登记飞单…");
            auto const reply = co_await RequestTrialLedger(request);
            error = reply.GetNamedString(L"error", L"");
            if (error.empty())
                co_return reply.GetNamedString(L"text");
        }
        co_return hstring{};
    }

    void MainWindow::Navigate(Page page)
    {
        m_page = page;
        ConsolePage().Visibility(page == Page::Runtime ? Visibility::Visible : Visibility::Collapsed);
        AccountsPage().Visibility(page == Page::Accounts ? Visibility::Visible : Visibility::Collapsed);
        GroupsPage().Visibility(page == Page::Groups ? Visibility::Visible : Visibility::Collapsed);
        LabPage().Visibility(page == Page::Lab ? Visibility::Visible : Visibility::Collapsed);
        HistoryPage().Visibility(page == Page::History ? Visibility::Visible : Visibility::Collapsed);
        NumberBoardPage().Visibility(page == Page::NumberBoards ? Visibility::Visible : Visibility::Collapsed);
        CombinationsPage().Visibility(page == Page::Combinations ? Visibility::Visible : Visibility::Collapsed);
        RecipientsPage().Visibility(page == Page::Recipients ? Visibility::Visible : Visibility::Collapsed);
        WorkbenchNav().IsChecked(page == Page::Runtime);
        AccountsNav().IsChecked(page == Page::Accounts);
        GroupsNav().IsChecked(page == Page::Groups);
        LabNav().IsChecked(page == Page::Lab);
        HistoryNav().IsChecked(page == Page::History);
        NumberBoardNav().IsChecked(page == Page::NumberBoards);
        CombinationsNav().IsChecked(page == Page::Combinations);
        RecipientsNav().IsChecked(page == Page::Recipients);
        UpdateShortcutSelection();
        PageHeading().Text(page == Page::Accounts ? L"微信账号" : page == Page::Groups ? L"群管理" :
            page == Page::Lab ? L"识别与报表" : page == Page::History ? L"操作详单" :
            page == Page::NumberBoards ? L"号码盘" : page == Page::Combinations ? L"连码与复式" :
            page == Page::Recipients ? L"接手对账" : L"运行台");
        if (page == Page::Accounts)
            RenderAccounts();
        if (page == Page::Groups)
            RenderGroups();
    }

    void MainWindow::RefreshAccounts(IInspectable const&, RoutedEventArgs const&)
    {
        if (m_localWechat)
        {
            RefreshLocalWechat();
            return;
        }
        DetectionSummary().Text(L"已刷新 · 检测到 2 个已登录的演示微信。");
        RenderAccounts();
    }

    void MainWindow::RefreshLocalWechat()
    {
        m_accountRefreshBusy = true;
        RefreshAccountsButton().IsEnabled(false);
        GroupRefreshButton().IsEnabled(false);
        m_localDiscover = true;
        m_localOffline = false;
        DetectionSummary().Text(L"正在检测已登录的微信。");
        if (m_page == Page::Accounts)
            RenderAccounts();
        RenderState(L"正在检测本机微信。");
        PollLocalWechat();
    }

    void MainWindow::SyncLocalWatches(preview::TimePoint now)
    {
        std::map<preview::Group, int> current;
        if (!m_localOffline)
        {
            for (auto const& settings : m_session->Groups())
            {
                auto const group = settings.group.key;
                auto const state = m_session->State(settings, now);
                if (state == preview::MonitorState::Monitoring || state == preview::MonitorState::Starting ||
                    state == preview::MonitorState::Retrying)
                {
                    auto found = m_localWatches.find(group);
                    current.emplace(group, found == m_localWatches.end() ? m_nextWatch++ : found->second);
                }
            }
        }
        for (auto const& [group, token] : m_localWatches)
            if (!current.contains(group))
                m_session->SetReadState(group, preview::ReadState::Starting);
        m_localWatches = std::move(current);
    }

    bool MainWindow::CanChangeServerGroup(preview::Group group, bool disabling) const
    {
        if (!m_session || !m_session->AuthorizationReady(preview::Clock::now()))
            return false;
        auto const account = m_session->Account(m_session->ActiveAccount());
        auto const settings = m_session->Settings(group);
        return account && settings && settings->group.account == account->key &&
            !m_authorizationQueue.HasChange(account->id, settings->group.id) &&
            settings->group.authorized && settings->group.readable && !settings->authorizationRevision.empty() &&
            (m_authorizationOnline || (disabling && settings->enabled));
    }

    bool MainWindow::QueueServerGroupChange(preview::Group group, hstring const& operation, int value)
    {
        if (!CanChangeServerGroup(group, operation == L"disable"))
            return false;
        auto const settings = m_session->Settings(group);
        auto const account = m_session->Account(settings->group.account);
        GUID id{};
        check_hresult(CoCreateGuid(&id));
        preview::ServerAuthorizationChange change{settings->group.id, settings->authorizationRevision,
            std::wstring{to_hstring(guid{id})}, std::wstring{operation}, value};
        bool const stopping = change.StopsMonitoring();
        if (!m_authorizationQueue.Enqueue(account->id, std::move(change)))
            return false;
        hstring const notice = stopping ? L"本群已暂停读取，正在保存关闭操作。" : L"正在保存群授权变更。";
        if (stopping)
        {
            m_session->SetServerStopPending(account->id, settings->group.id, true);
            SyncLocalWatches(preview::Clock::now());
            RenderState(notice);
        }
        GroupNotice().Text(notice);
        if (m_page == Page::Groups)
            RenderGroups();
        SaveServerAuthorizationChanges();
        return true;
    }

    fire_and_forget MainWindow::SaveServerAuthorizationChanges()
    {
        if (!m_authorizationJournal || m_authorizationJournalBusy)
            co_return;
        auto const scheduled = m_authorizationQueue.NextUnsaved(std::chrono::steady_clock::now());
        if (!scheduled)
            co_return;

        auto const request = AuthorizationRequest(L"stage_change", scheduled);
        auto lifetime = get_strong();
        auto source = m_authorizationJournal;
        winrt::apartment_context ui;
        m_authorizationJournalBusy = true;
        co_await resume_background();
        hstring status{L"storage"};
        try { status = source->Request(request).GetNamedString(L"status", L"invalid"); }
        catch (...) {}
        co_await ui;
        if (source != m_authorizationJournal)
            co_return;

        m_authorizationJournalBusy = false;
        // Route a same-group collision through the authorization worker's existing recovery path.
        auto const ready = status == L"ok" || status == L"busy";
        m_authorizationQueue.CompleteSave(*scheduled, ready, std::chrono::steady_clock::now());
        auto const account = m_session->Account(m_session->ActiveAccount());
        if (account && account->id == scheduled->account && status != L"busy")
        {
            GroupNotice().Text(ready ? L"群授权操作已保存，等待服务器确认。" :
                               L"群授权操作暂未保存，客户端将重试。");
        }
        if (ready)
            SyncServerAuthorization();
        SaveServerAuthorizationChanges();
    }

    fire_and_forget MainWindow::SyncServerAuthorization()
    {
        if (!m_authorizationSource || m_authorizationBusy)
            co_return;

        auto const queryProfile = m_session->Account(m_session->ActiveAccount());
        auto const queryAccount = queryProfile && queryProfile->ready && queryProfile->detected
            ? std::wstring_view{queryProfile->id} : std::wstring_view{};
        auto const tick = std::chrono::steady_clock::now();
        bool const restoring = !m_authorizationRestored;
        auto const scheduled = restoring ? std::nullopt : m_authorizationQueue.Next(queryAccount, tick);
        if (restoring ? tick < m_nextAuthorizationRestore : !scheduled)
            co_return;

        bool const change = scheduled && scheduled->change.has_value();
        auto const request = AuthorizationRequest(restoring ? L"pending_changes" : change ? L"change" : L"query", scheduled);
        auto lifetime = get_strong();
        auto source = m_authorizationSource;
        winrt::apartment_context ui;
        m_authorizationBusy = true;
        co_await resume_background();
        hstring status{restoring || change ? L"storage" : L"offline"};
        JsonObject snapshot{nullptr};
        std::vector<preview::ServerAuthorizationRequest> pending;
        try
        {
            auto reply = source->Request(request);
            auto const result = reply.GetNamedString(L"status", L"invalid");
            if (restoring && result == L"ok")
            {
                for (auto const& item : reply.GetNamedArray(L"changes"))
                {
                    auto const row = item.GetObject();
                    pending.push_back({std::wstring{row.GetNamedString(L"wechat_account_id")},
                        preview::ServerAuthorizationChange{
                            std::wstring{row.GetNamedString(L"group_id")}, std::wstring{row.GetNamedString(L"revision")},
                            std::wstring{row.GetNamedString(L"operation_id")}, std::wstring{row.GetNamedString(L"operation")},
                            static_cast<int>(row.GetNamedNumber(L"days", 0))}});
                }
            }
            else if (result == L"ok" || result == L"conflict")
                snapshot = reply.GetNamedObject(L"snapshot");
            status = result;
        }
        catch (...) {}
        co_await ui;
        if (source != m_authorizationSource)
            co_return;

        m_authorizationBusy = false;
        if (restoring)
        {
            if (status != L"ok")
            {
                m_nextAuthorizationRestore = std::chrono::steady_clock::now() + std::chrono::seconds{5};
                auto const label = status == L"configuration" ? L"授权配置不可用" : L"待确认授权无法读取";
                if (m_authorizationLabel != label)
                {
                    m_authorizationLabel = label;
                    GroupNotice().Text(label);
                    RenderState(label);
                }
                co_return;
            }
            for (auto& entry : pending)
            {
                auto const& values = *entry.change;
                if (values.StopsMonitoring())
                    m_session->SetServerStopPending(entry.account, values.groupId, true);
                m_authorizationQueue.Enqueue(entry.account, std::move(*entry.change), true);
            }
            m_authorizationRestored = true;
            m_authorizationQueue.Refresh();
            SyncServerAuthorization();
            co_return;
        }
        auto const account = m_session->Account(m_session->ActiveAccount());
        bool const activeAccount = account && scheduled->account == account->id;
        bool const retry = change && status != L"ok" && status != L"conflict" && status != L"rejected" && status != L"busy";
        m_authorizationQueue.Complete(*scheduled, retry, activeAccount, std::chrono::steady_clock::now());
        if (change && !retry && scheduled->change->StopsMonitoring())
            m_session->SetServerStopPending(scheduled->account, scheduled->change->groupId, false);
        if (status == L"busy")
        {
            m_authorizationRestored = m_authorizationOnline = false;
            m_session->ClearServerAuthorization();
            m_authorizationLabel = L"正在恢复待确认操作";
            auto const message = L"该群已有待确认的授权操作，请同步后再操作。";
            GroupNotice().Text(message);
            RenderState(message);
            if (m_page == Page::Groups)
                RenderGroups();
            SyncServerAuthorization();
            co_return;
        }
        if (!activeAccount)
            co_return;
        if (status == L"deferred")
        {
            if (change)
                GroupNotice().Text(L"授权变更已保存，正在等待同一账号的授权请求完成。");
            co_return;
        }

        auto const now = preview::Clock::now();
        bool changed = false;
        if (snapshot)
        {
            try
            {
                auto const deadline = preview::Clock::from_time_t(static_cast<std::time_t>(snapshot.GetNamedNumber(L"lease_expires_at")));
                if (deadline <= now || std::wstring_view{snapshot.GetNamedString(L"wechat_account_id")} != account->id)
                    status = L"invalid";
                else
                {
                    std::vector<preview::ServerGroupAuthorization> grants;
                    for (auto const& element : snapshot.GetNamedArray(L"groups"))
                    {
                        auto const row = element.GetObject();
                        auto const begins = static_cast<std::time_t>(row.GetNamedNumber(L"begins_at"));
                        auto const expires = static_cast<std::time_t>(row.GetNamedNumber(L"expires_at"));
                        auto period = begins && expires ? std::optional{preview::AuthorizationPeriod{
                            preview::Clock::from_time_t(begins), preview::Clock::from_time_t(expires)}} : std::nullopt;
                        grants.push_back({std::wstring{row.GetNamedString(L"group_id")}, std::wstring{row.GetNamedString(L"revision")},
                            row.GetNamedBoolean(L"enabled"), row.GetNamedBoolean(L"revoked"), period,
                            std::wstring{row.GetNamedString(L"monitoring_epoch", L"")}});
                    }
                    changed = m_session->ApplyServerAuthorization(account->id, grants, deadline, now);
                }
            }
            catch (...)
            {
                status = L"invalid";
            }
        }
        auto const previousLabel = m_authorizationLabel;
        m_authorizationOnline = status == L"ok" || status == L"conflict" || status == L"rejected";
        hstring message;
        if (m_authorizationOnline)
        {
            m_authorizationLabel = L"授权已同步";
            if (change)
                message = status == L"conflict" ? L"授权已被更新，已载入服务器版本。请重新核对后操作。" :
                    status == L"rejected" ? L"服务器未接受这次授权变更，请核对天数或权限。" : L"服务器已确认群授权变更。";
        }
        else
        {
            m_authorizationLabel = status == L"offline" ? L"授权连接中断" :
                status == L"auth_required" ? L"设备凭证无效或已轮换" :
                status == L"denied" ? L"群授权查询被拒" : L"授权接口不可用";
            if (status != L"offline")
                changed |= m_session->ClearServerAuthorization();
            if (change && status == L"offline")
                message = L"授权变更待确认。恢复连接后将使用同一操作编号重试。";
            if (change && status == L"storage")
                message = L"未能确认本机已保存这次操作。客户端将保持暂停并重试保存。";
            if (status == L"auth_required")
                message = L"设备凭证无效或已轮换。原队列仍保存在本机，可在运行台核对。";
        }
        if (message.empty() && (previousLabel != m_authorizationLabel || changed))
            message = m_authorizationOnline ? L"已同步服务器群授权。" : L"未能同步服务器群授权。";
        if (!message.empty())
            GroupNotice().Text(message);
        if (changed)
        {
            UpdateGroupChoices();
            RenderLog();
        }
        if (m_page == Page::Groups && (changed || change || previousLabel != m_authorizationLabel))
            RenderGroups();
        if (changed || previousLabel != m_authorizationLabel || !message.empty())
            RenderState(message, now);
        else
            UpdateGroupIndicators(now);
    }

    fire_and_forget MainWindow::PollLocalWechat()
    {
        if (!m_session || !m_localWechat || m_localBusy || m_localOffline)
            co_return;

        JsonObject request;
        auto const discover = m_localDiscover;
        if (discover)
        {
            request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"discover"));
            m_localDiscover = false;
        }
        else
        {
            SyncLocalWatches(preview::Clock::now());
            if (m_localWatches.empty() && !m_localHadWatches && !m_replyEnabled)
                co_return;
            auto account = m_session->Account(m_session->ActiveAccount());
            if (!account)
                co_return;
            JsonArray watch;
            for (auto const& [group, token] : m_localWatches)
            {
                JsonObject item;
                auto const settings = m_session->Settings(group);
                item.SetNamedValue(L"id", JsonValue::CreateStringValue(hstring{settings->group.id}));
                item.SetNamedValue(L"token", JsonValue::CreateNumberValue(token));
                if (m_uploadSource)
                {
                    auto const until = std::min(settings->period->expires, *m_session->AuthorizationDeadline());
                    item.SetNamedValue(L"scope", JsonValue::CreateStringValue(hstring{settings->authorizationRevision}));
                    if (!settings->monitoringEpoch.empty())
                        item.SetNamedValue(L"monitoring_epoch", JsonValue::CreateStringValue(hstring{settings->monitoringEpoch}));
                    item.SetNamedValue(L"verified_at", JsonValue::CreateNumberValue(static_cast<double>(
                        preview::Clock::to_time_t(m_session->AuthorizationVerifiedAt()))));
                    item.SetNamedValue(L"not_before", JsonValue::CreateNumberValue(static_cast<double>(preview::Clock::to_time_t(settings->period->begins))));
                    item.SetNamedValue(L"not_after", JsonValue::CreateNumberValue(static_cast<double>(preview::Clock::to_time_t(until))));
                }
                watch.Append(item);
            }
            m_localHadWatches = !m_localWatches.empty();
            request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"poll"));
            request.SetNamedValue(L"account", JsonValue::CreateStringValue(hstring{account->id}));
            request.SetNamedValue(L"watch", watch);
        }

        auto lifetime = get_strong();
        auto source = m_localWechat;
        winrt::apartment_context ui;
        m_localBusy = true;
        co_await resume_background();
        JsonObject reply{nullptr};
        hstring error;
        try
        {
            reply = source->Request(request);
            error = reply.GetNamedString(L"error", L"");
        }
        catch (hresult_error const& e)
        {
            error = e.message();
        }
        catch (...)
        {
            error = L"本机微信读取失败，请刷新检测。";
        }
        co_await ui;
        if (source != m_localWechat)
            co_return;

        m_localBusy = false;
        if (!discover)
        {
            SyncLocalWatches(preview::Clock::now());
            auto const account = m_session->Account(m_session->ActiveAccount());
            bool currentWatch = false;
            if (account && std::wstring_view{request.GetNamedString(L"account")} == account->id)
            {
                for (auto const& watch : request.GetNamedArray(L"watch"))
                {
                    auto const token = watch.GetObject().GetNamedNumber(L"token");
                    if (std::ranges::any_of(m_localWatches, [token](auto const& item) { return item.second == token; }))
                    {
                        currentWatch = true;
                        break;
                    }
                }
            }
            if (!currentWatch)
            {
                if (m_localDiscover)
                    PollLocalWechat();
                else if (!error.empty())
                    RefreshLocalWechat();
                co_return;
            }
        }
        if (m_localDiscover && (discover || !error.empty()))
        {
            PollLocalWechat();
            co_return;
        }
        if (!error.empty())
        {
            m_accountRefreshBusy = false;
            RefreshAccountsButton().IsEnabled(true);
            GroupRefreshButton().IsEnabled(true);
            m_localOffline = true;
            DetectionSummary().Text(error);
            GroupNotice().Text(error);
            RenderState(error);
            if (m_page == Page::Accounts)
                RenderAccounts();
        }
        else if (discover)
        {
            ApplyLocalCatalog(reply);
        }
        else
        {
            ApplyLocalPoll(reply);
            if (m_localDiscover)
                PollLocalWechat();
        }
    }

    void MainWindow::ApplyLocalCatalog(JsonObject const& reply)
    {
        m_accountRefreshBusy = false;
        RefreshAccountsButton().IsEnabled(true);
        GroupRefreshButton().IsEnabled(true);
        std::vector<preview::WechatProfile> accounts;
        std::vector<preview::GroupProfile> groups;
        auto previous = m_session->Account(m_session->ActiveAccount());
        bool continuing = false;
        for (auto const& entry : reply.GetNamedArray(L"accounts"))
        {
            auto account = entry.GetObject();
            auto const key = static_cast<preview::Wechat>(-2 - static_cast<int>(accounts.size()));
            auto const id = account.GetNamedString(L"id");
            if (previous && std::wstring_view{id} == previous->id)
                continuing = account.GetNamedBoolean(L"continuing", false);
            accounts.push_back({key, std::wstring{account.GetNamedString(L"name")},
                std::wstring{id}, account.GetNamedBoolean(L"ready")});
            if (!accounts.back().ready)
                continue;
            for (auto const& value : account.GetNamedArray(L"groups"))
            {
                auto group = value.GetObject();
                groups.push_back({preview::Group::All, key, std::wstring{group.GetNamedString(L"name")},
                    std::wstring{group.GetNamedString(L"id")}, true, true});
            }
        }

        auto const count = accounts.size();
        hstring message;
        if (count)
            message = L"已检测到 " + to_hstring(count) + L" 个登录账号。";
        else if (reply.GetNamedBoolean(L"access_denied", false))
            message = L"当前 Windows 会话无法读取微信账号，请检查运行权限。";
        else
            message = L"未检测到可识别的已登录微信，请在电脑微信登录后刷新。";
        if (!continuing)
        {
            for (auto const& [group, token] : m_localWatches)
                m_session->SetReadState(group, preview::ReadState::Starting);
            m_localWatches.clear();
        }
        m_groupIndicators.clear();
        m_session->ReplaceCatalog(std::move(accounts), std::move(groups));
        m_uploadVersion.clear();
        auto const retained = m_session->Accounts().size() - count;
        if (retained)
            message = message + L" 已保留 " + to_hstring(retained) + L" 个上次检测账号的本次记录。";
        DetectionSummary().Text(message);
        auto const active = m_session->ActiveAccount();
        auto const account = m_session->Account(active);
        auto const available = std::ranges::any_of(m_session->Groups(), [active](auto const& settings) {
            return settings.group.account == active && settings.group.readable;
        });
        if (account && !account->detected)
            GroupNotice().Text(L"本次未检测到当前账号。可查看上次授权和已读日志。");
        else if (m_authorizationSource && available)
            GroupNotice().Text(L"同步服务器群授权。仅已授权且开启的群可监听。");
        else if (available)
            GroupNotice().Text(L"请先设置授权时间，再开启本群开关。群设置在本次登录内有效。");
        else
            GroupNotice().Text(L"当前账号未检测到可读取的群资料。");
        UpdateGroupChoices();
        RenderLog();
        Navigate(m_page);
        RenderState(message);
        m_authorizationQueue.Refresh();
        SyncServerAuthorization();
        SyncUploadQueue();
    }

    fire_and_forget MainWindow::SyncUploadQueue()
    {
        if (!m_uploadSource || m_uploadBusy || std::chrono::steady_clock::now() < m_nextUploadPoll)
            co_return;
        auto const active = m_session->ActiveAccount();
        auto const account = m_session->Account(active);
        if (!account)
            co_return;
        auto const accountId = hstring{account->id};
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"upload"));
        request.SetNamedValue(L"wechat_account_id", JsonValue::CreateStringValue(accountId));
        auto lifetime = get_strong();
        auto source = m_uploadSource;
        winrt::apartment_context ui;
        m_uploadBusy = true;
        co_await resume_background();
        JsonObject reply{nullptr};
        try { reply = source->Request(request); }
        catch (...) {}
        co_await ui;
        if (source != m_uploadSource)
            co_return;
        using namespace std::chrono_literals;
        m_uploadBusy = false;
        m_nextUploadPoll = std::chrono::steady_clock::now() + 2s;
        if (active != m_session->ActiveAccount())
        {
            m_nextUploadPoll = {};
            co_return;
        }
        hstring activity;
        hstring status{L"storage"};
        try
        {
            if (reply)
                status = reply.GetNamedString(L"status");
            auto const queue = reply ? reply.GetNamedObject(L"queue", nullptr) : JsonObject{nullptr};
            if (queue)
            {
                if (queue.GetNamedString(L"wechat_account_id") != accountId)
                    throw hresult_invalid_argument();
                auto const version = queue.GetNamedString(L"version");
                if (m_uploadVersion != version)
                {
                    std::map<std::wstring_view, preview::Group> groupKeys;
                    for (auto const* settings : m_session->FindGroups({}))
                        groupKeys.emplace(settings->group.id, settings->group.key);
                    std::vector<preview::Message> messages;
                    for (auto const& item : queue.GetNamedArray(L"messages"))
                    {
                        auto const row = item.GetObject();
                        auto const groupId = row.GetNamedString(L"group_id");
                        auto const group = groupKeys.find(std::wstring_view{groupId});
                        if (group == groupKeys.end() || row.GetNamedString(L"wechat_account_id") != accountId)
                            continue;
                        auto const outgoing = row.GetNamedString(L"direction") == L"outgoing";
                        auto const time = preview::Clock::from_time_t(static_cast<std::time_t>(row.GetNamedNumber(L"message_time")));
                        auto const state = row.GetNamedString(L"state");
                        auto delivery = preview::DeliveryState::Queued;
                        if (state == L"waiting_image") delivery = preview::DeliveryState::WaitingImage;
                        else if (state == L"accepted") delivery = preview::DeliveryState::Accepted;
                        else if (state == L"rejected") delivery = preview::DeliveryState::Rejected;
                        else if (state == L"sent") delivery = preview::DeliveryState::Sent;
                        else if (state == L"unknown") delivery = preview::DeliveryState::SendUnknown;
                        else if (state == L"failed") delivery = preview::DeliveryState::SendFailed;
                        messages.push_back({time, group->second, outgoing ? preview::Direction::Outgoing : preview::Direction::Incoming,
                            outgoing ? L"当前微信账号" : L"群成员", std::wstring{row.GetNamedString(L"text")},
                            false, delivery, std::wstring{row.GetNamedString(L"reason", L"")}});
                    }
                    m_uploadPending = static_cast<int>(queue.GetNamedNumber(L"pending"));
                    m_uploadRejected = static_cast<int>(queue.GetNamedNumber(L"rejected"));
                    m_session->ReplaceUploadHistory(std::move(messages));
                    m_uploadVersion = version;
                    UpdateGroupChoices();
                    RenderLog();
                }
            }
        }
        catch (...)
        {
            status = L"storage";
        }
        if (status != m_uploadStatus)
        {
            if (status == L"offline") activity = L"补传连接中断，待传消息保留在本机。";
            else if (status == L"retry_later") activity = L"服务器要求稍后补传，待传消息保留在本机。";
            else if (status == L"batch_rejected") activity = L"服务器未接受整批消息。客户端会逐条核对。";
            else if (status == L"partial_ack") activity = L"部分上传回执异常，已核对本批上传状态。";
            else if (status == L"invalid") activity = L"上传确认异常，待传记录保留在本机。";
            else if (status == L"storage") activity = L"本机待传队列暂不可用。";
            else if (status == L"ok" && (m_uploadStatus == L"offline" || m_uploadStatus == L"retry_later" || m_uploadStatus == L"auth_required" ||
                                         m_uploadStatus == L"denied")) activity = L"上传已恢复。";
        }
        m_uploadStatus = status;
        RenderState(activity);
    }

    void MainWindow::ApplyLocalPoll(JsonObject const& reply)
    {
        auto const now = preview::Clock::now();
        SyncLocalWatches(now);
        int received = 0;
        bool failed = false;
        bool recovered = false;
        for (auto const& value : reply.GetNamedArray(L"rooms"))
        {
            auto entry = value.GetObject();
            auto const id = entry.GetNamedString(L"id");
            auto const token = entry.GetNamedNumber(L"token");
            auto const watch = std::ranges::find_if(m_localWatches, [&](auto const& item) {
                return item.second == token && m_session->Settings(item.first)->group.id == std::wstring_view{id};
            });
            if (watch == m_localWatches.end())
                continue;
            auto const ready = entry.GetNamedBoolean(L"ready");
            auto const previous = m_session->Settings(watch->first)->readState;
            m_session->SetReadState(watch->first, ready ? preview::ReadState::Ready : preview::ReadState::Retrying);
            if (!ready)
            {
                failed = true;
                continue;
            }
            recovered |= previous == preview::ReadState::Retrying;
            for (auto const& item : entry.GetNamedArray(L"messages"))
            {
                auto message = item.GetObject();
                auto const outgoing = message.GetNamedBoolean(L"outgoing");
                auto const when = preview::Clock::from_time_t(static_cast<std::time_t>(message.GetNamedNumber(L"time")));
                m_session->AddLocalMessage({when, watch->first, outgoing ? preview::Direction::Outgoing : preview::Direction::Incoming,
                    outgoing ? L"当前微信账号" : L"群成员", std::wstring{message.GetNamedString(L"body")}});
                ++received;
            }
        }
        if (received)
            RenderLog();
        RenderState(failed ? hstring{L"有群聊读取暂不可用，正在重试。"} : received ?
            L"本机已读取 " + to_hstring(received) + L" 条新消息。" : recovered ? hstring{L"群聊读取已恢复。"} : hstring{}, now);
    }

    void MainWindow::SelectWechat(preview::Wechat account)
    {
        if (!m_session || account == m_session->ActiveAccount())
            return;
        auto const selected = m_session->Account(account);
        if (!selected)
            return;

        auto const uploaded = m_session->SelectAccount(account);
        m_localWatches.clear();
        m_uploadVersion.clear();
        m_uploadStatus.clear();
        m_uploadPending = m_uploadRejected = 0;
        m_nextUploadPoll = {};
        if (m_authorizationSource)
        {
            m_authorizationOnline = false;
            m_authorizationLabel = L"等待授权同步";
            m_authorizationQueue.Refresh();
        }
        auto message = selected->detected ? L"已切换到 " + hstring{selected->name} + L"。" :
            L"正在查看 " + hstring{selected->name} + L" 的本次记录。";
        if (uploaded)
            message = message + L"已模拟补传 " + to_hstring(uploaded) + L" 条。";
        GroupNotice().Text(message);
        m_groupIndicators.clear();
        m_groupPage = 0;
        m_updatingGroups = true;
        GroupSearch().Text(L"");
        m_updatingGroups = false;
        UpdateGroupChoices();
        ResetLogFilters();
        Navigate(m_page);
        RenderState(message);
        SyncServerAuthorization();
        SyncUploadQueue();
    }

    void MainWindow::UpdateGroupChoices()
    {
        m_updatingGroups = true;
        auto const priorIndex = GroupFilter().SelectedIndex();
        auto const priorGroup = priorIndex >= 0 && static_cast<size_t>(priorIndex) < m_logGroups.size()
            ? m_logGroups[priorIndex] : preview::Group::All;
        auto active = m_session->ActiveAccount();
        auto picker = GroupAccountPicker().Items();
        picker.Clear();
        int selection = -1;
        for (auto const& account : m_session->Accounts())
        {
            if (account.key == active)
                selection = static_cast<int>(picker.Size());
            picker.Append(box_value(hstring{account.name} + (account.detected ? L"" : L"（上次检测）")));
        }
        GroupAccountPicker().SelectedIndex(selection);
        GroupAccountPicker().IsEnabled(selection >= 0);
        auto items = GroupFilter().Items();
        items.Clear();
        GroupShortcuts().Children().Clear();
        m_logGroups = {preview::Group::All};
        items.Append(box_value(L"全部群聊"));
        auto addShortcut = [this](preview::Group key, hstring const& label, int index)
        {
            ToggleButton shortcut;
            shortcut.Style(ViewStyle(L"GroupShortcut"));
            if (m_compactSidebar)
            {
                shortcut.MinHeight(26.);
                shortcut.Padding({11, 3, 11, 3});
            }
            auto resources = shortcut.Resources();
            resources.Insert(box_value(L"ToggleButtonBackgroundChecked"), Brush(0x294C78));
            resources.Insert(box_value(L"ToggleButtonBackgroundCheckedPointerOver"), Brush(0x346093));
            resources.Insert(box_value(L"ToggleButtonBackgroundCheckedPressed"), Brush(0x2F5384));
            auto content = Columns({18., 0.});
            content.ColumnSpacing(8.);
            content.Children().Append(Glyph(key == preview::Group::All ? L"\uE8FD" : L"\uE8BD", 14, 0xC1D6F7));
            auto text = Text(label, 13, 0xF2F7FF);
            Grid::SetColumn(text, 1);
            content.Children().Append(text);
            shortcut.Content(content);
            shortcut.Tag(box_value(static_cast<int>(key)));
            AutomationProperties::SetName(shortcut, label);
            ToolTipService::SetToolTip(shortcut, box_value(label));
            shortcut.Click([weak = get_weak(), index](IInspectable const&, RoutedEventArgs const&)
            {
                if (auto window = weak.get())
                {
                    window->Navigate(Page::Runtime);
                    window->GroupFilter().SelectedIndex(index);
                    window->UpdateShortcutSelection();
                }
            });
            GroupShortcuts().Children().Append(shortcut);
        };
        addShortcut(preview::Group::All, L"全部群聊", 0);
        std::vector<preview::GroupProfile const*> options;
        std::map<std::wstring_view, int> names;
        auto const local = m_session->Local();
        for (auto const* settings : m_session->FindGroups({}))
        {
            auto const& group = settings->group;
            bool const selectable = local ? (group.authorized && (settings->period || settings->enabled)) ||
                m_session->HasMessages(group.key) : group.authorized && group.readable;
            if (!selectable)
                continue;
            options.push_back(&group);
            ++names[group.name];
        }
        for (auto const* group : options)
        {
            auto label = hstring{group->name};
            if (names.at(group->name) > 1)
                label = label + L"（" + hstring{group->id} + L"）";
            auto const index = m_logGroups.size();
            m_logGroups.push_back(group->key);
            items.Append(box_value(label));
            if (index <= GroupShortcutLimit)
                addShortcut(group->key, label, static_cast<int>(index));
        }
        auto const prior = std::ranges::find(m_logGroups, priorGroup);
        GroupFilter().SelectedIndex(prior == m_logGroups.end() ? 0 : static_cast<int>(prior - m_logGroups.begin()));
        auto const hasGroups = m_logGroups.size() > 1;
        GroupShortcuts().Visibility(hasGroups ? Visibility::Visible : Visibility::Collapsed);
        ShortcutEmpty().Visibility(hasGroups ? Visibility::Collapsed : Visibility::Visible);
        m_updatingGroups = false;
    }

    FrameworkElement MainWindow::CopyableId(hstring const& id, hstring const& label, bool wrap)
    {
        auto row = Columns({0., 30.});
        row.ColumnSpacing(3.);
        auto identity = Text(id, wrap ? 11 : 13, Muted);
        if (wrap)
            identity.TextWrapping(TextWrapping::Wrap);
        ToolTipService::SetToolTip(identity, box_value(id));
        row.Children().Append(identity);
        Button copy;
        copy.VerticalAlignment(VerticalAlignment::Center);
        copy.Width(30.);
        copy.Height(30.);
        copy.Padding({0, 0, 0, 0});
        copy.BorderThickness({});
        copy.Background(Brush(0, 0));
        copy.Content(Glyph(L"\uE8C8", 14, Blue));
        AutomationProperties::SetName(copy, label);
        ToolTipService::SetToolTip(copy, box_value(label));
        copy.Click([id](IInspectable const& sender, RoutedEventArgs const&)
        {
            using namespace Windows::ApplicationModel::DataTransfer;
            Flyout result;
            try
            {
                DataPackage content;
                content.SetText(id);
                Clipboard::SetContent(content);
                result.Content(Text(L"已复制到剪贴板"));
            }
            catch (hresult_error const&)
            {
                result.Content(Text(L"剪贴板忙，请重试"));
            }
            result.ShowAt(sender.as<FrameworkElement>());
        });
        Grid::SetColumn(copy, 1);
        row.Children().Append(copy);
        return row;
    }

    void MainWindow::RenderAccounts()
    {
        auto items = DetectedAccounts().Items();
        items.Clear();
        auto const none = m_session->Accounts().empty();
        EmptyAccounts().Visibility(none ? Visibility::Visible : Visibility::Collapsed);
        DetectingAccounts().IsActive(none && m_accountRefreshBusy);
        DetectingAccounts().Visibility(none && m_accountRefreshBusy ? Visibility::Visible : Visibility::Collapsed);
        EmptyAccountsTitle().Text(m_accountRefreshBusy ? L"正在检测微信账号" : m_localOffline ? L"本机微信读取不可用" : L"未找到已登录账号");
        EmptyAccountsDescription().Text(m_accountRefreshBusy ? L"正在读取本机登录状态。" : m_localOffline ?
            L"检查上方提示后，点「刷新检测」重试。" : L"先在电脑微信完成登录，再点「刷新检测」。");
        for (auto const& account : m_session->Accounts())
        {
            auto const current = account.key == m_session->ActiveAccount();
            auto row = Columns(AccountWidths);
            auto name = Text(hstring{account.name}, 15);
            name.FontWeight(Windows::UI::Text::FontWeight{600});
            AddCell(row, TwoLines(name, Text(account.detected ? L"已登录" : L"本次未检测到", 12, Muted)), 0);
            AddCell(row, CopyableId(hstring{account.id}, L"复制微信 ID"), 1);
            if (m_session->Local())
            {
                auto const readable = account.ready && !m_localOffline;
                AddCell(row, readable ? Badge(L"本机只读可用", Green, 0xDDF2E4)
                                      : Badge(account.detected ? L"只读不可用" : L"上次检测", Amber, 0xFFF0D6), 2);
            }
            else
                AddCell(row, Badge(L"已授权", Green, 0xDDF2E4), 2);
            Button choose;
            choose.Style(ViewStyle(L"SoftButton"));
            choose.Content(box_value(current ? L"当前账号" : account.detected ? L"切换到此账号" : L"查看记录"));
            choose.IsEnabled(!current);
            choose.VerticalAlignment(VerticalAlignment::Center);
            AutomationProperties::SetName(choose, hstring{current ? L"当前账号 " : account.detected ? L"切换到 " : L"查看记录 "} + hstring{account.name});
            choose.Click([weak = get_weak(), key = account.key](IInspectable const&, RoutedEventArgs const&)
            {
                if (auto window = weak.get())
                    window->SelectWechat(key);
            });
            AddCell(row, choose, 3);
            items.Append(RowDivider(row, 67.));
        }
    }

    void MainWindow::RenderGroups()
    {
        auto const active = m_session->ActiveAccount();
        GroupSummary().Text(hstring{m_session->AccountName()} + L" · 群聊");
        auto items = ManagedGroups().Items();
        items.Clear();
        m_groupIndicators.clear();
        auto const search = GroupSearch().Text();
        auto const query = TrimAccount(search);
        auto const matches = m_session->FindGroups(query);
        auto const pages = std::max<std::size_t>(1, (matches.size() + GroupsPerPage - 1) / GroupsPerPage);
        m_groupPage = std::min(m_groupPage, pages - 1);
        GroupCount().Text((query.empty() ? L"共 " : L"匹配 ") + to_hstring(matches.size()) + L" 个群");
        GroupPages().Visibility(pages > 1 ? Visibility::Visible : Visibility::Collapsed);
        GroupPageLabel().Text(L"第 " + to_hstring(m_groupPage + 1) + L" / " + to_hstring(pages) + L" 页");
        GroupPrevious().IsEnabled(m_groupPage > 0);
        GroupNext().IsEnabled(m_groupPage + 1 < pages);
        auto const start = m_groupPage * GroupsPerPage;
        auto const end = std::min(start + GroupsPerPage, matches.size());
        for (auto index = start; index < end; ++index)
        {
            auto const& settings = *matches[index];
            auto const& group = settings.group;

            auto row = Columns(GroupWidths);
            auto name = Text(hstring{group.name}, 14);
            name.FontWeight(Windows::UI::Text::FontWeight{600});
            auto id = CopyableId(hstring{group.id}, L"复制 " + hstring{group.name} + L" 的群 ID", true);
            AddCell(row, TwoLines(name, id), 0);
            auto const local = m_session->Local();
            auto const now = preview::Clock::now();
            auto const awaiting = group.authorized && m_session->UsesServerAuthorization() && !m_session->AuthorizationReady(now);
            auto const authorized = group.authorized && !awaiting && (!local || settings.period.has_value());
            auto const expired = local && settings.period && settings.period->expires <= now;
            auto const capability = local ? (group.readable ? L"已匹配群 ID" : L"本次未匹配群 ID") :
                (group.readable ? L"可读取" : L"暂不可读取");
            AddCell(row, TwoLines(Text(awaiting ? L"授权待同步" : expired ? L"授权已到期" : authorized ? L"已授权" : L"未授权",
                                      13, authorized && !expired ? Green : Amber),
                                  Text(capability, 11, Muted)), 1);
            if (settings.period)
            {
                auto const& period = *settings.period;
                auto starts = L"起 " + FormatTime(period.begins, L"%Y-%m-%d %H:%M:%S");
                auto expires = L"止 " + FormatTime(period.expires, L"%Y-%m-%d %H:%M:%S");
                AddCell(row, TwoLines(Text(starts, 11, Muted), Text(expires, 11)), 2);
            }
            else
            {
                AddCell(row, Text(group.authorized ? L"未设置" : L"—", 12, Muted), 2);
            }

            ToggleSwitch toggle;
            toggle.MinWidth(0.);
            toggle.OnContent(nullptr);
            toggle.OffContent(nullptr);
            toggle.IsOn(settings.enabled);
            auto const server = m_session->UsesServerAuthorization();
            toggle.IsEnabled(group.authorized && group.readable &&
                             (!server || CanChangeServerGroup(group.key, settings.enabled)));
            AutomationProperties::SetName(toggle, hstring{group.name} + L"本群开关");
            auto actual = Text(L"", 12, Muted);
            m_groupIndicators.emplace_back(group.key, actual);
            AddCell(row, TwoLines(toggle, actual), 3);
            toggle.Toggled([weak = get_weak(), key = group.key](IInspectable const& sender, RoutedEventArgs const&)
            {
                if (auto window = weak.get(); window && window->m_session)
                {
                    auto control = sender.as<ToggleSwitch>();
                    auto enabled = control.IsOn();
                    if (window->m_session->UsesServerAuthorization())
                    {
                        auto const settings = window->m_session->Settings(key);
                        if (settings && enabled != settings->enabled)
                        {
                            control.IsOn(settings->enabled);
                            window->QueueServerGroupChange(key, enabled ? L"enable" : L"disable", 0);
                        }
                        return;
                    }
                    if (window->m_session->SetGroupEnabled(key, enabled))
                    {
                        auto message = hstring{window->m_session->GroupName(key)} + (enabled ? L"已开启本群开关。" : L"已关闭本群开关。");
                        window->GroupNotice().Text(message);
                        window->UpdateGroupChoices();
                        window->RenderLog();
                        window->RenderState(message);
                    }
                }
            });

            Button periodButton;
            periodButton.Style(ViewStyle(L"SoftButton"));
            periodButton.Content(box_value(L"授权时间"));
            periodButton.Padding({8., 4., 8., 4.});
            periodButton.IsEnabled(group.authorized && (!local || group.readable) &&
                                   (!server || CanChangeServerGroup(group.key)));
            periodButton.VerticalAlignment(VerticalAlignment::Center);
            AutomationProperties::SetName(periodButton, hstring{group.name} + L"授权时间");
            periodButton.Click([weak = get_weak(), key = group.key](IInspectable const&, RoutedEventArgs const&)
            {
                if (auto window = weak.get())
                    window->EditGroupPeriod(key);
            });
            AddCell(row, periodButton, 4, 4.);
            items.Append(RowDivider(row, 75.));
        }
        auto const current = m_session->Account(active);
        EmptyGroups().Visibility(matches.empty() ? Visibility::Visible : Visibility::Collapsed);
        EmptyGroupsTitle().Text(query.empty() ? L"当前账号没有可管理的群" : L"没有匹配的群");
        EmptyGroupsDescription().Text(!query.empty() ? L"可以调整群名或群 ID。" :
            !current ? L"打开「微信账号」检测并选择已登录账号。" : !current->ready ? L"当前账号的本机读取资料不可用。" :
            L"本机未检测到群资料。可以刷新检测。");
        UpdateGroupIndicators(preview::Clock::now());
    }

    void MainWindow::UpdateGroupIndicators(preview::TimePoint now)
    {
        m_nextExpiry = m_session->AuthorizationReady(now) ? m_session->AuthorizationDeadline() : std::nullopt;
        for (auto const& [key, label] : m_groupIndicators)
        {
            auto state = m_session->State(*m_session->Settings(key), now);
            auto const offline = m_localOffline && state == preview::MonitorState::Starting;
            label.Text(offline ? L"读取不可用" : MonitorLabel(state));
            auto const monitoring = state == preview::MonitorState::Monitoring;
            label.Foreground(Brush(monitoring ? Green : offline || state == preview::MonitorState::Retrying ? Amber : Muted));
            label.FontWeight(Windows::UI::Text::FontWeight{static_cast<uint16_t>(monitoring ? 600 : 400)});
        }
        for (auto const& settings : m_session->Groups())
        {
            if (settings.group.account == m_session->ActiveAccount() && settings.group.authorized &&
                settings.group.readable && settings.period && settings.period->expires > now &&
                (!m_nextExpiry || settings.period->expires < *m_nextExpiry))
            {
                m_nextExpiry = settings.period->expires;
            }
        }
    }

    void MainWindow::StyleDialog(ContentDialog const& dialog, hstring const& title,
        hstring const& iconGlyph, hstring const& subtitle)
    {
        dialog.XamlRoot(Root().XamlRoot());
        auto const dialogSurface = Root().Resources().Lookup(box_value(L"DialogFade")).as<Microsoft::UI::Xaml::Media::Brush>();
        dialog.Background(dialogSurface);
        dialog.BorderBrush(Brush(0xC5D7F2));
        dialog.CornerRadius({14., 14., 14., 14.});
        dialog.PrimaryButtonStyle(ViewStyle(L"AccentAction"));
        dialog.CloseButtonStyle(ViewStyle(L"SoftButton"));

        // ContentDialog's template selects its own AccentButtonStyle for the default action.
        auto dialogResources = dialog.Resources();
        auto appResources = Application::Current().Resources();
        for (auto name : {L"AccentButtonBackground", L"AccentButtonBackgroundPointerOver",
            L"AccentButtonBackgroundPressed", L"ContentDialogTopOverlay"})
        {
            auto key = box_value(hstring{name});
            dialogResources.Insert(key, appResources.Lookup(key));
        }

        auto titleRow = Columns({44., 0.});
        titleRow.ColumnSpacing(12.);
        Border icon;
        icon.Height(44.);
        icon.CornerRadius({11., 11., 11., 11.});
        icon.Background(Brush(0xDFEAFF));
        icon.Child(Glyph(iconGlyph, 23., Blue));
        titleRow.Children().Append(icon);
        auto label = Text(title, 20, Ink);
        label.FontWeight(Windows::UI::Text::FontWeight{700});
        auto subheading = Text(subtitle, 13, Muted);
        subheading.Visibility(subtitle.empty() ? Visibility::Collapsed : Visibility::Visible);
        auto titleText = TwoLines(label, subheading);
        Grid::SetColumn(titleText, 1);
        titleRow.Children().Append(titleText);
        dialog.Title(titleRow);
        AutomationProperties::SetName(dialog, title);
    }

    fire_and_forget MainWindow::EditGroupPeriod(preview::Group group)
    {
        auto lifetime = get_strong();
        bool const server = m_session->UsesServerAuthorization();
        if (server && !CanChangeServerGroup(group))
            co_return;
        ContentDialog dialog;
        StyleDialog(dialog, hstring{m_session->GroupName(group)} + L" · 授权时间", L"\uE716",
            hstring{m_session->Settings(group)->group.id});
        dialog.PrimaryButtonText(L"应用");
        dialog.CloseButtonText(L"取消");
        dialog.DefaultButton(ContentDialogButton::Primary);

        StackPanel panel;
        panel.MinWidth(360.);
        panel.Spacing(10.);

        ComboBox action;
        action.Style(ViewStyle(L"SoftCombo"));
        action.Header(box_value(L"操作"));
        action.HorizontalAlignment(HorizontalAlignment::Stretch);
        for (auto option : {L"设置天数", L"增加天数", L"减少天数", L"清空天数"})
            action.Items().Append(box_value(option));
        action.SelectedIndex(0);
        panel.Children().Append(action);

        NumberBox count;
        count.Style(ViewStyle(L"SoftNumber"));
        count.Header(box_value(L"授权天数"));
        count.Minimum(1.);
        count.Maximum(preview::MaxAuthorizationDays);
        count.Value(31.);
        count.SpinButtonPlacementMode(NumberBoxSpinButtonPlacementMode::Inline);
        panel.Children().Append(count);

        auto hint = Text(L"从保存时刻起，按填写的天数重新计算授权有效期。", 12, Muted);
        hint.TextWrapping(TextWrapping::Wrap);
        panel.Children().Append(hint);
        auto error = Text(L"", 12, 0xAC2A39);
        error.TextWrapping(TextWrapping::Wrap);
        error.Visibility(Visibility::Collapsed);
        panel.Children().Append(error);
        action.SelectionChanged([count, hint, error](IInspectable const& sender, SelectionChangedEventArgs const&)
        {
            constexpr wchar_t const* hints[] = {
                L"从保存时刻起，按填写的天数重新计算授权有效期。",
                L"有效期内从原到期时刻延长。没有有效期时从现在开始。",
                L"从原到期时刻扣减。扣完后立即到期。",
                L"清除授权有效期，本群开关保留原状态。"
            };
            auto index = sender.as<ComboBox>().SelectedIndex();
            if (index >= 0)
            {
                hint.Text(hints[index]);
                count.Visibility(index == static_cast<int>(preview::PeriodEdit::Clear) ? Visibility::Collapsed : Visibility::Visible);
                error.Visibility(Visibility::Collapsed);
            }
        });
        dialog.Content(panel);
        dialog.PrimaryButtonClick([this, group, action, count, error, server](ContentDialog const&, ContentDialogButtonClickEventArgs const& args)
        {
            auto const index = action.SelectedIndex();
            auto const mode = static_cast<preview::PeriodEdit>(index);
            auto const value = count.Value();
            bool const clear = mode == preview::PeriodEdit::Clear;
            bool const wholeDays = std::isfinite(value) && value >= 1 && value <= preview::MaxAuthorizationDays && std::floor(value) == value;
            bool applied = false;
            if (m_session && index >= 0 && index < 4 && (clear || wholeDays))
            {
                const auto days = clear ? 0 : static_cast<int>(value);
                constexpr std::array operations{L"set", L"add", L"reduce", L"clear"};
                applied = server ? QueueServerGroupChange(group, operations[index], days) :
                    m_session->EditPeriod(group, mode, days, preview::Clock::now());
            }
            if (!applied)
            {
                error.Text(server && !CanChangeServerGroup(group) ? L"群授权当前不可变更，请等待服务器同步。" :
                    L"请输入有效的整天数，并检查累计授权有效期。");
                error.Visibility(Visibility::Visible);
                args.Cancel(true);
            }
        });
        if (co_await dialog.ShowAsync() == ContentDialogResult::Primary && !server && m_session)
        {
            auto message = hstring{m_session->GroupName(group)} + L"的授权有效期已更新。";
            GroupNotice().Text(message);
            UpdateGroupChoices();
            RenderLog();
            RenderGroups();
            RenderState(message);
        }
    }

    void MainWindow::ChangeFilter(IInspectable const&, SelectionChangedEventArgs const&)
    {
        if (m_session && !m_updatingGroups)
            RenderLog();
    }

    void MainWindow::SearchLog(IInspectable const&, TextChangedEventArgs const&)
    {
        if (m_session && !m_updatingGroups)
            RenderLog();
    }

    void MainWindow::ClearLogFilters(IInspectable const&, RoutedEventArgs const&)
    {
        ResetLogFilters();
        LogSearch().Focus(FocusState::Programmatic);
    }

    void MainWindow::ResetLogFilters()
    {
        m_updatingGroups = true;
        GroupFilter().SelectedIndex(0);
        DirectionFilter().SelectedIndex(0);
        LogSearch().Text(L"");
        m_updatingGroups = false;
        RenderLog();
    }

    void MainWindow::InvalidateLabDraft()
    {
        m_labDraft.clear();
        SetLabPreviewPage(0, 0);
        LabCommit().IsEnabled(false);
    }

    void MainWindow::SetLabPreviewPage(int page, int pages)
    {
        m_labPreviewPage = page;
        m_labPreviewPages = pages;
        LabPreviewNavigation().Visibility(pages > 1 ? Visibility::Visible : Visibility::Collapsed);
        if (pages > 1)
            LabPreviewCounter().Text(L"第 " + to_hstring(page + 1) + L" / " + to_hstring(pages) + L" 页");
    }

    void MainWindow::LabChanged(IInspectable const&, SelectionChangedEventArgs const&)
    {
        if (m_session)
            InvalidateLabDraft();
    }

    void MainWindow::LabInputChanged(IInspectable const&, TextChangedEventArgs const&)
    {
        if (m_session)
            InvalidateLabDraft();
    }

    void MainWindow::FillLabExample(IInspectable const&, RoutedEventArgs const&)
    {
        LabInput().Text(L"新澳 45各31\n香港 39/5圆\n老澳 猴各数5");
        LabInput().Focus(FocusState::Programmatic);
    }

    fire_and_forget MainWindow::ImportLabImage(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_session || m_labBusy)
            co_return;
        if (!m_labSource)
            m_labSource = std::make_shared<preview::LocalWechat>(L"local_workbench.py");
        auto lifetime = get_strong();
        auto source = m_labSource;
        SetLabBusy(true);
        using namespace Windows::Graphics::Imaging;
        using namespace Windows::Storage;
        using Windows::Media::Ocr::OcrEngine;
        hstring feedback;
        bool loaded = false;
        try
        {
            HWND hwnd{};
            check_hresult(m_inner.as<::IWindowNative>()->get_WindowHandle(&hwnd));
            Pickers::FileOpenPicker picker;
            check_hresult(picker.as<::IInitializeWithWindow>()->Initialize(hwnd));
            for (auto extension : {L".png", L".jpg", L".jpeg", L".bmp"})
                picker.FileTypeFilter().Append(extension);
            auto file = co_await picker.PickSingleFileAsync();
            if (file && source == m_labSource)
            {
                auto const engine = OcrEngine::TryCreateFromLanguage(Windows::Globalization::Language(L"zh-Hans-CN"));
                if (!engine)
                    throw hresult_invalid_argument(L"本机缺少 Windows 简体中文 OCR。可继续手工输入原文。");
                auto stream = co_await file.OpenAsync(FileAccessMode::Read);
                if (!stream.Size() || stream.Size() > 12 * 1024 * 1024)
                    throw hresult_invalid_argument(L"请选一张有内容且不超过 12 MB 的图片。");
                auto decoder = co_await BitmapDecoder::CreateAsync(stream);
                auto const width = decoder.PixelWidth();
                auto const height = decoder.PixelHeight();
                if (decoder.FrameCount() != 1 || !width || !height || uint64_t{width} * height > 20'000'000)
                    throw hresult_invalid_argument(L"请选择单帧且不超过 2000 万像素的图片。");
                auto const limit = std::min(2500u, OcrEngine::MaxImageDimension());
                auto const longest = std::max(width, height);
                BitmapTransform scale;
                if (longest > limit)
                {
                    scale.ScaledWidth(std::max(1u, width * limit / longest));
                    scale.ScaledHeight(std::max(1u, height * limit / longest));
                }
                auto bitmap = co_await decoder.GetSoftwareBitmapAsync(BitmapPixelFormat::Bgra8, BitmapAlphaMode::Premultiplied,
                    scale, ExifOrientationMode::RespectExifOrientation, ColorManagementMode::DoNotColorManage);
                auto result = co_await engine.RecognizeAsync(bitmap);
                if (source != m_labSource)
                    co_return;
                std::wstring transcript;
                for (auto const& line : result.Lines())
                {
                    if (!transcript.empty())
                        transcript += L'\n';
                    transcript += line.Text();
                }
                if (transcript.empty())
                    throw hresult_invalid_argument(L"图片中未识别出文字，请核对图片或手工输入。");
                if (transcript.size() > static_cast<size_t>(LabInput().MaxLength()))
                    throw hresult_invalid_argument(L"图片识别出的文字过长，请分成较小的图片后再试。");

                Microsoft::UI::Xaml::Media::Imaging::SoftwareBitmapSource picture;
                co_await picture.SetBitmapAsync(bitmap);
                if (source != m_labSource)
                    co_return;
                ContentDialog dialog;
                StyleDialog(dialog, L"核对图片识别", L"\uEB9F", file.Name());
                dialog.PrimaryButtonText(L"带入原文");
                dialog.CloseButtonText(L"取消");
                StackPanel content;
                content.Spacing(8.);
                auto notice = Text(LabInput().Text().empty() ? L"核对数字和金额后可把文字带入录入区。" :
                    L"核对数字和金额后可替换录入区当前原文。", 13, Muted);
                notice.TextWrapping(TextWrapping::Wrap);
                content.Children().Append(notice);
                Image previewImage;
                previewImage.Source(picture);
                previewImage.MaxHeight(110.);
                previewImage.Stretch(Microsoft::UI::Xaml::Media::Stretch::Uniform);
                AutomationProperties::SetName(previewImage, L"所选原图");
                content.Children().Append(previewImage);
                TextBox review;
                review.Style(ViewStyle(L"SoftTextBox"));
                review.Header(box_value(L"识别文字"));
                review.AcceptsReturn(true);
                review.TextWrapping(TextWrapping::Wrap);
                review.Height(110.);
                review.MaxLength(LabInput().MaxLength());
                review.Text(hstring{transcript});
                AutomationProperties::SetName(review, L"待核对的图片识别文字");
                content.Children().Append(review);
                dialog.Content(content);
                LabProgress().IsActive(false);
                LabProgress().Visibility(Visibility::Collapsed);
                if (co_await dialog.ShowAsync() == ContentDialogResult::Primary && source == m_labSource)
                {
                    if (TrimAccount(review.Text()).empty())
                        feedback = L"识别文字为空。请重新选择图片或手工输入。";
                    else
                    {
                        InvalidateLabDraft();
                        LabInput().Text(review.Text());
                        m_labImagePaths.clear();
                        LabImages().Children().Clear();
                        feedback = L"已带入图片文字。请识别并核对。";
                        loaded = true;
                    }
                }
            }
        }
        catch (hresult_invalid_argument const& error)
        {
            feedback = error.message();
        }
        catch (hresult_error const&)
        {
            feedback = L"无法读取或识别这张图片。请检查文件后重试。";
        }
        if (source != m_labSource)
            co_return;
        SetLabBusy(false);
        if (!feedback.empty())
        {
            LabOutput().Foreground(Brush(loaded ? Ink : Amber));
            LabOutput().Text(feedback);
        }
        if (loaded)
            LabInput().Focus(FocusState::Programmatic);
    }

    void MainWindow::PreviewLab(IInspectable const&, RoutedEventArgs const&)
    {
        RunLab(L"preview");
    }

    void MainWindow::TurnLabPreviewPage(IInspectable const& sender, RoutedEventArgs const&)
    {
        auto page = m_labPreviewPage + (sender == LabPreviewPrevious() ? -1 : 1);
        if (sender == LabPreviewFirst())
            page = 0;
        else if (sender == LabPreviewLast())
            page = m_labPreviewPages - 1;
        if (!m_labDraft.empty() && page >= 0 && page < m_labPreviewPages)
            RunLab(L"preview_page", page);
    }

    void MainWindow::CommitLab(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_labDraft.empty())
            RunLab(L"commit");
    }

    void MainWindow::GenerateLab(IInspectable const&, RoutedEventArgs const&)
    {
        RunLab(L"report");
    }

    fire_and_forget MainWindow::OpenSettlementImages(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_session || m_labBusy)
            co_return;
        if (!m_labSource)
            m_labSource = std::make_shared<preview::LocalWechat>(L"local_workbench.py");
        auto lifetime = get_strong();
        auto const source = m_labSource;
        auto const day = LabDay().Text();
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"settlement_customers"));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(day));
        winrt::apartment_context ui;
        SetLabBusy(true);
        co_await resume_background();
        std::vector<hstring> names;
        hstring error;
        try
        {
            auto reply = source->Request(request);
            error = reply.GetNamedString(L"error", L"");
            if (error.empty())
                for (auto const& name : reply.GetNamedArray(L"customers"))
                    names.push_back(name.GetString());
        }
        catch (...)
        {
            error = L"暂时无法读取结算客户，请重试。";
        }
        co_await ui;
        if (source != m_labSource)
            co_return;
        SetLabBusy(false);
        if (!m_session || m_page != Page::Lab)
            co_return;
        if (!error.empty())
        {
            LabOutput().Foreground(Brush(Amber));
            LabOutput().Text(error);
            co_return;
        }

        ContentDialog dialog;
        StyleDialog(dialog, L"结算导图", L"\uE91B", day + L" · 新澳、老澳和香港");
        dialog.PrimaryButtonText(L"生成图片");
        dialog.CloseButtonText(L"取消");
        dialog.DefaultButton(ContentDialogButton::Primary);
        dialog.IsPrimaryButtonEnabled(!names.empty());
        StackPanel fields;
        fields.Spacing(12.);
        ComboBox type, customer;
        for (auto const& control : {type, customer})
        {
            control.Style(ViewStyle(L"SoftCombo"));
            control.HorizontalAlignment(HorizontalAlignment::Stretch);
        }
        type.Header(box_value(L"图片类型"));
        AutomationProperties::SetName(type, L"结算图片类型");
        type.Items().Append(box_value(L"对账总数图"));
        type.Items().Append(box_value(L"详细结算对账单图"));
        type.SelectedIndex(0);
        fields.Children().Append(type);
        customer.Header(box_value(L"客户"));
        AutomationProperties::SetName(customer, L"导图客户");
        customer.Items().Append(box_value(L"全部客户"));
        for (auto const& name : names)
            customer.Items().Append(box_value(name));
        customer.SelectedIndex(0);
        fields.Children().Append(customer);
        if (names.empty())
        {
            auto empty = Text(L"该统计日还没有已入账订单。", 13, Muted);
            empty.TextWrapping(TextWrapping::Wrap);
            fields.Children().Append(empty);
        }
        dialog.Content(fields);
        if (co_await dialog.ShowAsync() == ContentDialogResult::Primary && source == m_labSource)
        {
            auto const name = customer.SelectedIndex() > 0 ? unbox_value<hstring>(customer.SelectedItem()) : hstring{};
            RunLab(L"settlement_document", 0, type.SelectedIndex() == 1 ? L"detail" : L"totals", name);
        }
    }

    void MainWindow::DrawLab(IInspectable const&, RoutedEventArgs const&)
    {
        RunLab(L"draw");
    }

    void MainWindow::SetSharedBusy(bool busy)
    {
        m_sharedBusy = busy;
        SharedKnowledge().IsEnabled(!busy);
        SharedLatest().IsEnabled(!busy);
        SharedHistory().IsEnabled(!busy);
        SharedYear().IsEnabled(!busy);
        PortableUpdateButton().IsEnabled(!busy);
        CaptureSetupButton().IsEnabled(!busy && !m_setupBusy);
        LogoutButton().IsEnabled(!busy);
    }

    fire_and_forget MainWindow::OpenLedgerPortal(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_desktopSource || (m_newDeployment && !m_desktopBound))
            co_return;
        auto lifetime = get_strong();
        bool opened = false;
        try
        {
            opened = co_await Windows::System::Launcher::LaunchUriAsync(Windows::Foundation::Uri(L"https://ledger.6syun.cn/"));
        }
        catch (...) {}
        if (!opened)
        {
            ContentDialog dialog;
            StyleDialog(dialog, L"查账网页", L"\uE71B", L"无法打开浏览器");
            auto address = Text(L"https://ledger.6syun.cn/", 14, Ink);
            address.IsTextSelectionEnabled(true);
            dialog.Content(address);
            dialog.CloseButtonText(L"关闭");
            co_await dialog.ShowAsync();
        }
    }

    fire_and_forget MainWindow::CheckPortableUpdate(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_desktopSource || m_sharedBusy)
            co_return;
        auto lifetime = get_strong();
        auto source = m_desktopSource;
        using namespace std::chrono_literals;
        auto request = [source](hstring op, std::chrono::seconds timeout, JsonObject command = nullptr)
            -> Windows::Foundation::IAsyncOperation<JsonObject>
        {
            if (!command)
                command = JsonObject{};
            command.SetNamedValue(L"op", JsonValue::CreateStringValue(op));
            co_await resume_background();
            try { co_return source->Request(command, timeout); }
            catch (...)
            {
                JsonObject failed;
                failed.SetNamedValue(L"status", JsonValue::CreateStringValue(L"offline"));
                co_return failed;
            }
        };
        auto message = [&](hstring const& text, hstring const& detail, hstring const& action = L"",
                           hstring const& secondary = L"")
            -> Windows::Foundation::IAsyncOperation<ContentDialogResult>
        {
            ContentDialog dialog;
            StyleDialog(dialog, L"便携版更新", L"\uE895", detail);
            dialog.PrimaryButtonText(action);
            dialog.SecondaryButtonText(secondary);
            dialog.CloseButtonText(action.empty() && secondary.empty() ? L"关闭" : L"稍后");
            dialog.DefaultButton(ContentDialogButton::Close);
            auto body = Text(text, 14, Ink);
            body.TextWrapping(TextWrapping::Wrap);
            body.IsTextSelectionEnabled(true);
            dialog.Content(body);
            co_return co_await dialog.ShowAsync();
        };
        auto problem = [](hstring const& status) -> hstring
        {
            if (status == L"key") return L"请配置管理员提供的便携版发布公钥后重新检查。";
            if (status == L"signature") return L"更新清单签名无法验证，请核对发布公钥后重试。";
            if (status == L"integrity") return L"下载大小或 SHA-256 与签名清单不符，请重新检查更新后重试。";
            if (status == L"mirror_metadata") return L"镜像信息无效，请稍后重新检查更新。";
            if (status == L"mirror_download") return L"镜像下载失败，请稍后重新检查更新。";
            if (status == L"installer_unavailable") return L"服务器暂未提供此版本的完整安装包，可继续检查或安装便携更新。";
            if (status == L"installer_metadata") return L"完整安装包信息无效，请重新检查更新后重试。";
            if (status == L"package") return L"更新包的文件结构、版本或 Windows 组件不符合要求。";
            if (status == L"version") return L"请从含有版本文件的完整便携目录运行。";
            if (status == L"storage") return L"无法保存新版本，请核对磁盘空间和目录权限。";
            if (status == L"unavailable") return L"服务器尚未启用便携版更新。";
            if (status == L"changed") return L"可用版本已变更，请重新检查。";
            if (status == L"denied") return L"桌面会话或更新权限已失效，请重新登录。";
            if (status == L"invalid") return L"服务器返回的便携发布信息无效。";
            return L"暂时无法连接更新服务，请重试。";
        };

        SetSharedBusy(true);
        auto button = PortableUpdateButton();
        button.Content(box_value(hstring{L"正在检查…"}));
        auto saveInstaller = [&]() -> Windows::Foundation::IAsyncOperation<bool>
        {
            auto const info = co_await request(L"installer_check", 18s);
            auto const status = info.GetNamedString(L"status");
            if (status != L"available")
            {
                co_await message(problem(status), L"完整安装包");
                co_return false;
            }
            HWND hwnd{};
            check_hresult(m_inner.as<::IWindowNative>()->get_WindowHandle(&hwnd));
            Windows::Storage::Pickers::FolderPicker picker;
            check_hresult(picker.as<::IInitializeWithWindow>()->Initialize(hwnd));
            picker.SuggestedStartLocation(Windows::Storage::Pickers::PickerLocationId::Downloads);
            picker.CommitButtonText(L"保存安装包");
            picker.FileTypeFilter().Append(L"*");
            auto folder = co_await picker.PickSingleFolderAsync();
            if (!folder || folder.Path().empty())
                co_return false;

            GUID guid{};
            check_hresult(CoCreateGuid(&guid));
            wchar_t id[39]{};
            if (!StringFromGUID2(guid, id, static_cast<int>(std::size(id))))
                throw hresult_error(E_FAIL);
            hstring eventName{std::wstring{L"Local\\SixCountInstaller-"} + id};
            handle cancel{CreateEventW(nullptr, TRUE, FALSE, eventName.c_str())};
            if (!cancel)
                throw_last_error();
            JsonObject command;
            command.SetNamedValue(L"directory", JsonValue::CreateStringValue(folder.Path()));
            command.SetNamedValue(L"manifest_id", JsonValue::CreateStringValue(info.GetNamedString(L"manifest_id")));
            command.SetNamedValue(L"cancel_event", JsonValue::CreateStringValue(eventName));

            ContentDialog progress;
            StyleDialog(progress, L"完整安装包", L"\uE896", L"下载并校验");
            progress.CloseButtonText(L"取消下载");
            progress.DefaultButton(ContentDialogButton::Close);
            StackPanel progressBody;
            progressBody.Spacing(12);
            auto filename = Text(info.GetNamedString(L"filename"), 14, Ink);
            filename.TextWrapping(TextWrapping::Wrap);
            progressBody.Children().Append(filename);
            ProgressBar downloading;
            downloading.IsIndeterminate(true);
            progressBody.Children().Append(downloading);
            progress.Content(progressBody);
            bool completed = false, closing = false;
            auto onClosing = progress.Closing(auto_revoke, [&](auto const&, auto const&)
            {
                closing = true;
                if (!completed)
                    SetEvent(cancel.get());
            });
            button.Content(box_value(hstring{L"正在下载安装包…"}));
            auto shown = progress.ShowAsync();
            auto saved = co_await request(L"installer_download", 32min, command);
            completed = true;
            if (!closing)
                progress.Hide();
            co_await shown;
            button.Content(box_value(hstring{L"检查更新"}));
            auto const outcome = saved.GetNamedString(L"status");
            if (outcome == L"cancelled")
                co_return false;
            if (outcome != L"saved")
            {
                auto text = outcome == L"storage" ? hstring{L"无法保存安装包，请另选文件夹后重试。"} : problem(outcome);
                co_await message(text, L"安装包下载未完成");
                co_return false;
            }
            auto path = saved.GetNamedString(L"path");
            if (co_await message(path, L"安装包已保存并校验", L"打开所在文件夹") == ContentDialogResult::Primary)
            {
                auto parent = std::filesystem::path{path.c_str()}.parent_path();
                if (reinterpret_cast<INT_PTR>(ShellExecuteW(hwnd, L"open", parent.c_str(), nullptr, nullptr, SW_SHOWNORMAL)) <= 32)
                    co_await message(path, L"未能打开文件夹");
            }
            co_return true;
        };
        bool showFailure = false;
        try
        {
            auto checked = co_await request(L"update_check", 18s);
            auto status = checked.GetNamedString(L"status");
            if (status == L"current")
            {
                auto const current = L"当前版本 " + checked.GetNamedString(L"current");
                auto const installer = checked.GetNamedBoolean(L"installer_eligible", false) ? L"下载完整安装包" : L"";
                while (co_await message(L"当前已是最新版本。", current, installer) == ContentDialogResult::Primary)
                {
                    if (co_await saveInstaller())
                        break;
                }
            }
            else if (status != L"available")
                co_await message(problem(status), L"检查未完成");
            else
            {
                auto const available = checked.GetNamedString(L"version");
                auto const downloadSize = static_cast<uint64_t>(checked.GetNamedNumber(L"size"));
                auto const label = L"当前 " + checked.GetNamedString(L"current") + L"  →  " + available;
                auto const detail = L"下载约 " + to_hstring((downloadSize + 1048575) / 1048576) +
                    L" MiB。保留当前版本。";
                auto choice = co_await message(detail, label, L"下载并安装", L"下载完整安装包");
                while (choice == ContentDialogResult::Secondary)
                {
                    if (co_await saveInstaller())
                        break;
                    choice = co_await message(detail, label, L"下载并安装", L"下载完整安装包");
                }
                if (choice == ContentDialogResult::Primary)
                {
                    button.Content(box_value(hstring{L"正在下载并验包…"}));
                    auto installed = co_await request(L"update_install", 8min);
                    status = installed.GetNamedString(L"status");
                    if (status != L"installed")
                        co_await message(problem(status), L"安装未完成");
                    else
                    {
                        auto const entry = installed.GetNamedString(L"entry");
                        auto const note = entry + L"\n\n打开新版后需重新登录。";
                        if (co_await message(note, L"已安装 " + available, L"打开新版") == ContentDialogResult::Primary)
                        {
                            std::filesystem::path exe{entry.c_str()};
                            auto command = L"\"" + exe.wstring() + L"\" --after-portable-process " + std::to_wstring(GetCurrentProcessId());
                            STARTUPINFOW startup{};
                            startup.cb = sizeof startup;
                            PROCESS_INFORMATION child{};
                            if (exe.is_absolute() && exe.filename() == L"SixCountCppPreview.exe" &&
                                CreateProcessW(exe.c_str(), command.data(), nullptr, nullptr, FALSE, 0, nullptr,
                                               exe.parent_path().c_str(), &startup, &child))
                            {
                                CloseHandle(child.hThread);
                                CloseHandle(child.hProcess);
                                co_await request(L"logout", 18s);
                                Close();
                                co_return;
                            }
                            co_await message(L"已保存新版，可从以下路径手动打开。\n" + entry, L"未能启动新版");
                        }
                    }
                }
            }
        }
        catch (hresult_error const&) { showFailure = true; }
        catch (...) { showFailure = true; }
        if (showFailure)
            co_await message(L"无法完成更新操作，请重新检查更新后重试。", L"操作未完成");
        button.Content(box_value(hstring{L"检查更新"}));
        SetSharedBusy(false);
    }

    fire_and_forget MainWindow::ReadSharedData(IInspectable const& sender, RoutedEventArgs const&)
    {
        if (!m_desktopSource || m_sharedBusy)
            co_return;
        auto lifetime = get_strong();
        auto source = m_desktopSource;
        bool const knowledge = sender == SharedKnowledge();
        bool const history = sender == SharedHistory();
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(knowledge ? L"knowledge" : history ? L"history" : L"latest"));
        if (knowledge)
            request.SetNamedValue(L"text", JsonValue::CreateStringValue(LabInput().Text()));
        if (history)
            request.SetNamedValue(L"year", JsonValue::CreateStringValue(SharedYear().Text()));
        winrt::apartment_context ui;
        SetSharedBusy(true);
        SharedStatus().Text(L"正在读取共享数据…");
        co_await resume_background();
        hstring status, content;
        try
        {
            auto const reply = source->Request(request);
            status = reply.GetNamedString(L"status");
            content = reply.GetNamedString(L"content", L"");
        }
        catch (...) { status = L"offline"; }
        co_await ui;
        SetSharedBusy(false);
        if (status != L"ok")
        {
            SharedStatus().Text(status == L"input" ? (knowledge ? L"请先在订单原文中输入要查的文字。" : L"请输入 2000 至 2100 的四位年份。") :
                status == L"denied" ? L"登录已失效或权限不足，请重新登录。" :
                status == L"limited" ? L"查询次数较多，请稍后再试。" :
                status == L"invalid" ? L"共享数据格式无效。" : L"暂时无法读取共享数据，请重试。");
            co_return;
        }
        SharedStatus().Text(L"已读取共享数据。");
        if (LabPage().Visibility() != Visibility::Visible)
            co_return;
        ContentDialog dialog;
        dialog.XamlRoot(LabPage().XamlRoot());
        StyleDialog(dialog, knowledge ? L"共享识别知识" : history ? L"三地历史开奖" : L"三地最新开奖",
            L"\uE721", L"");
        dialog.CloseButtonText(L"关闭");
        auto output = Text(content, 15, Ink);
        output.TextWrapping(TextWrapping::Wrap);
        output.IsTextSelectionEnabled(true);
        AutomationProperties::SetName(output, L"共享查询结果");
        ScrollViewer scroll;
        scroll.MaxHeight(340);
        scroll.HorizontalScrollMode(ScrollMode::Disabled);
        scroll.VerticalScrollBarVisibility(ScrollBarVisibility::Auto);
        scroll.Content(output);
        dialog.Content(scroll);
        co_await dialog.ShowAsync();
    }

    void MainWindow::SetLabBusy(bool busy)
    {
        m_labBusy = busy;
        LabProgress().Visibility(busy ? Visibility::Visible : Visibility::Collapsed);
        LabProgress().IsActive(busy);
        LabInput().IsEnabled(!busy);
        LabRegion().IsEnabled(!busy && !m_labEditing);
        LabDay().IsEnabled(!busy && !m_labEditing);
        LabCustomer().IsEnabled(!busy && !m_labEditing);
        CancelLabAmend().IsEnabled(!busy);
        HistoryQuery().IsEnabled(!busy);
        HistoryNext().IsEnabled(!busy);
        HistoryExport().IsEnabled(!busy);
        HistoryDay().IsEnabled(!busy);
        HistoryCustomer().IsEnabled(!busy);
        HistoryRegion().IsEnabled(!busy);
        HistorySearch().IsEnabled(!busy);
        NumberBoardDay().IsEnabled(!busy);
        NumberBoardRegion().IsEnabled(!busy);
        NumberBoardQuery().IsEnabled(!busy);
        NumberBoardCustomer().IsEnabled(!busy && NumberBoardCustomer().Items().Size());
        ComboDay().IsEnabled(!busy);
        ComboRegion().IsEnabled(!busy);
        ComboCustomer().IsEnabled(!busy && ComboCustomer().Items().Size() > 1);
        ComboPlay().IsEnabled(!busy && ComboPlay().Items().Size() > 1);
        ComboQuery().IsEnabled(!busy);
        ComboPrevious().IsEnabled(!busy && m_comboPrevious >= 0);
        ComboNext().IsEnabled(!busy && m_comboNext >= 0);
        CashDay().IsEnabled(!busy);
        CashRegion().IsEnabled(!busy);
        CashRecipient().IsEnabled(!busy && CashRecipient().Items().Size() > 1);
        CashSection().IsEnabled(!busy);
        CashQuery().IsEnabled(!busy);
        UpdateCashActions();
        LabReport().IsEnabled(!busy);
        LabDraw().IsEnabled(!busy);
        LabExample().IsEnabled(!busy);
        LabImageImport().IsEnabled(!busy);
        LabPreview().IsEnabled(!busy);
        LabPreviewPrevious().IsEnabled(!busy && m_labPreviewPage > 0);
        LabPreviewNext().IsEnabled(!busy && m_labPreviewPage + 1 < m_labPreviewPages);
        LabPreviewFirst().IsEnabled(LabPreviewPrevious().IsEnabled());
        LabPreviewLast().IsEnabled(LabPreviewNext().IsEnabled());
        LabCommit().IsEnabled(!busy && !m_labDraft.empty());
        LabGenerate().IsEnabled(!busy);
        LabSettlement().IsEnabled(!busy);
        LabApplyDraw().IsEnabled(!busy);
        LabSave().IsEnabled(!busy);
        LabSave().Visibility(m_labImagePaths.empty() ? Visibility::Collapsed : Visibility::Visible);
    }

    fire_and_forget MainWindow::SaveLabImages(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_labSource || m_labBusy || m_labImagePaths.empty())
            co_return;
        auto lifetime = get_strong();
        auto source = m_labSource;
        auto const paths = m_labImagePaths;
        auto const imageName = m_labImageName.empty() ? hstring{L"财掌柜试算报表"} : m_labImageName;
        SetLabBusy(true);
        using namespace Windows::Storage;
        size_t saved = 0;
        try
        {
            HWND hwnd{};
            check_hresult(m_inner.as<::IWindowNative>()->get_WindowHandle(&hwnd));
            Pickers::FolderPicker picker;
            check_hresult(picker.as<::IInitializeWithWindow>()->Initialize(hwnd));
            picker.FileTypeFilter().Append(L"*");
            auto folder = co_await picker.PickSingleFolderAsync();
            if (folder && source == m_labSource)
            {
                for (auto const& path : paths)
                {
                    auto image = co_await StorageFile::GetFileFromPathAsync(path);
                    co_await image.CopyAsync(folder, imageName + L"-" + to_hstring(saved + 1) + L".png", NameCollisionOption::GenerateUniqueName);
                    ++saved;
                }
                LabOutput().Text(L"已保存 " + to_hstring(saved) + L" 张 PNG 图片。");
            }
        }
        catch (hresult_error const&)
        {
            if (source == m_labSource)
                LabOutput().Text(saved ? L"已保存 " + to_hstring(saved) + L" 张，其余保存失败。" : hstring{L"保存图片失败，请重新选择文件夹。"});
        }
        if (source == m_labSource)
            SetLabBusy(false);
    }

    fire_and_forget MainWindow::RunLab(hstring operation, int detailPage, hstring imageKind, hstring customer)
    {
        if (!m_session || m_labBusy)
            co_return;
        if (!m_labSource)
            m_labSource = std::make_shared<preview::LocalWechat>(L"local_workbench.py");

        auto const region = RegionKeys[std::clamp(LabRegion().SelectedIndex(), 0, 2)];
        JsonObject request;
        request.SetNamedValue(L"op", JsonValue::CreateStringValue(operation));
        request.SetNamedValue(L"region", JsonValue::CreateStringValue(region));
        request.SetNamedValue(L"day", JsonValue::CreateStringValue(LabDay().Text()));
        if (operation == L"preview" || operation == L"draw")
        {
            InvalidateLabDraft();
            request.SetNamedValue(L"raw", JsonValue::CreateStringValue(operation == L"preview" ? LabInput().Text() : LabDraw().Text()));
            if (operation == L"preview")
            {
                request.SetNamedValue(L"customer", JsonValue::CreateStringValue(LabCustomer().Text()));
                if (m_labEditing)
                {
                    JsonObject edit;
                    edit.SetNamedValue(L"id", JsonValue::CreateNumberValue(m_labEditing->id));
                    edit.SetNamedValue(L"revision", JsonValue::CreateNumberValue(m_labEditing->revision));
                    request.SetNamedValue(L"edit", edit);
                }
            }
        }
        else if (operation == L"commit")
        {
            request.SetNamedValue(L"draft", JsonValue::CreateStringValue(m_labDraft));
        }
        else if (operation == L"preview_page")
        {
            request.SetNamedValue(L"draft", JsonValue::CreateStringValue(m_labDraft));
            request.SetNamedValue(L"page", JsonValue::CreateNumberValue(detailPage));
        }
        else if (operation == L"settlement_document")
        {
            request.SetNamedValue(L"kind", JsonValue::CreateStringValue(imageKind));
            request.SetNamedValue(L"customer", JsonValue::CreateStringValue(customer));
        }
        else
        {
            request.SetNamedValue(L"command", JsonValue::CreateStringValue(unbox_value<hstring>(LabReport().SelectedItem())));
        }

        auto lifetime = get_strong();
        auto source = m_labSource;
        winrt::apartment_context ui;
        m_labImagePaths.clear();
        m_labImageName = {};
        SetLabBusy(true);
        LabOutput().Foreground(Brush(Muted));
        LabOutput().Text(L"正在处理…");
        LabImages().Children().Clear();
        co_await resume_background();
        JsonObject reply{nullptr};
        hstring error;
        try
        {
            reply = source->Request(request);
            error = reply.GetNamedString(L"error", L"");
        }
        catch (hresult_error const& exception)
        {
            error = exception.message();
        }
        catch (...)
        {
            error = L"本机试算暂不可用，请重试。";
        }
        co_await ui;
        if (source != m_labSource)
            co_return;
        if (error.empty())
        {
            LabOutput().Foreground(Brush(Ink));
            LabOutput().Text(reply.GetNamedString(L"text", L""));
            m_labImageName = reply.GetNamedString(L"image_name", L"");
            if (operation == L"preview" || operation == L"commit")
                m_labDraft = reply.GetNamedString(L"draft", L"");
            SetLabPreviewPage(static_cast<int>(reply.GetNamedNumber(L"page", 0)), static_cast<int>(reply.GetNamedNumber(L"pages", 0)));
            LabOutputScroll().ChangeView(nullptr, 0.0, nullptr, true);
            if (operation == L"commit" && m_labEditing)
                SetLabAmend(std::nullopt);

            try
            {
                if (reply.HasKey(L"images"))
                {
                    int page = 0;
                    for (auto const& entry : reply.GetNamedArray(L"images"))
                    {
                        auto const path = entry.GetString();
                        auto file = co_await Windows::Storage::StorageFile::GetFileFromPathAsync(path);
                        auto imageData = co_await file.OpenAsync(Windows::Storage::FileAccessMode::Read);
                        Microsoft::UI::Xaml::Media::Imaging::BitmapImage bitmap;
                        co_await bitmap.SetSourceAsync(imageData);
                        if (source != m_labSource)
                            co_return;
                        Image image;
                        image.Source(bitmap);
                        image.Stretch(Microsoft::UI::Xaml::Media::Stretch::Uniform);
                        AutomationProperties::SetName(image, L"试算报告第 " + to_hstring(++page) + L" 页");
                        LabImages().Children().Append(image);
                        m_labImagePaths.push_back(path);
                    }
                }
            }
            catch (hresult_error const&)
            {
                m_labImagePaths.clear();
                error = L"图片已生成。打开失败，请重试。";
            }
        }
        if (source != m_labSource)
            co_return;
        if (!error.empty())
        {
            if (operation == L"preview_page")
                InvalidateLabDraft();
            LabOutput().Foreground(Brush(0xAC2A39));
            LabOutput().Text(error);
        }
        SetLabBusy(false);
        if (m_page == Page::Lab)
        {
            if (operation == L"preview_page")
                LabOutputScroll().Focus(FocusState::Programmatic);
            else if (operation == L"preview" || operation == L"commit")
                LabInput().Focus(FocusState::Programmatic);
        }
    }

    void MainWindow::UpdateShortcutSelection()
    {
        auto const index = GroupFilter().SelectedIndex();
        auto const group = index >= 0 && static_cast<size_t>(index) < m_logGroups.size()
            ? static_cast<int>(m_logGroups[index]) : static_cast<int>(preview::Group::All);
        for (auto const& control : GroupShortcuts().Children())
        {
            auto toggle = control.as<ToggleButton>();
            toggle.IsChecked(m_page == Page::Runtime && unbox_value<int>(toggle.Tag()) == group);
        }
    }

    void MainWindow::ToggleConnection(IInspectable const&, RoutedEventArgs const&)
    {
        if (m_localWechat)
        {
            RefreshLocalWechat();
            return;
        }
        auto const now = preview::Clock::now();
        auto const changed = m_session->ToggleConnection(now);
        if (changed)
            RenderLog();

        if (m_session->Connected())
        {
            auto const message = changed == 0
                ? hstring{L"模拟连接已恢复。"}
                : L"连接已恢复，已模拟补传 " + to_hstring(changed) + L" 条消息。";
            RenderState(message, now);
        }
        else
        {
            auto const message = changed == 0
                ? hstring{L"模拟断线，当前没有正在监听的群。"}
                : L"模拟断线，正在监听的群新增 " + to_hstring(changed) + L" 条待补传记录。";
            RenderState(message, now);
        }
    }

    void MainWindow::ToggleListening(IInspectable const&, RoutedEventArgs const&)
    {
        auto const now = preview::Clock::now();
        auto const changed = m_session->ToggleListening(now);
        if (changed)
            RenderLog();
        if (m_session->Paused())
        {
            RenderState(L"已暂停群聊监听，保留现有记录。", now);
        }
        else if (changed)
        {
            RenderState(L"离线监听已恢复，新增 " + to_hstring(changed) + L" 条待补传记录。", now);
        }
        else
        {
            RenderState(L"已恢复监听，按各群开关和授权期运行。", now);
        }
    }

    void MainWindow::RenderState(hstring const& activity, preview::TimePoint now)
    {
        if (m_localWechat)
            SyncLocalWatches(now);
        auto const local = m_session->Local();
        auto const connected = m_session->Connected();
        auto const paused = m_session->Paused();
        auto const listening = m_session->MonitoringCount(now);
        auto const pending = m_uploadSource ? m_uploadPending : m_session->PendingCount();
        auto const currentAccount = m_session->Account(m_session->ActiveAccount());
        auto const account = hstring{m_session->AccountName()} + (currentAccount && !currentAccount->detected ? L"（上次检测）" : L"");
        if (ActiveWechat().Text() != account)
        {
            ActiveWechat().Text(account);
            ToolTipService::SetToolTip(ActiveWechat(), box_value(account));
        }
        ConnectionState().Text(m_authorizationSource ? m_authorizationLabel :
            m_newDeployment && m_desktopSource ? L"桌面已登录" : local ? L"未接入" : connected ? L"已连接" : L"已断开");
        ConnectionDot().Fill(Brush((m_authorizationSource ? m_authorizationOnline :
            (m_newDeployment && m_desktopSource) || connected) ? 0x21A56A : Amber));
        SetActionLabel(ConnectionButton(), local ? L"刷新微信" : connected ? L"模拟断线" : L"恢复连接", L"\uE71B", Ink);
        auto const retrying = std::ranges::any_of(m_session->Groups(), [&](auto const& group) {
            return m_session->State(group, now) == preview::MonitorState::Retrying;
        });
        auto const listeningLabel = paused ? hstring{L"已暂停"} : listening ? to_hstring(listening) + L" 群监听中" :
            retrying ? hstring{L"读取中断 · 重试中"} : !m_localWatches.empty() ? hstring{L"正在读取"} : hstring{L"无群监听"};
        ListeningState().Text(listeningLabel);
        ListeningDot().Fill(Brush(listening ? 0x21A56A : Amber));
        SetActionLabel(ListeningButton(), paused ? L"恢复监听" : L"暂停监听", paused ? L"\uE768" : L"\uE769", 0xFFFFFF);
        ConnectionButton().IsEnabled(!m_accountRefreshBusy);
        auto const sidebar = m_accountRefreshBusy ? hstring{L"正在检测微信"} : m_localOffline ? hstring{L"读取不可用"} : listeningLabel;
        if (SidebarStatus().Text() != sidebar)
        {
            SidebarStatus().Text(sidebar);
            SidebarDot().Fill(Brush(listening && !m_accountRefreshBusy ? 0x43D39A : 0xF3BF62));
        }
        PendingCount().Text(m_queueAuditSource && !m_uploadSource ? hstring{L"只读核对"} :
            local && !m_uploadSource ? hstring{L"未启用"} : to_hstring(pending) + L" 条");
        PendingCount().Foreground(Brush(pending == 0 ? Ink : Amber));
        PendingProblems().Text(m_uploadSource && m_uploadRejected ? to_hstring(m_uploadRejected) + L" 待处理" : hstring{});
        hstring const uploadStatus = m_uploadStatus == L"auth_required" ? L"凭证无效，记录已保留" :
            m_uploadStatus == L"denied" ? L"上传权限被拒" :
            m_uploadStatus == L"retry_later" ? L"等待服务器重试时间" :
            m_uploadStatus == L"offline" ? L"连接中断，等待补传" :
            m_uploadStatus == L"storage" ? L"暂时无法读取队列" : L"";
        if (PendingUploadStatus().Text() != uploadStatus)
        {
            PendingUploadStatus().Text(uploadStatus);
            PendingUploadStatus().Visibility(uploadStatus.empty() ? Visibility::Collapsed : Visibility::Visible);
        }
        if (!activity.empty())
        {
            Activity().Text(activity);
            ToolTipService::SetToolTip(Activity(), box_value(activity));
        }
        UpdateGroupIndicators(now);
    }

    fire_and_forget MainWindow::ShowQueueAudit(IInspectable const&, RoutedEventArgs const&)
    {
        if (!m_queueAuditSource)
            co_return;
        auto lifetime = get_strong();
        auto const worker = m_queueAuditSource;
        winrt::apartment_context ui;
        hstring authorization{L"unchecked"};
        int page = 0;
        bool checkAuthorization = true;
        while (worker == m_queueAuditSource && m_page == Page::Runtime)
        {
            QueueAuditButton().IsEnabled(false);
            JsonObject request;
            request.SetNamedValue(L"op", JsonValue::CreateStringValue(L"audit"));
            request.SetNamedValue(L"page", JsonValue::CreateNumberValue(page));
            request.SetNamedValue(L"check_authorization", JsonValue::CreateBooleanValue(checkAuthorization));
            co_await resume_background();
            JsonObject result{nullptr};
            try { result = worker->Request(request); }
            catch (...) {}
            co_await ui;
            if (worker != m_queueAuditSource)
                co_return;
            QueueAuditButton().IsEnabled(true);
            if (m_page != Page::Runtime)
                co_return;

            ContentDialog dialog;
            StyleDialog(dialog, L"核对待传队列", L"\uE896", L"当前服务器和设备凭证");
            dialog.CloseButtonText(L"关闭");
            dialog.DefaultButton(ContentDialogButton::Close);
            auto const status = result ? result.GetNamedString(L"status", L"storage") : hstring{L"storage"};
            StackPanel panel;
            panel.Spacing(8.);
            auto append = [&](hstring const& label, int size = 13, uint32_t color = Muted)
            {
                auto line = Text(label, size, color);
                line.TextWrapping(TextWrapping::Wrap);
                panel.Children().Append(line);
            };
            int pages = 1;
            if (status != L"ok")
            {
                append(status == L"configuration" ? L"请核对服务器地址与设备凭证配置。" : L"暂时无法读取本机队列，请重试。");
            }
            else
            {
                auto const audit = result.GetNamedObject(L"audit");
                auto const counts = audit.GetNamedObject(L"counts");
                auto count = [&](wchar_t const* key) { return to_hstring(static_cast<int64_t>(counts.GetNamedNumber(key, 0))); };
                page = static_cast<int>(audit.GetNamedNumber(L"page"));
                pages = static_cast<int>(audit.GetNamedNumber(L"pages"));
                if (checkAuthorization)
                    authorization = result.GetNamedString(L"authorization", L"unchecked");
                checkAuthorization = false;
                append(L"待补传 " + count(L"pending") + L" 条   等待取图 " + count(L"waiting_image") + L" 条", 16, Ink);
                append(L"待处理 " + count(L"rejected") + L" 条   已上传 " + count(L"accepted") + L" 条");
                append(authorization == L"auth_required" ? L"设备凭证无效或已轮换。旧队列保存在本机。" :
                    authorization == L"offline" ? L"连接中断。待传记录保存在本机。" :
                    authorization == L"denied" ? L"后台拒绝群授权查询。请核对设备和群权限。" :
                    authorization == L"ok" ? L"后台已响应授权查询。" :
                    L"当前队列没有可用于核验凭证的账号，或暂时无法核验。");
                append(L"轮换前先暂停采集，复核待处理记录，并用旧凭证完成待传。");

                std::wstring details;
                for (auto const& entry : audit.GetNamedArray(L"entries"))
                {
                    auto const row = entry.GetObject();
                    auto const state = row.GetNamedString(L"state");
                    auto const time = preview::Clock::from_time_t(static_cast<std::time_t>(row.GetNamedNumber(L"message_time")));
                    auto const receipt = row.GetNamedString(L"receipt");
                    auto const reason = row.GetNamedString(L"reason");
                    if (!details.empty())
                        details += L"\n\n";
                    details += state == L"pending" ? L"待补传" : state == L"waiting_image" ? L"等待取图" :
                        state == L"accepted" ? L"已上传" : L"待处理";
                    details += L"  ·  ";
                    details += FormatTime(time, L"%Y-%m-%d %H:%M:%S");
                    details += L"\n群 ";
                    details += row.GetNamedString(L"room");
                    details += L"  ·  消息 ";
                    details += row.GetNamedString(L"identity");
                    if (!receipt.empty())
                    {
                        details += L"\n服务器回执 ";
                        details += receipt;
                    }
                    if (!reason.empty())
                    {
                        details += L"\n";
                        details += reason == L"permission" ? L"后台拒绝此消息的上传权限。" :
                            reason == L"missing_id" ? L"缺少微信原消息编号。" :
                            reason == L"image_unavailable" ? L"取图超时。" : L"后台未接受此消息。";
                    }
                }
                auto records = Text(details.empty() ? hstring{L"当前凭证下没有队列记录。"} : hstring{details}, 13, Ink);
                records.TextWrapping(TextWrapping::Wrap);
                records.IsTextSelectionEnabled(true);
                ScrollViewer scroll;
                scroll.MaxHeight(250.);
                scroll.HorizontalScrollMode(ScrollMode::Disabled);
                scroll.VerticalScrollBarVisibility(ScrollBarVisibility::Auto);
                scroll.Content(records);
                panel.Children().Append(scroll);
                if (pages > 1)
                    append(L"第 " + to_hstring(page + 1) + L" / " + to_hstring(pages) + L" 页");
            }
            dialog.Content(panel);
            if (page + 1 < pages)
                dialog.PrimaryButtonText(L"下一页");
            if (page > 0)
                dialog.SecondaryButtonText(L"上一页");
            auto const action = co_await dialog.ShowAsync();
            if (action == ContentDialogResult::None)
                co_return;
            page += action == ContentDialogResult::Primary ? 1 : -1;
        }
    }

    void MainWindow::RenderLog()
    {
        auto const group = m_logGroups[std::max(GroupFilter().SelectedIndex(), 0)];
        auto const direction = static_cast<preview::Direction>(std::max(DirectionFilter().SelectedIndex(), 0));
        auto const search = LogSearch().Text();
        auto const query = TrimAccount(search);
        auto const messages = m_session->Find(group, direction, query);
        UpdateShortcutSelection();

        auto items = Logs().Items();
        items.Clear();
        for (auto const& message : messages)
            items.Append(RowDivider(MakeLogRow(message)));
        EmptyLog().Visibility(messages.empty() ? Visibility::Visible : Visibility::Collapsed);
        auto const filtered = group != preview::Group::All || direction != preview::Direction::All || !query.empty();
        if (messages.empty())
        {
            EmptyLogTitle().Text(filtered ? L"没有符合条件的消息" : L"还没有群聊记录");
            EmptyLogDescription().Text(filtered ? L"可以调整搜索文字、群聊或收发方向。" :
                m_newDeployment ? L"" : m_session->Local() ? L"已授权并开启的群收到新消息后，记录会显示在这里。" :
                L"当前账号暂无演示记录。");
            EmptyLogDescription().Visibility(EmptyLogDescription().Text().empty() ? Visibility::Collapsed : Visibility::Visible);
            ClearLogFiltersButton().Visibility(filtered ? Visibility::Visible : Visibility::Collapsed);
        }
        MatchCount().Text(L"共 " + to_hstring(messages.size()) + L" 条");
    }

    Grid MainWindow::MakeLogRow(preview::Message const& message)
    {
        auto row = Columns(LogWidths);
        AddCell(row, Text(FormatTime(message.time)), 0);
        AddCell(row, Text(hstring{m_session->GroupName(message.group)}), 1);
        auto direction = Text(hstring{preview::DirectionName(message.direction)}, 13,
                              message.direction == preview::Direction::Incoming ? Green : Blue);
        direction.FontWeight(Windows::UI::Text::FontWeight{600});
        AddCell(row, direction, 2);
        std::wstring summary{message.body};
        std::ranges::replace(summary, L'\n', L' ');
        AddCell(row, Text(hstring{summary}), 3);

        bool const attention = message.pending || message.delivery == preview::DeliveryState::Queued ||
            message.delivery == preview::DeliveryState::Rejected || message.delivery == preview::DeliveryState::SendUnknown ||
            message.delivery == preview::DeliveryState::SendFailed;
        AddCell(row, Badge(hstring{m_session->DeliveryName(message)}, attention ? Amber : Green,
                          attention ? 0xFFF0D6 : 0xDDF2E4), 4);

        Button open;
        open.Content(box_value(L"明细"));
        open.FontSize(13);
        open.FontWeight(Windows::UI::Text::FontWeight{600});
        open.Padding({6., 1., 6., 1.});
        open.Background(Brush(0, 0));
        open.Foreground(Brush(Blue));
        open.BorderThickness({});
        open.VerticalAlignment(VerticalAlignment::Center);
        AutomationProperties::SetName(open, L"查看 " + FormatTime(message.time) + L" 的消息明细");
        open.Click([weak = get_weak(), message](IInspectable const&, RoutedEventArgs const&)
        {
            if (auto window = weak.get())
                window->ShowDetails(message);
        });
        AddCell(row, open, 5, 6.);
        return row;
    }

    fire_and_forget MainWindow::ShowDetails(preview::Message message)
    {
        auto lifetime = get_strong();
        ContentDialog dialog;
        StyleDialog(dialog, L"消息明细", L"\uE8A5", hstring{m_session->GroupName(message.group)} + L"  ·  " +
            FormatTime(message.time, L"%m-%d %H:%M:%S"));
        if (!m_labEditing)
            dialog.PrimaryButtonText(L"用原文试算");
        dialog.CloseButtonText(L"关闭");
        dialog.DefaultButton(ContentDialogButton::Close);

        StackPanel panel;
        panel.Spacing(10.);
        panel.MinWidth(420.);
        auto metadata = Text(L"消息来源  " + hstring{message.sender} + L"\n收发方向  " +
            hstring{preview::DirectionName(message.direction)} + L"    处理状态  " +
            hstring{m_session->DeliveryName(message)}, 13, Muted);
        metadata.TextWrapping(TextWrapping::Wrap);
        if (!message.deliveryReason.empty())
        {
            auto const reason = message.deliveryReason == L"permission" ? L"服务器拒绝此消息的上传权限。" :
                message.deliveryReason == L"missing_id" ? L"此消息缺少微信原消息 ID，已保存在本机待处理。" :
                L"服务器未接受此条消息。";
            metadata.Text(metadata.Text() + L"\n" + reason);
        }
        Border summary;
        summary.Style(ViewStyle(L"CardStyle"));
        summary.Padding({12., 9., 12., 9.});
        summary.Child(metadata);
        panel.Children().Append(summary);

        TextBox body;
        body.Style(ViewStyle(L"SoftTextBox"));
        body.Header(box_value(L"消息原文"));
        body.IsReadOnly(true);
        body.AcceptsReturn(true);
        body.TextWrapping(TextWrapping::Wrap);
        body.MinHeight(118.);
        body.MaxHeight(235.);
        ScrollViewer::SetVerticalScrollBarVisibility(body, ScrollBarVisibility::Auto);
        body.Text(hstring{message.body});
        panel.Children().Append(body);
        dialog.Content(panel);
        if (co_await dialog.ShowAsync() == ContentDialogResult::Primary && m_session && !m_labBusy && !m_labEditing)
        {
            LabInput().Text(hstring{message.body});
            Navigate(Page::Lab);
            RunLab(L"preview");
        }
    }
}
