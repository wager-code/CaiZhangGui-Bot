#include "pch.h"
#include "LocalWechat.h"

#include <chrono>
#include <cstddef>
#include <filesystem>
#include <memory>
#include <utility>
#include <vector>

namespace
{
    struct CloseHandleOnExit
    {
        void operator()(void* handle) const { CloseHandle(handle); }
    };

    using Handle = std::unique_ptr<void, CloseHandleOnExit>;

    std::pair<Handle, Handle> Pipe(SECURITY_ATTRIBUTES& attributes)
    {
        HANDLE read{}, write{};
        winrt::check_bool(CreatePipe(&read, &write, &attributes, 0));
        return {Handle{read}, Handle{write}};
    }
}

namespace preview
{
    using namespace winrt;
    using namespace Windows::Data::Json;

    LocalWechat::~LocalWechat()
    {
        Stop();
    }

    void LocalWechat::Stop()
    {
        Handle input{std::exchange(m_input, nullptr)};
        Handle output{std::exchange(m_output, nullptr)};
        Handle process{std::exchange(m_process, nullptr)};
        input.reset();
        if (process && WaitForSingleObject(process.get(), 1500) == WAIT_TIMEOUT)
            TerminateProcess(process.get(), ERROR_TIMEOUT);
        m_response.clear();
    }

    std::filesystem::path ProgramDirectory()
    {
        std::wstring executable(32768, L'\0');
        auto const length = GetModuleFileNameW(nullptr, executable.data(), static_cast<DWORD>(executable.size()));
        if (!length || length == executable.size())
            throw hresult_error(E_FAIL, L"无法定位本机组件。");
        executable.resize(length);
        return std::filesystem::path(executable).parent_path();
    }

    void LocalWechat::Start()
    {
        namespace fs = std::filesystem;
        fs::path script, python;
        for (auto folder = ProgramDirectory(); folder.has_relative_path(); folder = folder.parent_path())
        {
            auto candidate = folder / L"desktop" / L"SixCount.CppPreview" / m_script;
            auto runtime = folder / L"local" / L"wechat-adapter-env" / L"Scripts" / L"python.exe";
            if (fs::is_regular_file(candidate) && fs::is_regular_file(runtime))
            {
                script = std::move(candidate);
                python = std::move(runtime);
                break;
            }
        }
        if (python.empty())
            throw hresult_error(E_FAIL, L"缺少本机组件或运行环境。");

        SECURITY_ATTRIBUTES inherit{sizeof(inherit), nullptr, TRUE};
        auto [stdinRead, stdinWrite] = Pipe(inherit);
        auto [stdoutRead, stdoutWrite] = Pipe(inherit);
        winrt::check_bool(SetHandleInformation(stdinWrite.get(), HANDLE_FLAG_INHERIT, 0));
        winrt::check_bool(SetHandleInformation(stdoutRead.get(), HANDLE_FLAG_INHERIT, 0));
        Handle silent{CreateFileW(L"NUL", GENERIC_WRITE, FILE_SHARE_WRITE, &inherit, OPEN_EXISTING, 0, nullptr)};
        if (silent.get() == INVALID_HANDLE_VALUE)
        {
            silent.release();
            winrt::throw_last_error();
        }

        HANDLE allowed[] = {stdinRead.get(), stdoutWrite.get(), silent.get()};
        SIZE_T attributeSize = 0;
        InitializeProcThreadAttributeList(nullptr, 1, 0, &attributeSize);
        std::vector<std::byte> storage(attributeSize);
        auto attributes = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(storage.data());
        winrt::check_bool(InitializeProcThreadAttributeList(attributes, 1, 0, &attributeSize));
        std::unique_ptr<_PROC_THREAD_ATTRIBUTE_LIST, decltype(&DeleteProcThreadAttributeList)> cleanup{
            attributes, DeleteProcThreadAttributeList};
        winrt::check_bool(UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
            allowed, sizeof(allowed), nullptr, nullptr));

        STARTUPINFOEXW startup{};
        startup.StartupInfo.cb = sizeof(startup);
        startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
        startup.StartupInfo.hStdInput = stdinRead.get();
        startup.StartupInfo.hStdOutput = stdoutWrite.get();
        startup.StartupInfo.hStdError = silent.get();
        startup.lpAttributeList = attributes;
        PROCESS_INFORMATION process{};
        auto command = L"\"" + python.wstring() + L"\" -I -B -X utf8 \"" + script.wstring() + L"\"";
        winrt::check_bool(CreateProcessW(python.c_str(), command.data(), nullptr, nullptr, TRUE,
            CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT, nullptr, script.parent_path().c_str(), &startup.StartupInfo, &process));
        CloseHandle(process.hThread);
        m_process = process.hProcess;
        m_input = stdinWrite.release();
        m_output = stdoutRead.release();
    }

    JsonObject LocalWechat::Request(JsonObject const& request, std::chrono::seconds timeout)
    {
        try
        {
            if (!m_process)
                Start();
            auto const line = to_string(request.Stringify()) + '\n';
            DWORD written{};
            if (!WriteFile(m_input, line.data(), static_cast<DWORD>(line.size()), &written, nullptr) || written != line.size())
                throw hresult_error(E_FAIL, L"本机组件已退出，请重试。");

            auto const deadline = std::chrono::steady_clock::now() + timeout;
            while (std::chrono::steady_clock::now() < deadline)
            {
                auto const end = m_response.find('\n');
                if (end != std::string::npos)
                {
                    auto const answer = to_hstring(m_response.substr(0, end));
                    m_response.erase(0, end + 1);
                    return JsonObject::Parse(answer);
                }
                DWORD available{};
                if (!PeekNamedPipe(m_output, nullptr, 0, nullptr, &available, nullptr))
                    throw hresult_error(E_FAIL, L"本机组件已退出，请重试。");
                if (!available)
                {
                    Sleep(20);
                    continue;
                }
                char buffer[4096];
                DWORD read{};
                winrt::check_bool(ReadFile(m_output, buffer, (std::min)(available, static_cast<DWORD>(sizeof buffer)), &read, nullptr));
                m_response.append(buffer, read);
                if (m_response.size() > 16 * 1024 * 1024)
                    throw hresult_error(E_FAIL, L"本机组件返回的数据过多。");
            }
            throw hresult_error(E_FAIL, L"本机组件响应超时，请重试。");
        }
        catch (...)
        {
            Stop();
            throw;
        }
    }
}
