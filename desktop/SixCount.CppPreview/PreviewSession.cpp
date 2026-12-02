#include "PreviewSession.h"

#include <algorithm>
#include <cwctype>
#include <iterator>
#include <map>

namespace preview
{
    using namespace std::chrono;
    using namespace std::chrono_literals;
    using enum Group;
    constexpr auto Incoming = Direction::Incoming;
    constexpr auto Outgoing = Direction::Outgoing;

    bool ContainsText(std::wstring_view value, std::wstring_view query)
    {
        auto const equal = [](wchar_t a, wchar_t b) { return std::towlower(a) == std::towlower(b); };
        return query.empty() || !std::ranges::search(value, query, equal).empty();
    }

    constexpr wchar_t Robot[] = L"演示机器人";
    constexpr wchar_t MemberA[] = L"演示成员 A";
    constexpr wchar_t MemberB[] = L"演示成员 B";

    const GroupProfile DemoGroups[] = {
        {First, Wechat::Main, L"测试群", L"demo_room_101@chatroom", true, true},
        {Second, Wechat::Main, L"测试群2", L"demo_room_102@chatroom", true, true},
        {Guest, Wechat::Main, L"演示未授权群", L"demo_room_103@chatroom", false, true},
        {Backup, Wechat::Backup, L"备用测试群", L"demo_room_201@chatroom", true, true},
        {Unreadable, Wechat::Backup, L"暂不可读演示群", L"demo_room_202@chatroom", true, false},
    };

    GroupProfile const& Profile(Group group)
    {
        return DemoGroups[static_cast<int>(group) - 1];
    }

    std::wstring_view Session::GroupName(Group group) const
    {
        auto found = Settings(group);
        return found ? std::wstring_view{found->group.name} : L"全部群聊";
    }

    WechatProfile const* Session::Account(Wechat key) const
    {
        auto found = std::ranges::find(m_accounts, key, &WechatProfile::key);
        return found == m_accounts.end() ? nullptr : &*found;
    }

    std::wstring_view Session::AccountName() const
    {
        auto account = Account(m_account);
        return account ? std::wstring_view{account->name} : L"未选微信账号";
    }

    std::wstring_view DirectionName(Direction direction)
    {
        switch (direction)
        {
        case Incoming: return L"收到";
        case Outgoing: return L"发出";
        default: return L"全部方向";
        }
    }

    std::wstring_view Session::DeliveryName(Message const& message) const
    {
        switch (message.delivery)
        {
        case DeliveryState::WaitingImage: return L"等待取图";
        case DeliveryState::Queued: return L"待补传";
        case DeliveryState::Accepted: return L"已上传";
        case DeliveryState::Rejected: return L"待处理";
        case DeliveryState::Sent: return L"已发出";
        case DeliveryState::SendUnknown: return L"发送待核对";
        case DeliveryState::SendFailed: return L"发送失败";
        default: break;
        }
        if (m_local)
            return L"本机已读取";
        if (message.pending)
            return L"待补传";
        return message.direction == Incoming ? L"已上传" : L"已发出";
    }

    Session::Session(TimePoint now) : m_accounts(std::begin(WechatAccounts), std::end(WechatAccounts))
    {
        auto const period = AuthorizationPeriod{now - 1h, now + days{30}};
        m_groups = {
            {Profile(First), true, period},
            {Profile(Second), true, period},
            {Profile(Guest), false, std::nullopt},
            {Profile(Backup), false, period},
            {Profile(Unreadable), false, period},
        };
        m_messages = {
            {now - 49s, Second, Outgoing, Robot, L"测试回执：已收到总数查询。\n本条回执由演示数据生成。"},
            {now - 51s, Second, Incoming, MemberB, L"总数"},
            {now - 2min, First, Outgoing, Robot, L"测试回执：资料已收录。\n来源：客户端演示\n记录类型：群聊文本"},
            {now - 121s, First, Incoming, MemberA, L"演示资料\n这是用于检查客户端收发记录和日志明细的合成多行消息。\n附件说明：本条记录无附件。"},
            {now - 235s, Second, Outgoing, Robot, L"测试回执：测试群2当前监听正常。"},
            {now - 237s, Second, Incoming, MemberB, L"状态"},
            {now - 375s, First, Outgoing, Robot, L"测试回执：测试群当前监听正常。"},
            {now - 377s, First, Incoming, MemberA, L"状态"},
            {now - 79s, Backup, Outgoing, Robot, L"测试回执：备用测试群此前的演示消息已收录。"},
            {now - 83s, Backup, Incoming, MemberB, L"备用微信历史演示消息。"},
        };
    }

