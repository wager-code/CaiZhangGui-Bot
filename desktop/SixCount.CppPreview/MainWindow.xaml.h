#pragma once

#include "MainWindow.g.h"
#include "PreviewSession.h"
#include "LocalWechat.h"

#include <map>
#include <memory>
#include <optional>
#include <utility>

namespace winrt::SixCountCppPreview::implementation
{
    struct MainWindow : MainWindowT<MainWindow>
    {
        void Setup();

        void FocusLogin(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void FillDemo(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void Login(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void LoginKey(IInspectable const&, Microsoft::UI::Xaml::Input::KeyRoutedEventArgs const&);
        fire_and_forget ShowCaptureSetup(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget Logout(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ShowAll(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ShowAccounts(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ShowGroups(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ShowLab(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ShowHistory(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ShowNumberBoards(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void QueryNumberBoards(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ChangeBoardCustomer(IInspectable const&, Microsoft::UI::Xaml::Controls::SelectionChangedEventArgs const&);
        void ChangeBoardRisk(IInspectable const&, Microsoft::UI::Xaml::Controls::SelectionChangedEventArgs const&);
        void ShowCombinations(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ShowRecipients(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void QueryRecipients(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ChangeCashDay(IInspectable const&, Microsoft::UI::Xaml::Controls::TextChangedEventArgs const&);
        void ChangeCashFilter(IInspectable const&, Microsoft::UI::Xaml::Controls::SelectionChangedEventArgs const&);
        void TurnCashPage(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void AddRecipientCash(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void QueryCombinations(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void TurnCombinationPage(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ChangeComboDate(IInspectable const&, Microsoft::UI::Xaml::Controls::TextChangedEventArgs const&);
        void ChangeComboFilter(IInspectable const&, Microsoft::UI::Xaml::Controls::SelectionChangedEventArgs const&);
        void QueryHistory(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void MoreHistory(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ExportHistory(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void CancelAmend(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void FillLabExample(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget ImportLabImage(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void PreviewLab(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void TurnLabPreviewPage(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void CommitLab(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void GenerateLab(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget OpenSettlementImages(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void DrawLab(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget ReadSharedData(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget CheckPortableUpdate(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget OpenLedgerPortal(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget SaveLabImages(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void LabChanged(IInspectable const&, Microsoft::UI::Xaml::Controls::SelectionChangedEventArgs const&);
        void LabInputChanged(IInspectable const&, Microsoft::UI::Xaml::Controls::TextChangedEventArgs const&);
        void RefreshAccounts(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ChangeFilter(IInspectable const&, Microsoft::UI::Xaml::Controls::SelectionChangedEventArgs const&);
        void SearchLog(IInspectable const&, Microsoft::UI::Xaml::Controls::TextChangedEventArgs const&);
        void ClearLogFilters(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ToggleConnection(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        void ToggleListening(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);
        fire_and_forget ShowQueueAudit(IInspectable const&, Microsoft::UI::Xaml::RoutedEventArgs const&);

    private:
        enum class Page { Runtime, Accounts, Groups, Lab, History, NumberBoards, Combinations, Recipients };
        struct DraftRevision { int id; int revision; };
        struct LabEntry { hstring raw; hstring customer; hstring day; int region; };
        struct OrderDetailView;

        void SetupTitleBar();
        void SizeWindow();
        Microsoft::UI::Xaml::Style ViewStyle(hstring const& name);
        void StyleDialog(Microsoft::UI::Xaml::Controls::ContentDialog const& dialog,
            hstring const& title, hstring const& iconGlyph, hstring const& subtitle);
        void ApplyCardShadows();
        fire_and_forget AttemptLogin();
        void EnterWorkbench(hstring const& account, bool local);
        void SetLoginBusy(bool busy);
        fire_and_forget LoadConnectionSetup();
        static Windows::Foundation::IAsyncOperation<Windows::Data::Json::JsonObject>
            RequestConnectionSetup(Windows::Data::Json::JsonObject request);
        void ApplyConnectionSetup(Windows::Data::Json::JsonObject const& result);
        bool HasCaptureSetup() const;
        bool IsCaptureAccount(hstring const& account) const;
        fire_and_forget CheckDesktopSession();
        void SetSharedBusy(bool busy);
        void Navigate(Page page);
        void SelectWechat(preview::Wechat account);
        void UpdateGroupChoices();
        void RenderAccounts();
        void RenderGroups();
        void UpdateGroupIndicators(preview::TimePoint now);
        void RenderState(hstring const& activity = {}, preview::TimePoint now = preview::Clock::now());
        void RenderLog();
        void ResetLogFilters();
        void UpdateShortcutSelection();
        void InvalidateLabDraft();
        void SetLabPreviewPage(int page, int pages);
        void SetLabBusy(bool busy);
        fire_and_forget RunLab(hstring operation, int detailPage = 0, hstring imageKind = {}, hstring customer = {});
        fire_and_forget RunLedgerPage(Windows::Data::Json::JsonObject request);
        Windows::Data::Json::JsonObject HistoryRequest(hstring const& operation);
        void ClearNumberBoards();
        void ApplyNumberBoards(Windows::Data::Json::JsonObject const& board);
        void RenderBoardRisk();
        void RequestCombinations(int offset);
        void ApplyCombinations(Windows::Data::Json::JsonObject const& board);
        void ClearCombinations();
        void RequestRecipients(int page = 0);
        void ClearRecipients();
        void ApplyRecipientBoard(Windows::Data::Json::JsonObject const& board);
        void UpdateCashActions();
        fire_and_forget EditRecipientCash(Windows::Data::Json::JsonObject board, int recordId);
        fire_and_forget PresentOrder(Windows::Data::Json::JsonObject order);
        fire_and_forget ReadOrderDetailPage(std::shared_ptr<OrderDetailView> view, int page);
        fire_and_forget ShowTrialTransfers(hstring day, int id);
        Windows::Foundation::IAsyncOperation<hstring> EditTrialTransfer(Windows::Data::Json::JsonObject board, bool revoke);
        Windows::Foundation::IAsyncOperation<Windows::Data::Json::JsonObject> RequestTrialLedger(Windows::Data::Json::JsonObject request);
        void SetLabAmend(std::optional<DraftRevision> order);
        Microsoft::UI::Xaml::FrameworkElement CopyableId(hstring const& id, hstring const& label, bool wrap = false);
        void RefreshLocalWechat();
        void SyncLocalWatches(preview::TimePoint now);
        fire_and_forget PollLocalWechat();
        void ApplyLocalCatalog(Windows::Data::Json::JsonObject const& reply);
        void ApplyLocalPoll(Windows::Data::Json::JsonObject const& reply);
        bool CanChangeServerGroup(preview::Group group, bool disabling = false) const;
        bool QueueServerGroupChange(preview::Group group, hstring const& operation, int value);
        fire_and_forget SaveServerAuthorizationChanges();
        fire_and_forget SyncServerAuthorization();
        fire_and_forget SyncUploadQueue();
        Microsoft::UI::Xaml::Controls::Grid MakeLogRow(preview::Message const& message);
        fire_and_forget ShowDetails(preview::Message message);
        fire_and_forget EditGroupPeriod(preview::Group group);

        std::optional<preview::Session> m_session;
        std::shared_ptr<preview::LocalWechat> m_desktopSource;
        bool m_loginBusy = false;
        bool m_newDeployment = false;
        bool m_desktopBound = false;
        std::chrono::steady_clock::time_point m_nextDesktopCheck{};
        bool m_setupBusy = false;
        Windows::Data::Json::JsonObject m_setupProfile{nullptr};
        bool m_sharedBusy = false;
        Page m_page = Page::Runtime;
        std::vector<preview::Group> m_logGroups;
        std::vector<std::pair<preview::Group, Microsoft::UI::Xaml::Controls::TextBlock>> m_groupIndicators;
        std::size_t m_groupPage = 0;
        std::optional<preview::TimePoint> m_nextExpiry;
        Microsoft::UI::Dispatching::DispatcherQueueTimer m_periodTimer{nullptr};
        bool m_updatingGroups = false;
        bool m_compactSidebar = false;
        std::shared_ptr<preview::LocalWechat> m_localWechat;
        std::map<preview::Group, int> m_localWatches;
        int m_nextWatch = 1;
        bool m_localBusy = false;
        bool m_localDiscover = false;
        bool m_localOffline = false;
        bool m_localHadWatches = false;
        bool m_accountRefreshBusy = false;
        std::shared_ptr<preview::LocalWechat> m_authorizationSource;
        std::shared_ptr<preview::LocalWechat> m_authorizationJournal;
        preview::ServerAuthorizationQueue m_authorizationQueue;
        std::chrono::steady_clock::time_point m_nextAuthorizationRestore{};
        bool m_authorizationRestored = false;
        bool m_authorizationBusy = false;
        bool m_authorizationJournalBusy = false;
        bool m_authorizationOnline = false;
        hstring m_authorizationLabel;
        std::shared_ptr<preview::LocalWechat> m_uploadSource;
        std::shared_ptr<preview::LocalWechat> m_queueAuditSource;
        std::chrono::steady_clock::time_point m_nextUploadPoll{};
        hstring m_uploadVersion;
        hstring m_uploadStatus;
        int m_uploadPending = 0;
        int m_uploadRejected = 0;
        bool m_uploadBusy = false;
        bool m_replyEnabled = false;
        std::shared_ptr<preview::LocalWechat> m_labSource;
        hstring m_labDraft;
        int m_labPreviewPage = 0;
        int m_labPreviewPages = 0;
        std::vector<hstring> m_labImagePaths;
        hstring m_labImageName;
        bool m_labBusy = false;
        std::optional<DraftRevision> m_labEditing;
        std::optional<LabEntry> m_labEntryBeforeAmend;
        Windows::Data::Json::JsonObject m_historyFilter{nullptr};
        int m_historyNext = 0;
        Windows::Data::Json::JsonObject m_boardData{nullptr};
        bool m_settingBoardCustomer = false;
        bool m_settingComboFilters = false;
        std::vector<hstring> m_comboPlayKeys;
        int m_comboPrevious = -1;
        int m_comboNext = -1;
        Windows::Data::Json::JsonObject m_cashBoard{nullptr};
        bool m_updatingCashFilters = false;
        hstring m_cashFeedback;
    };
}

namespace winrt::SixCountCppPreview::factory_implementation
{
    struct MainWindow : MainWindowT<MainWindow, implementation::MainWindow> {};
}
