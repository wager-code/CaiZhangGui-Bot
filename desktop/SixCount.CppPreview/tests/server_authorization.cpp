#include "PreviewSession.h"

#include <algorithm>
#include <cassert>
#include <chrono>

int main()
{
    using namespace preview;
    using namespace std::chrono_literals;
    auto const a = static_cast<Wechat>(-2);
    auto const b = static_cast<Wechat>(-3);
    TimePoint const now{72h};
    std::vector<WechatProfile> const accounts{{a, L"A", L"account-a"}, {b, L"B", L"account-b"}};
    std::vector<GroupProfile> const rooms{
        {Group::All, a, L"同名群", L"shared@chatroom", true, true},
        {Group::All, a, L"同名群", L"other@chatroom", true, true},
        {Group::All, b, L"同名群", L"shared@chatroom", true, true},
    };
    ServerGroupAuthorization grant{L"shared@chatroom", L"rev-1", false, false, AuthorizationPeriod{now - 1h, now + 1h}, {}};
    Session session(true, true);
    session.ReplaceCatalog(accounts, rooms);
    auto const first = session.Groups()[0].group.key;
    auto const second = session.Groups()[1].group.key;
    auto const backup = session.Groups()[2].group.key;
    auto const state = [&](Group group, TimePoint at) { return session.State(*session.Settings(group), at); };

    assert(state(first, now) == MonitorState::NotAuthorized);
    assert(!session.SetGroupEnabled(first, true));
    assert(!session.EditPeriod(first, PeriodEdit::Set, 31, now));
    assert(!session.ApplyServerAuthorization(L"account-b", {grant}, now + 25s, now));
    assert(!session.ApplyServerAuthorization(L"account-a", {grant}, now, now));
    assert(session.ApplyServerAuthorization(L"account-a", {grant}, now + 25s, now));
    assert(state(first, now) == MonitorState::Disabled);
    assert(state(second, now) == MonitorState::NotAuthorized);

    grant.enabled = true;
    grant.monitoringEpoch = L"monitoring-1";
    assert(session.ApplyServerAuthorization(L"account-a", {grant}, now + 25s, now));
    assert(state(first, now) == MonitorState::Starting);
    session.SetReadState(first, ReadState::Ready);
    session.ReplaceCatalog(accounts, rooms);
    assert(state(first, now) == MonitorState::Monitoring);
    assert(state(first, now + 25s) == MonitorState::AuthorizationUnavailable);
    assert(session.Settings(first)->monitoringEpoch == L"monitoring-1");

    grant.revision = L"rev-2";
    grant.period->expires += 1h;
    assert(session.ApplyServerAuthorization(L"account-a", {grant}, now + 25s, now + 1s));
    assert(session.Settings(first)->authorizationRevision == L"rev-2");
    assert(state(first, now + 1s) == MonitorState::Monitoring);

    grant.monitoringEpoch = L"monitoring-2";
    assert(session.ApplyServerAuthorization(L"account-a", {grant}, now + 25s, now + 2s));
    assert(state(first, now + 2s) == MonitorState::Starting);

    grant.period->expires = now + 27s;
    assert(session.ApplyServerAuthorization(L"account-a", {grant}, now + 30s, now + 26s));
    assert(state(first, now + 27s) == MonitorState::OutsidePeriod);
    grant.period = std::nullopt;
    assert(session.ApplyServerAuthorization(L"account-a", {grant}, now + 30s, now + 27s));
    assert(state(first, now + 27s) == MonitorState::NoPeriod);
    assert(session.Settings(first)->enabled);
    grant.revoked = true;
    assert(session.ApplyServerAuthorization(L"account-a", {grant}, now + 32s, now + 28s));
    assert(state(first, now + 28s) == MonitorState::NotAuthorized);

    session.SelectAccount(session.Accounts()[1].key);
    assert(!session.AuthorizationReady(now + 28s));
    assert(state(backup, now + 28s) == MonitorState::NotAuthorized);
    grant.period = AuthorizationPeriod{now, now + 2h};
    grant.revoked = false;
    assert(session.ApplyServerAuthorization(L"account-b", {grant}, now + 32s, now + 28s));
    assert(state(backup, now + 28s) == MonitorState::Starting);
    assert(session.ClearServerAuthorization());
    assert(state(backup, now + 28s) == MonitorState::NotAuthorized);
    assert(session.Settings(backup)->monitoringEpoch.empty());

    Session restarted(true, true);
    restarted.ReplaceCatalog(accounts, rooms);
    assert(restarted.MonitoringCount(now + 28s) == 0);
    assert(restarted.ApplyServerAuthorization(L"account-a", {grant}, now + 32s, now + 28s));
    assert(restarted.State(restarted.Groups()[0], now + 28s) == MonitorState::Starting);

    Session recovered(true, true);
    recovered.SetServerStopPending(L"account-a", L"shared@chatroom", true);
    auto reordered = accounts;
    std::ranges::reverse(reordered);
    recovered.ReplaceCatalog(reordered, rooms);
    for (auto const& profile : recovered.Accounts())
    {
        recovered.SelectAccount(profile.key);
        assert(recovered.ApplyServerAuthorization(profile.id, {grant}, now + 32s, now + 28s));
        auto const sameRoom = recovered.FindGroups(L"shared@chatroom").front();
        assert(recovered.State(*sameRoom, now + 28s) ==
               (profile.id == L"account-a" ? MonitorState::StopPending : MonitorState::Starting));
    }

    Session stopping(true, true);
    stopping.ReplaceCatalog(accounts, rooms);
    auto const closeRoom = stopping.Groups()[0].group.key;
    auto const otherRoom = stopping.Groups()[1].group.key;
    auto const otherAccountRoom = stopping.Groups()[2].group.key;
    auto const closeState = [&](Group group) { return stopping.State(*stopping.Settings(group), now); };
    auto targetGrant = grant;
    auto otherGrant = grant;
    otherGrant.id = L"other@chatroom";
    assert(stopping.ApplyServerAuthorization(L"account-a", {targetGrant, otherGrant}, now + 30s, now));
    stopping.SetReadState(closeRoom, ReadState::Ready);
    stopping.SetReadState(otherRoom, ReadState::Ready);
    assert(stopping.MonitoringCount(now) == 2);

    stopping.SetServerStopPending(L"account-a", L"shared@chatroom", true);
    assert(closeState(closeRoom) == MonitorState::StopPending);
    assert(stopping.Settings(closeRoom)->enabled && stopping.Settings(closeRoom)->period == targetGrant.period);
    assert(closeState(otherRoom) == MonitorState::Monitoring && stopping.MonitoringCount(now) == 1);

    // A refreshed snapshot may still show the old grant while the change is being retried.
    stopping.ApplyServerAuthorization(L"account-a", {targetGrant, otherGrant}, now + 30s, now);
    stopping.ReplaceCatalog(accounts, rooms);
    assert(closeState(closeRoom) == MonitorState::StopPending);
    stopping.SelectAccount(stopping.Accounts()[1].key);
    assert(stopping.ApplyServerAuthorization(L"account-b", {targetGrant}, now + 30s, now));
    stopping.SetReadState(otherAccountRoom, ReadState::Ready);
    assert(closeState(otherAccountRoom) == MonitorState::Monitoring);
    stopping.SetServerStopPending(L"account-b", L"shared@chatroom", true);
    assert(closeState(otherAccountRoom) == MonitorState::StopPending);
    stopping.SelectAccount(stopping.Accounts()[0].key);
    assert(stopping.ApplyServerAuthorization(L"account-a", {targetGrant, otherGrant}, now + 30s, now));
    assert(closeState(closeRoom) == MonitorState::StopPending);

    // If the change was refused, resuming needs the reader to establish a fresh watch.
    stopping.SetServerStopPending(L"account-a", L"shared@chatroom", false);
    assert(closeState(closeRoom) == MonitorState::Starting);
    stopping.SetReadState(closeRoom, ReadState::Ready);
    stopping.SetServerStopPending(L"account-a", L"shared@chatroom", true);
    targetGrant.period = std::nullopt;
    assert(stopping.ApplyServerAuthorization(L"account-a", {targetGrant, otherGrant}, now + 30s, now));
    stopping.SetServerStopPending(L"account-a", L"shared@chatroom", false);
    assert(closeState(closeRoom) == MonitorState::NoPeriod);

    targetGrant.period = otherGrant.period;
    assert(stopping.ApplyServerAuthorization(L"account-a", {targetGrant, otherGrant}, now + 30s, now));
    stopping.SetReadState(closeRoom, ReadState::Ready);
    stopping.SetServerStopPending(L"account-a", L"shared@chatroom", true);
    targetGrant.enabled = false;
    assert(stopping.ApplyServerAuthorization(L"account-a", {targetGrant, otherGrant}, now + 30s, now));
    stopping.SetServerStopPending(L"account-a", L"shared@chatroom", false);
    assert(closeState(closeRoom) == MonitorState::Disabled);
    stopping.SelectAccount(stopping.Accounts()[1].key);
    assert(stopping.ApplyServerAuthorization(L"account-b", {grant}, now + 30s, now));
    assert(closeState(otherAccountRoom) == MonitorState::StopPending);

    ServerAuthorizationQueue requests;
    ServerAuthorizationQueue::Time const attempt{100s};
    auto query = requests.Next(L"account-a", attempt);
    assert(query && query->account == L"account-a" && !query->change);
    requests.Complete(*query, false, true, attempt);
    assert(requests.Enqueue(L"account-a", {L"shared@chatroom", L"a1", L"first-operation", L"disable"}, true));
    auto retry = requests.Next(L"account-a", attempt + 1s);
    assert(retry && retry->change && retry->change->operationId == L"first-operation");
    requests.Complete(*retry, true, true, attempt + 1s);
    assert(!requests.Next(L"account-a", attempt + 2s));

    requests.Refresh();
    query = requests.Next(L"account-b", attempt + 6s);
    assert(query && query->account == L"account-b" && !query->change);
    requests.Complete(*query, false, true, attempt + 6s);
    retry = requests.Next(L"account-b", attempt + 6s);
    assert(retry && retry->account == L"account-a" && retry->change && retry->change->operationId == L"first-operation");
    requests.Complete(*retry, true, false, attempt + 6s);
    assert(requests.HasChange(L"account-a", L"shared@chatroom") && !requests.HasChange(L"account-b", L"shared@chatroom"));

    assert(requests.Enqueue(L"account-b", {L"shared@chatroom", L"b1", L"second-operation", L"clear"}, true));
    auto change = requests.Next(L"account-b", attempt + 7s);
    assert(change && change->account == L"account-b" && change->change && change->change->operationId == L"second-operation");
    requests.Complete(*change, false, true, attempt + 7s);
    assert(requests.HasChange(L"account-a", L"shared@chatroom") && !requests.HasChange(L"account-b", L"shared@chatroom"));

    assert(!requests.Enqueue(L"account-a", {L"shared@chatroom", L"a1", L"colliding-operation", L"clear"}));
    assert(requests.Enqueue(L"account-a", {L"other@chatroom", L"a2", L"third-operation", L"disable"}));
    assert(!requests.Next(L"account-a", attempt + 7s));
    auto unsaved = requests.NextUnsaved(attempt + 7s);
    assert(unsaved && unsaved->change && unsaved->change->operationId == L"third-operation");
    requests.CompleteSave(*unsaved, true, attempt + 7s);
    auto other = requests.Next(L"account-a", attempt + 7s);
    assert(other && other->change && other->change->operationId == L"third-operation");
    requests.Complete(*other, false, true, attempt + 7s);
    assert(requests.HasChange(L"account-a", L"shared@chatroom") && !requests.HasChange(L"account-a", L"other@chatroom"));

    requests.Refresh();
    query = requests.Next(L"account-a", attempt + 8s);
    assert(query && query->account == L"account-a" && !query->change);
    requests.Refresh();
    requests.Complete(*query, false, false, attempt + 9s);
    query = requests.Next(L"account-b", attempt + 9s);
    assert(query && query->account == L"account-b" && !query->change);

    ServerAuthorizationQueue storage;
    assert(storage.Enqueue(L"account-a", {L"shared@chatroom", L"a1", L"retry-save", L"disable"}));
    unsaved = storage.NextUnsaved(attempt);
    assert(unsaved && unsaved->change && unsaved->change->operationId == L"retry-save");
    storage.CompleteSave(*unsaved, false, attempt);
    assert(!storage.NextUnsaved(attempt + 4s));
    assert(!storage.Next({}, attempt + 5s));
    auto saveRetry = storage.NextUnsaved(attempt + 5s);
    assert(saveRetry && saveRetry->change && saveRetry->change->operationId == L"retry-save");
    storage.CompleteSave(*saveRetry, true, attempt + 5s);
    assert(!storage.NextUnsaved(attempt + 5s));
    change = storage.Next({}, attempt + 5s);
    assert(change && change->change && change->change->operationId == L"retry-save");
}
