import SwiftUI

/// Bots roster (coordinator first, like the web sidebar).
///
/// **One thread per bot.** Tapping a bot opens its single endless thread,
/// named by `bot.sessionId` (`projects.main_session_id`) and resolved
/// server-side by `SessionStore.main_session_for_bot`. The persona/archive
/// screen is one long-press away.
struct BotsView: View {
    @Environment(ServerStore.self) private var servers
    @Binding var openSessionId: String?

    @State private var bots: [Bot] = []
    @State private var sessions: [SessionSummary] = []
    @State private var error: String?
    @State private var deepLinkBot: Bot?

    /// Distinct navigation values so bot-tap (chat) and history don't collide.
    struct BotChatLaunch: Hashable { let bot: Bot }
    struct BotHistory: Hashable { let bot: Bot }

    var body: some View {
        NavigationStack {
            List {
                if let error {
                    Section { ErrorBanner(message: error) }
                }
                Section {
                    ForEach(bots) { bot in
                        NavigationLink(value: BotChatLaunch(bot: bot)) {
                            BotRow(bot: bot)
                        }
                        .contextMenu {
                            NavigationLink(value: BotHistory(bot: bot)) {
                                Label("Persona & archive", systemImage: "person.text.rectangle")
                            }
                        }
                    }
                } footer: {
                    if let status = servers.activeStatus {
                        Text("Connected to \(status.machineName ?? "server") · Nexus \(status.version ?? "")")
                    }
                }
            }
            .overlay {
                if bots.isEmpty && error == nil {
                    ProgressView().controlSize(.large)
                }
            }
            .navigationTitle("Bots")
            .refreshable { await load() }
            .navigationDestination(for: BotChatLaunch.self) { launch in
                ChatView(bot: launch.bot, sessionId: threadId(for: launch.bot))
            }
            .navigationDestination(for: BotHistory.self) { entry in
                BotDetailView(bot: entry.bot, sessions: sessions(for: entry.bot))
            }
            .navigationDestination(for: SessionSummary.self) { session in
                ChatView(bot: bot(for: session), sessionId: session.id)
            }
            .navigationDestination(item: $deepLinkBot) { bot in
                ChatView(bot: bot, sessionId: openSessionId)
            }
            .onChange(of: openSessionId) { _, newValue in
                guard let newValue else { return }
                deepLinkBot = bots.first(where: { $0.isCoordinator })
                openSessionId = nil
            }
            .task { await load() }
        }
    }

    private func bot(for session: SessionSummary) -> Bot? {
        if let pid = session.projectId, pid != "main" {
            return bots.first(where: { $0.id == pid })
        }
        return bots.first(where: { $0.isCoordinator }) ?? bots.first(where: { $0.id == "main" })
    }

    /// The bot's one endless thread.
    ///
    /// `bot.sessionId` (`projects.main_session_id`, carried on `GET /bots`) is
    /// authoritative for every bot, the coordinator included — it used to be
    /// consulted only for the coordinator and everyone else got "the newest
    /// session with a matching project_id", which is a guess that happens to
    /// agree most of the time because that is also what
    /// `main_session_for_bot` adopts when the pointer is missing.
    ///
    /// `nil` means the bot has never been opened: `ChatView` then posts
    /// without a session id and with `project_id`, and the store resolves
    /// (and records) the thread on the first turn. Never mint one here — a
    /// client-side id is how the Chrome panel used to give one bot a chat per
    /// browser tab.
    private func threadId(for bot: Bot) -> String? {
        if let sid = bot.sessionId, !sid.isEmpty { return sid }
        // Only the coordinator has a fallback: its master session is a config
        // value and its unprojected chats are still plural.
        guard bot.isCoordinator || bot.id == "main" else { return nil }
        return sessions(for: bot).first?.id
    }

