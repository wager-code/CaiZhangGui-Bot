#pragma once

#include <chrono>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace preview
{
    enum class Wechat { None = -1, Main, Backup };
    enum class Group { All, First, Second, Guest, Backup, Unreadable };
    enum class Direction { All, Incoming, Outgoing };
    enum class DeliveryState { Local, WaitingImage, Queued, Accepted, Rejected, Sent, SendUnknown, SendFailed };
    enum class PeriodEdit { Set, Add, Reduce, Clear };
    enum class ReadState { Starting, Ready, Retrying };
    enum class MonitorState { NotAuthorized, AuthorizationUnavailable, Unreadable, Disabled, NoPeriod, OutsidePeriod, InactiveAccount, Paused, StopPending, Starting, Retrying, Monitoring };

    using Clock = std::chrono::system_clock;
    using TimePoint = Clock::time_point;

    inline constexpr std::wstring_view DemoAccount = L"demo";
    inline constexpr std::wstring_view DemoPassword = L"demo123";
    inline constexpr int MaxAuthorizationDays = 36500;

    struct WechatProfile
    {
        Wechat key;
        std::wstring name;
        std::wstring id;
        bool ready = true;
        bool detected = true;
    };

    inline const WechatProfile WechatAccounts[] = {
        {Wechat::Main, L"演示微信 A", L"wxid_demo_robot_a"},
        {Wechat::Backup, L"演示微信 B", L"wxid_demo_robot_b"},
    };

    struct AuthorizationPeriod
    {
        TimePoint begins;
        TimePoint expires;
        bool operator==(AuthorizationPeriod const&) const = default;
    };

    struct ServerGroupAuthorization
    {
        std::wstring id;
        std::wstring revision;
        bool enabled;
        bool revoked;
        std::optional<AuthorizationPeriod> period;
        std::wstring monitoringEpoch;
    };

    struct ServerAuthorizationChange
    {
        std::wstring groupId;
        std::wstring revision;
        std::wstring operationId;
        std::wstring operation;
        int days = 0;

        bool StopsMonitoring() const { return operation == L"disable" || operation == L"clear"; }
    };

    struct ServerAuthorizationRequest
    {
        std::wstring account;
        std::optional<ServerAuthorizationChange> change;
    };

    class ServerAuthorizationQueue
    {
    public:
        using Time = std::chrono::steady_clock::time_point;

        bool HasChange(std::wstring const& account, std::wstring const& group) const { return m_changes.contains({account, group}); }
        bool Enqueue(std::wstring const& account, ServerAuthorizationChange change, bool saved = false);
        std::optional<ServerAuthorizationRequest> NextUnsaved(Time now) const;
        void CompleteSave(ServerAuthorizationRequest const& request, bool ready, Time now);
        std::optional<ServerAuthorizationRequest> Next(std::wstring_view queryAccount, Time now) const;
        void Complete(ServerAuthorizationRequest const& request, bool retry, bool activeAccount, Time now);
        void Refresh() { m_nextQuery.reset(); }

    private:
        struct PendingChange
        {
            ServerAuthorizationChange change;
            std::optional<Time> retryAfter;
            bool saved;
        };

        std::map<std::pair<std::wstring, std::wstring>, PendingChange> m_changes;
        std::optional<Time> m_nextQuery;
    };

    struct GroupProfile
    {
        Group key;
        Wechat account;
        std::wstring name;
        std::wstring id;
        bool authorized;
        bool readable;
    };

    struct GroupSettings
    {
        GroupProfile group;
        bool enabled = false;
        std::optional<AuthorizationPeriod> period;
        ReadState readState = ReadState::Starting;
        std::wstring authorizationRevision;
        std::wstring monitoringEpoch;
    };

    struct Message
    {
        TimePoint time;
        Group group;
        Direction direction;
        std::wstring sender;
        std::wstring body;
        bool pending = false;
        DeliveryState delivery = DeliveryState::Local;
        std::wstring deliveryReason;
    };

    std::wstring_view DirectionName(Direction direction);

    class Session
    {
    public:
        explicit Session(TimePoint now = Clock::now());
        explicit Session(bool local, bool serverAuthorization = false);

        bool Local() const noexcept { return m_local; }
        bool UsesServerAuthorization() const noexcept { return m_serverAuthorization; }
        std::optional<TimePoint> AuthorizationDeadline() const noexcept { return m_authorizationDeadline; }
        TimePoint AuthorizationVerifiedAt() const noexcept { return m_authorizationVerifiedAt; }
        bool AuthorizationReady(TimePoint now) const noexcept { return m_authorizationDeadline && now < *m_authorizationDeadline; }
        bool Connected() const noexcept { return m_connected; }
        bool Paused() const noexcept { return m_paused; }
        Wechat ActiveAccount() const noexcept { return m_account; }
        std::vector<WechatProfile> const& Accounts() const noexcept { return m_accounts; }
        WechatProfile const* Account(Wechat key) const;
        std::wstring_view AccountName() const;
        std::vector<GroupSettings> const& Groups() const noexcept { return m_groups; }
        std::wstring_view GroupName(Group group) const;
        std::wstring_view DeliveryName(Message const& message) const;
        void ReplaceCatalog(std::vector<WechatProfile> accounts, std::vector<GroupProfile> groups);
        void SetReadState(Group group, ReadState state);
        void AddLocalMessage(Message message);
        void ReplaceUploadHistory(std::vector<Message> messages);
        int SelectAccount(Wechat account);
        GroupSettings const* Settings(Group group) const;
        std::vector<GroupSettings const*> FindGroups(std::wstring_view query) const;
        bool HasMessages(Group group) const;
        bool SetGroupEnabled(Group group, bool enabled);
        bool EditPeriod(Group group, PeriodEdit mode, int days, TimePoint now);
        void SetServerStopPending(std::wstring const& account, std::wstring const& room, bool pending);
        bool ApplyServerAuthorization(std::wstring_view account, std::vector<ServerGroupAuthorization> const& grants,
                                      TimePoint deadline, TimePoint now);
        bool ClearServerAuthorization();
        MonitorState State(GroupSettings const& group, TimePoint now) const;
        int MonitoringCount(TimePoint now) const;
        int PendingCount() const;
        std::vector<Message> Find(Group group, Direction direction, std::wstring_view query = {}) const;
        int ToggleConnection(TimePoint now);
        int ToggleListening(TimePoint now);

    private:
        GroupSettings* ActiveGroup(Group group);
        int QueueOfflineSamples(TimePoint now);
        int FlushPending();

        bool m_connected = true;
        bool m_paused = false;
        Wechat m_account = Wechat::Main;
        std::vector<GroupSettings> m_groups;
        std::vector<Message> m_messages;
        std::vector<WechatProfile> m_accounts;
        bool m_local = false;
        bool m_serverAuthorization = false;
        std::set<std::pair<std::wstring, std::wstring>> m_serverStopsPending;
        std::optional<TimePoint> m_authorizationDeadline;
        TimePoint m_authorizationVerifiedAt{};
        int m_nextAccount = 2;
        int m_nextGroup = 6;
    };
}