    Session::Session(bool local, bool serverAuthorization) : m_connected(false), m_account(Wechat::None),
        m_local(local), m_serverAuthorization(local && serverAuthorization) {}

    void Session::ReplaceCatalog(std::vector<WechatProfile> accounts, std::vector<GroupProfile> groups)
    {
        for (auto& account : accounts)
        {
            auto const previous = std::ranges::find(m_accounts, account.id, &WechatProfile::id);
            auto const sourceKey = account.key;
            account.key = previous == m_accounts.end() ? static_cast<Wechat>(m_nextAccount++) : previous->key;
            for (auto& group : groups)
                if (group.account == sourceKey)
                    group.account = account.key;
        }

        std::map<std::pair<Wechat, std::wstring_view>, GroupSettings const*> previousGroups;
        for (auto const& old : m_groups)
            previousGroups.emplace(std::pair{old.group.account, std::wstring_view{old.group.id}}, &old);

        std::vector<GroupSettings> settings;
        for (auto& group : groups)
        {
            auto const position = previousGroups.find({group.account, group.id});
            auto const found = position == previousGroups.end() ? nullptr : position->second;
            group.key = found ? found->group.key : static_cast<Group>(m_nextGroup++);
            if (m_serverAuthorization)
                group.authorized = found && found->group.authorized;
            auto const readState = found && found->group.readable && group.readable
                ? found->readState : ReadState::Starting;
            settings.push_back({std::move(group), found && found->enabled,
                                found ? found->period : std::nullopt,
                                readState, found ? found->authorizationRevision : std::wstring{},
                                found ? found->monitoringEpoch : std::wstring{}});
            if (found)
                previousGroups.erase(position);
        }
        // Discovery updates availability. Authorization and logs belong to this login session.
        for (auto const& account : m_accounts)
        {
            if (std::ranges::find(accounts, account.key, &WechatProfile::key) != accounts.end())
                continue;
            auto& retained = accounts.emplace_back(account);
            retained.detected = false;
            retained.ready = false;
        }
        for (auto const& group : m_groups)
        {
            if (!previousGroups.contains({group.group.account, group.group.id}))
                continue;
            auto& retained = settings.emplace_back(group);
            retained.group.readable = false;
            retained.readState = ReadState::Starting;
        }
        m_groups = std::move(settings);
        m_accounts = std::move(accounts);
        if (!Account(m_account))
            m_account = m_accounts.empty() ? Wechat::None : m_accounts.front().key;
        std::erase_if(m_messages, [this](Message const& message) { return !Settings(message.group); });
    }

    void Session::SetReadState(Group group, ReadState state)
    {
        if (auto settings = ActiveGroup(group))
            settings->readState = state;
    }

    void Session::AddLocalMessage(Message message)
    {
        auto const where = std::ranges::lower_bound(m_messages, message.time, std::greater{}, &Message::time);
        m_messages.insert(where, std::move(message));
        if (m_messages.size() > 400)
            m_messages.pop_back();
    }

    void Session::ReplaceUploadHistory(std::vector<Message> messages)
    {
        std::erase_if(m_messages, [this](auto const& message) {
            auto const settings = Settings(message.group);
            return message.delivery != DeliveryState::Local && settings && settings->group.account == m_account;
        });
        for (auto message = messages.rbegin(); message != messages.rend(); ++message)
            AddLocalMessage(std::move(*message));
    }

