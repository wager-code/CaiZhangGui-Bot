#include "pch.h"
#include "App.xaml.h"
#include "MainWindow.xaml.h"
#include <shellapi.h>
#include <cwchar>

namespace winrt::SixCountCppPreview::implementation
{
    void App::OnLaunched(Microsoft::UI::Xaml::LaunchActivatedEventArgs const&)
    {
        int count = 0;
        if (auto arguments = CommandLineToArgvW(GetCommandLineW(), &count))
        {
            bool ready = true;
            if (count == 3 && std::wcscmp(arguments[1], L"--after-portable-process") == 0)
            {
                wchar_t* end{};
                auto const parentId = std::wcstoul(arguments[2], &end, 10);
                ready = parentId && *end == L'\0' && parentId != GetCurrentProcessId();
                if (ready)
                {
                    winrt::handle parent{OpenProcess(SYNCHRONIZE, FALSE, parentId)};
                    ready = parent ? WaitForSingleObject(parent.get(), 30000) == WAIT_OBJECT_0 :
                        GetLastError() == ERROR_INVALID_PARAMETER;
                }
            }
            LocalFree(arguments);
            if (!ready)
            {
                Exit();
                return;
            }
        }
        auto window = make<MainWindow>();
        get_self<MainWindow>(window)->Setup();
        m_window = window;
        m_window.Activate();
    }
}
