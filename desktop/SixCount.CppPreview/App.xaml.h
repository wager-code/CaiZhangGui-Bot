#pragma once

#include "App.xaml.g.h"

namespace winrt::SixCountCppPreview::implementation
{
    struct App : AppT<App>
    {
        void OnLaunched(Microsoft::UI::Xaml::LaunchActivatedEventArgs const&);

    private:
        Microsoft::UI::Xaml::Window m_window{nullptr};
    };
}