    int Session::SelectAccount(Wechat account)
    {
        if (m_serverAuthorization && account != m_account)
            ClearServerAuthorization();
        if (m_local)
            for (auto& group : m_groups)
                group.readState = ReadState::Starting;
        m_account = account;
        return m_connected ? FlushPending() : 0;
    }

    GroupSettings const* Session::Settings(Group group) const
    {
        auto found = std::ranges::find_if(m_groups, [=](auto const& settings) { return settings.group.key == group; });
        return found == m_groups.end() ? nullptr : &*found;
    }

    std::vector<GroupSettings const*> Session::FindGroups(std::wstring_view query) const
    {
        std::vector<GroupSettings const*> results;
        std::vector<GroupSettings const*> matchingIds;
        for (auto const& settings : m_groups)
        {
            auto const& group = settings.group;
            if (group.account != m_account)
                continue;
            if (!query.empty() && group.id == query)
                return {&settings};
            auto const matchesId = ContainsText(group.id, query);
            if (!query.empty() && matchesId && group.id.size() == query.size())
                matchingIds.push_back(&settings);
            else if (matchesId || ContainsText(group.name, query))
                results.push_back(&settings);
        }
        if (!matchingIds.empty())
            return matchingIds;
        return results;
    }

    bool Session::HasMessages(Group group) const
    {
        return std::ranges::find(m_messages, group, &Message::group) != m_messages.end();
    }

    GroupSettings* Session::ActiveGroup(Group group)
    {
        auto found = std::ranges::find_if(m_groups, [=, this](auto const& settings) {
            return settings.group.key == group && settings.group.account == m_account && settings.group.authorized;
        });
        return found == m_groups.end() ? nullptr : &*found;
    }

    bool Session::SetGroupEnabled(Group group, bool enabled)
    {
        auto settings = ActiveGroup(group);
        if (m_serverAuthorization || !settings || !settings->group.readable)
            return false;
        settings->enabled = enabled;
        return true;
    }

    bool Session::EditPeriod(Group group, PeriodEdit mode, int count, TimePoint now)
    {
        auto settings = ActiveGroup(group);
        if (m_serverAuthorization || !settings || (m_local && !settings->group.readable))
            return false;
        if (mode == PeriodEdit::Clear)
        {
            settings->period.reset();
            return true;
        }
        if (count < 1 || count > MaxAuthorizationDays)
            return false;

        auto const interval = days{count};
        auto& period = settings->period;
        bool const active = period && period->begins <= now && now < period->expires;
        switch (mode)
        {
        case PeriodEdit::Set:
            period = AuthorizationPeriod{now, now + interval};
            return true;
        case PeriodEdit::Add:
            if (active && period->expires > now + days{MaxAuthorizationDays - count})
                return false;
            period = active ? AuthorizationPeriod{period->begins, period->expires + interval}
                            : AuthorizationPeriod{now, now + interval};
            return true;
        case PeriodEdit::Reduce:
            if (active)
                period->expires = std::max(now, period->expires - interval);
            return true;
        default:
            return false;
        }
    }

    bool ServerAuthorizationQueue::Enqueue(std::wstring const& account, ServerAuthorizationChange change, bool saved)
    {
        auto key = std::make_pair(account, change.groupId);
        return m_changes.try_emplace(std::move(key), PendingChange{std::move(change), std::nullopt, saved}).second;
    }

    std::optional<ServerAuthorizationRequest> ServerAuthorizationQueue::NextUnsaved(Time now) const
    {
        for (auto const& [key, entry] : m_changes)
            if (!entry.saved && (!entry.retryAfter || *entry.retryAfter <= now))
                return ServerAuthorizationRequest{key.first, entry.change};
        return std::nullopt;
    }

