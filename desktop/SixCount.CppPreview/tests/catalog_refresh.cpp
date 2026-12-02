#include "PreviewSession.h"

#include <cassert>
#include <chrono>

int main()
{
    using namespace preview;
    using namespace std::chrono_literals;
    auto const a = static_cast<Wechat>(-2);
    auto const b = static_cast<Wechat>(-3);
    auto const c = static_cast<Wechat>(-4);
    TimePoint const now{72h};
    Session session(true);

    WechatProfile const accountA{a, L"A", L"fixture-a"};
    WechatProfile const accountB{b, L"B", L"fixture-b"};
    WechatProfile const accountC{c, L"C", L"fixture-c"};
    GroupProfile const one{Group::All, a, L"同名群", L"shared-room", true, true};
    GroupProfile const two{Group::All, a, L"同名群", L"second-room", true, true};
    GroupProfile const other{Group::All, b, L"同名群", L"shared-room", true, true};
    GroupProfile const newcomer{Group::All, c, L"同名群", L"shared-room", true, true};
    session.ReplaceCatalog({accountA, accountB}, {one, two, other});
    auto const keyA = session.Accounts()[0].key;
    auto const keyB = session.Accounts()[1].key;
    auto const first = session.Groups()[0].group.key;
    auto const second = session.Groups()[1].group.key;
    auto const backup = session.Groups()[2].group.key;
    auto const state = [&](Group group, TimePoint time = {}) {
        return session.State(*session.Settings(group), time == TimePoint{} ? now : time);
    };

    assert(state(first) == MonitorState::Disabled && state(second) == MonitorState::Disabled);
    assert(session.SetGroupEnabled(second, true));
    assert(state(second) == MonitorState::NoPeriod);
    assert(session.FindGroups(L"同名群").size() == 2);
    auto const byId = session.FindGroups(L"SECOND-ROOM");
    assert(byId.size() == 1 && byId.front()->group.key == second);
    assert(session.FindGroups(L"absent").empty());

    for (auto const group : {first, second})
    {
        assert(session.EditPeriod(group, PeriodEdit::Set, 1, now));
        assert(session.SetGroupEnabled(group, true));
        session.SetReadState(group, ReadState::Ready);
        session.AddLocalMessage({now, group, Direction::Incoming, L"fixture", L"message from account A"});
    }
    session.SelectAccount(keyB);
    auto const fromBackup = session.FindGroups(L"shared-room");
    assert(fromBackup.size() == 1 && fromBackup.front()->group.key == backup);
    session.AddLocalMessage({now, backup, Direction::Outgoing, L"fixture", L"message from account B"});
    session.SelectAccount(keyA);
    assert(session.Find(Group::All, Direction::All).size() == 2);

    session.ReplaceCatalog({}, {});
    assert(session.ActiveAccount() == keyA);
    assert(session.Accounts().size() == 2);
    assert(!session.Account(keyA)->ready && !session.Account(keyB)->ready);
    assert(!session.Account(keyA)->detected && !session.Account(keyB)->detected);
    assert(state(first) == MonitorState::Unreadable && state(second) == MonitorState::Unreadable);
    assert(session.MonitoringCount(now) == 0);
    assert(!session.SetGroupEnabled(first, false));
    assert(!session.EditPeriod(first, PeriodEdit::Clear, 0, now));
    assert(session.Find(Group::All, Direction::All).size() == 2);

    auto detectedWithoutReader = accountA;
    detectedWithoutReader.ready = false;
    session.ReplaceCatalog({detectedWithoutReader}, {});
    assert(session.Account(keyA)->detected && !session.Account(keyA)->ready);
    assert(state(first) == MonitorState::Unreadable && state(second) == MonitorState::Unreadable);
    assert(session.Find(second, Direction::Incoming).size() == 1);

    session.ReplaceCatalog({accountA}, {one});
    assert(session.Account(keyA)->ready && !session.Account(keyB)->ready);
    assert(session.Account(keyA)->detected && !session.Account(keyB)->detected);
    assert(state(first) == MonitorState::Starting);
    assert(state(second) == MonitorState::Unreadable);
    session.SetReadState(first, ReadState::Ready);
    assert(session.MonitoringCount(now) == 1);

    session.ReplaceCatalog({accountC, accountB, accountA}, {newcomer, other, one, two});
    assert(session.ActiveAccount() == keyA);
    assert(state(first) == MonitorState::Monitoring);
    assert(state(second) == MonitorState::Starting);
    assert(state(second, now + 24h) == MonitorState::OutsidePeriod);
    session.SetReadState(second, ReadState::Ready);
    assert(session.MonitoringCount(now) == 2);

    session.SelectAccount(keyB);
    auto const backupMessages = session.Find(Group::All, Direction::All);
    assert(backupMessages.size() == 1 && backupMessages[0].group == backup);
    assert(state(backup) == MonitorState::Disabled);
    session.SelectAccount(session.Accounts()[0].key);
    assert(session.Find(Group::All, Direction::All).empty());
    assert(session.MonitoringCount(now) == 0);

    Session search(true);
    GroupProfile const misleadingName{Group::All, a, L"SECOND-ROOM", L"third-room", true, true};
    GroupProfile const sameIdInOtherAccount{Group::All, b, L"异账号同 ID 群", L"second-room", true, true};
    search.ReplaceCatalog({accountA, accountB}, {misleadingName, two, sameIdInOtherAccount});
    auto const exact = search.FindGroups(L"SECOND-ROOM");
    assert(exact.size() == 1 && exact.front()->group.id == L"second-room");
    assert(search.FindGroups(L"second").size() == 2);
    search.SelectAccount(search.Accounts()[1].key);
    auto const backupExact = search.FindGroups(L"SECOND-ROOM");
    assert(backupExact.size() == 1 && backupExact.front()->group.name == L"异账号同 ID 群");

    auto casedId = two;
    casedId.id = L"Second-room";
    search.ReplaceCatalog({accountA, accountB}, {misleadingName, two, casedId, sameIdInOtherAccount});
    search.SelectAccount(search.Accounts()[0].key);
    auto const copiedId = search.FindGroups(casedId.id);
    assert(copiedId.size() == 1 && copiedId.front()->group.id == casedId.id);
    assert(search.FindGroups(L"SECOND-ROOM").size() == 2);
}
