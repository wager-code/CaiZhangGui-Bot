#pragma once

#include <winrt/Windows.Data.Json.h>
#include <chrono>
#include <filesystem>
#include <string>
#include <utility>

namespace preview
{
    std::filesystem::path ProgramDirectory();
    class LocalWechat
    {
    public:
        explicit LocalWechat(std::wstring script = L"local_wechat.py") : m_script(std::move(script)) {}
        ~LocalWechat();
        LocalWechat(LocalWechat const&) = delete;
        LocalWechat& operator=(LocalWechat const&) = delete;

        winrt::Windows::Data::Json::JsonObject Request(winrt::Windows::Data::Json::JsonObject const& request,
            std::chrono::seconds timeout = std::chrono::seconds{18});

    private:
        void Start();
        void Stop();

        void* m_process = nullptr;
        void* m_input = nullptr;
        void* m_output = nullptr;
        std::wstring m_script;
        std::string m_response;
    };
}