    void ServerAuthorizationQueue::CompleteSave(ServerAuthorizationRequest const& request, bool ready, Time now)
    {
        auto const& change = *request.change;
        auto found = m_changes.find({request.account, change.groupId});
        if (found == m_changes.end() || found->second.change.operationId != change.operationId)
            return;
        found->second.saved = ready;
        found->second.retryAfter = ready ? std::nullopt : std::optional{now + 5s};
    }

    std::optional<ServerAuthorizationRequest> ServerAuthorizationQueue::Next(std::wstring_view queryAccount, Time now) const
    {
        if (!queryAccount.empty() && (!m_nextQuery || now >= *m_nextQuery))
            return ServerAuthorizationRequest{std::wstring{queryAccount}, std::nullopt};

        auto earliest = m_changes.end();
        for (auto change = m_changes.begin(); change != m_changes.end(); ++change)
        {
            auto const retry = change->second.retryAfter;
            if (change->second.saved && (!retry || *retry <= now) &&
                (earliest == m_changes.end() || retry < earliest->second.retryAfter))
                earliest = change;
        }
        if (earliest == m_changes.end())
            return std::nullopt;
        return ServerAuthorizationRequest{earliest->first.first, earliest->second.change};
    }

    void ServerAuthorizationQueue::Complete(ServerAuthorizationRequest const& request, bool retry, bool activeAccount, Time now)
    {
        if (!request.change)
        {
            if (activeAccount)
                m_nextQuery = now + 5s;
            return;
        }
        auto found = m_changes.find({request.account, request.change->groupId});
        if (found == m_changes.end() || found->second.change.operationId != request.change->operationId)
            return;
        if (retry)
            found->second.retryAfter = now + 5s;
        else
            m_changes.erase(found);
    }

    void Session::SetServerStopPending(std::wstring const& account, std::wstring const& room, bool pending)
    {
        if (!m_serverAuthorization)
            return;
        if (!pending)
            m_serverStopsPending.erase({account, room});
        else if (m_serverStopsPending.emplace(account, room).second)
        {
            auto const group = std::ranges::find_if(m_groups, [&](auto const& settings) {
                auto const profile = Account(settings.group.account);
                return profile && profile->id == account && settings.group.id == room;
            });
            if (group != m_groups.end())
                group->readState = ReadState::Starting;
        }
    }

    bool Session::ApplyServerAuthorization(std::wstring_view account, std::vector<ServerGroupAuthorization> const& grants,
                                           TimePoint deadline, TimePoint now)
    {
        auto profile = Account(m_account);
        if (!m_serverAuthorization || !profile || !profile->ready || profile->id != account || deadline <= now)
            return false;

        bool changed = !AuthorizationReady(now);
        m_authorizationDeadline = deadline;
        m_authorizationVerifiedAt = now;
        std::map<std::wstring_view, ServerGroupAuthorization const*> byId;
        for (auto const& grant : grants)
            if (!grant.revoked && !grant.revision.empty())
                byId.emplace(grant.id, &grant);
        for (auto& settings : m_groups)
        {
            if (settings.group.account != m_account)
                continue;
            auto const found = byId.find(settings.group.id);
            auto const grant = found == byId.end() ? nullptr : found->second;
            bool const enabled = grant && grant->enabled;
            auto const period = grant ? grant->period : std::nullopt;
            auto const revision = grant ? grant->revision : std::wstring{};
            auto const epoch = grant ? grant->monitoringEpoch : std::wstring{};
            bool const scopeChanged = settings.monitoringEpoch != epoch ||
                (epoch.empty() && settings.authorizationRevision != revision);
            changed |= settings.group.authorized != (grant != nullptr) || settings.enabled != enabled ||
                       settings.period != period || settings.authorizationRevision != revision || scopeChanged;
            settings.group.authorized = grant != nullptr;
            settings.enabled = enabled;
            settings.period = period;
            settings.authorizationRevision = revision;
            settings.monitoringEpoch = epoch;
            if (!enabled || scopeChanged)
                settings.readState = ReadState::Starting;
        }
        return changed;
    }