    /// Sessions belonging to a bot — the archive listing, not a chat picker.
    /// The coordinator owns both unprojected chats (project_id NULL) and
    /// chats stamped "main".
    private func sessions(for bot: Bot) -> [SessionSummary] {
        if bot.isCoordinator || bot.id == "main" {
            var seen = Set<String>()
            return sessions.filter { session in
                let owns = session.projectId == nil
                    || session.projectId == "main"
                    || session.id == bot.sessionId
                guard owns, session.archived != true, seen.insert(session.id).inserted else {
                    return false
                }
                return true
            }
        }
        return sessions.filter { $0.projectId == bot.id && $0.archived != true }
    }

    private func load() async {
        guard let client = servers.client else { return }
        do {
            async let b = client.bots()
            async let s = client.sessions(limit: 200)
            bots = try await b
            sessions = try await s
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }
}

struct BotRow: View {
    let bot: Bot

    var body: some View {
        HStack(spacing: 12) {
            ZStack {
                Circle()
                    .fill(bot.isCoordinator ? Theme.accent.opacity(0.25) : Theme.accent.opacity(0.12))
                    .frame(width: 40, height: 40)
                if bot.isCoordinator {
                    Image(systemName: "crown.fill")
                        .foregroundStyle(Theme.accent)
                } else {
                    Text(String(bot.name.prefix(1)).uppercased())
                        .font(.headline)
                        .foregroundStyle(Theme.accent)
                }
            }
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(bot.name).fontWeight(.semibold)
                    Text("@\(bot.handle)")
                        .font(.caption)
                        .foregroundStyle(Theme.subtleText)
                }
                if let desc = bot.description, !desc.isEmpty {
                    Text(desc)
                        .font(.caption)
                        .foregroundStyle(Theme.subtleText)
                        .lineLimit(1)
                }
            }
            Spacer()
            // No chat count: a bot has exactly one thread, so the badge read
            // "1" on every row and meant nothing.
            Image(systemName: "chevron.right")
                .font(.caption)
                .foregroundStyle(Theme.subtleText.opacity(0.5))
        }
    }
}

// MARK: - Bot workspace (persona + archive; reached from chat toolbar or long-press)
//
// This is where a bot's history lives now that the roster row is its
// conversation: the current thread plus any older ones kept around, openable
// read-only and archivable. There is deliberately no "New chat" — a bot has
// one thread, and an affordance that mints a second one is the thing the
// single-thread model removed.

struct BotDetailView: View {
    let bot: Bot
    let sessions: [SessionSummary]

    @Environment(ServerStore.self) private var servers
    @State private var archived: Set<String> = []

    private var visibleSessions: [SessionSummary] {
        sessions.filter { !archived.contains($0.id) }
    }

    var body: some View {
        List {
            if let persona = bot.persona, !persona.isEmpty {
                Section("Persona") {
                    Text(persona)
                        .font(.callout)
                        .foregroundStyle(Theme.subtleText)
                }
            }
            Section("Threads") {
                if visibleSessions.isEmpty {
                    Text("Nothing yet — tap the bot to start its thread.")
                        .foregroundStyle(Theme.subtleText)
                }
                ForEach(visibleSessions) { session in
                    NavigationLink(value: session) {
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(session.title.isEmpty ? "Untitled" : session.title)
                                    .font(.body)
                                    .lineLimit(1)
                                if bot.sessionId == session.id {
                                    Text("current")
                                        .font(.caption2.weight(.semibold))
                                        .foregroundStyle(Theme.accent)
                                }
                            }
                            if let count = session.messageCount {
                                Text("\(count) messages")
                                    .font(.caption)
                                    .foregroundStyle(Theme.subtleText)
                            }
                        }
                    }
                    .swipeActions {
                        // The current thread is not archivable from here:
                        // nothing would point at the bot afterwards. Swapping
                        // threads is PATCH /bots/{id}/thread, which archives
                        // the outgoing one atomically.
                        if bot.sessionId != session.id {
                            Button("Archive", systemImage: "archivebox") {
                                archived.insert(session.id)
                                Task { await archive(session) }
                            }
                            .tint(.orange)
                        }
                    }
                }
            }
        }
        .navigationTitle(bot.name)
        .navigationBarTitleDisplayMode(.inline)
    }

    private func archive(_ session: SessionSummary) async {
        guard let client = servers.client else { return }
        try? await client.archiveSession(id: session.id)
    }
}