    bool Session::ClearServerAuthorization()
    {
        if (!m_serverAuthorization || !m_authorizationDeadline)
            return false;
        m_authorizationDeadline.reset();
        m_authorizationVerifiedAt = {};
        for (auto& settings : m_groups)
        {
            if (settings.group.account != m_account)
                continue;
            settings.group.authorized = false;
            settings.enabled = false;
            settings.period.reset();
            settings.authorizationRevision.clear();
            settings.monitoringEpoch.clear();
            settings.readState = ReadState::Starting;
        }
        return true;
    }

    MonitorState Session::State(GroupSettings const& settings, TimePoint now) const
    {
        if (!settings.group.authorized)
            return MonitorState::NotAuthorized;
        if (m_serverAuthorization && !AuthorizationReady(now))
            return MonitorState::AuthorizationUnavailable;
        if (!settings.group.readable)
            return MonitorState::Unreadable;
        if (!settings.enabled)
            return MonitorState::Disabled;
        if (!settings.period)
            return MonitorState::NoPeriod;
        if (now < settings.period->begins || now >= settings.period->expires)
            return MonitorState::OutsidePeriod;
        if (settings.group.account != m_account)
            return MonitorState::InactiveAccount;
        if (m_paused)
            return MonitorState::Paused;
        auto const profile = m_serverStopsPending.empty() ? nullptr : Account(settings.group.account);
        if (profile && m_serverStopsPending.contains({profile->id, settings.group.id}))
            return MonitorState::StopPending;
        if (m_local && settings.readState != ReadState::Ready)
            return settings.readState == ReadState::Retrying ? MonitorState::Retrying : MonitorState::Starting;
        return MonitorState::Monitoring;
    }

    int Session::MonitoringCount(TimePoint now) const
    {
        return static_cast<int>(std::ranges::count_if(m_groups, [&](auto const& group) {
            return State(group, now) == MonitorState::Monitoring;
        }));
    }

    int Session::PendingCount() const
    {
        return static_cast<int>(std::ranges::count_if(m_messages, [this](auto const& row) {
            auto group = Settings(row.group);
            return row.pending && group && group->group.account == m_account;
        }));
    }

    std::vector<Message> Session::Find(Group group, Direction direction, std::wstring_view query) const
    {
        std::vector<Message> matches;
        std::ranges::copy_if(m_messages, std::back_inserter(matches), [=, this](Message const& row)
        {
            auto settings = Settings(row.group);
            return settings && settings->group.account == m_account &&
                   (group == Group::All || row.group == group) &&
                   (direction == Direction::All || row.direction == direction) &&
                   (ContainsText(row.body, query) || ContainsText(row.sender, query));
        });
        return matches;
    }

    int Session::ToggleConnection(TimePoint now)
    {
        m_connected = !m_connected;
        return m_connected ? FlushPending() : QueueOfflineSamples(now);
    }

    int Session::ToggleListening(TimePoint now)
    {
        m_paused = !m_paused;
        return !m_local && !m_paused && !m_connected ? QueueOfflineSamples(now) : 0;
    }

    int Session::FlushPending()
    {
        int uploaded = 0;
        for (auto& row : m_messages)
        {
            if (row.pending && Profile(row.group).account == m_account)
            {
                row.pending = false;
                ++uploaded;
            }
        }
        return uploaded;
    }

    int Session::QueueOfflineSamples(TimePoint now)
    {
        std::vector<Message> samples;
        for (auto const& group : m_groups)
        {
            if (State(group, now) == MonitorState::Monitoring)
                samples.push_back({now, group.group.key, Incoming, MemberA, L"断线演示：此群离线收到一条文本。", true});
        }
        m_messages.insert(m_messages.begin(), samples.begin(), samples.end());
        return static_cast<int>(samples.size());
    }
}
