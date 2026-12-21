import AppKit
import CryptoKit
import Foundation
import LocalAuthentication
import Security

enum Stop: Error { case invalid }
func check(_ value: Bool) throws {
    if !value { throw Stop.invalid }
}

struct Row: Decodable {
    let number, id, reaction: Int
    let title, updated, snapshot, action: String
}
struct Plan: Decodable {
    let repo: String
    let planID: String
    let repoID, ownerID: Int
    let approve: Bool
    let issues: [Row]

    func validate() throws {
        try check(repo.range(of: #"\A[A-Za-z0-9-]+/[A-Za-z0-9_.-]+\z"#,
                             options: .regularExpression) != nil)
        try check(repoID > 0 && ownerID > 0 && (1...10).contains(issues.count))
        try check(Set(issues.map(\.number)).count == issues.count)
        var fields = [repo, String(repoID), String(ownerID), approve ? "approve" : "revoke"]
        for row in issues {
            try check((1...999999999).contains(row.number) && row.id > 0)
            if row.action == "unchanged" {
                try check(approve ? row.reaction > 0 : row.reaction == 0)
            } else {
                try check(approve ? row.action == "add" && row.reaction == 0
                                  : row.action == "remove" && row.reaction > 0)
            }
            try check(row.snapshot.range(of: #"\A[a-f0-9]{64}\z"#, options: .regularExpression) != nil)
            fields.append("\(row.number):\(row.action):\(row.snapshot)")
        }
        let hash = SHA256.hash(data: Data(fields.joined(separator: "\n").utf8))
        try check(hash.map { String(format: "%02x", $0) }.joined() == planID)
    }

    var changes: [Row] { issues.filter { $0.action != "unchanged" } }

    var reason: String {
        let numbers = changes.map { "#\($0.number)" }.joined(separator: ", ")
        return "\(approve ? "Добавить" : "Удалить") 🚀: \(repo) (\(repoID)) — \(numbers) · \(planID.prefix(16))"
    }
}

// Приложение не принимает URL, заголовки или пользовательский токен от CLI.
final class Transport: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

let config: URLSessionConfiguration = {
    let c = URLSessionConfiguration.ephemeral
    c.urlCache = nil
    c.httpCookieStorage = nil
    c.urlCredentialStorage = nil
    c.timeoutIntervalForResource = 30
    return c
}()
let session = URLSession(configuration: config, delegate: Transport(), delegateQueue: nil)

func request<T: Decodable>(_ path: String, _ token: String? = nil,
                           method: String = "GET", body: [String:String]? = nil,
                           codes: [Int] = [200]) async throws -> T {
    let host = token == nil ? "https://github.com" : "https://api.github.com"
    guard let url = URL(string: host + path) else { throw Stop.invalid }
    var req = URLRequest(url: url)
    req.httpMethod = method
    req.setValue("application/json", forHTTPHeaderField: "Accept")
    req.setValue("Handbook-IssueApproval", forHTTPHeaderField: "User-Agent")
    if let token {
        req.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
    }
    if let body {
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONEncoder().encode(body)
    }
    let (data, response) = try await session.data(for: req)
    guard let http = response as? HTTPURLResponse, http.url == url,
          codes.contains(http.statusCode), data.count < 4_000_000 else { throw Stop.invalid }
    return try JSONDecoder().decode(T.self, from: http.statusCode == 204 ? Data("{}".utf8) : data)
}

struct User: Decodable { let id: Int; let type: String }
struct Repository: Decodable { let id: Int; let full_name: String; let owner: User }
struct Label: Decodable { let name: String }
struct Issue: Decodable {
    let id, number: Int
    let state, title, updated_at: String
    let labels: [Label]
    let pull_request: [String:String?]?
}
struct Reaction: Decodable { let id: Int; let content: String; let user: User }
struct Empty: Decodable {}
struct Ack: Decodable { let number: Int; let snapshot: String }

func verify(_ plan: Plan, _ row: Row, _ token: String) async throws {
    let user: User = try await request("/user", token)
    try check(user.type == "User" && user.id == plan.ownerID)
    let base = "/repos/\(plan.repo)"
    let repo: Repository = try await request(base, token)
    try check(repo.id == plan.repoID && repo.full_name == plan.repo
              && repo.owner.id == user.id && repo.owner.type == "User")
    let path = "/repos/\(plan.repo)/issues/\(row.number)"
    let item: Issue = try await request(path, token)
    try check(item.id == row.id && item.number == row.number && item.state == "open"
              && item.pull_request == nil && item.title == row.title && item.updated_at == row.updated)
    try check(!plan.approve || !item.labels.contains { $0.name == "agent:paused" })
    let reactions: [Reaction] = try await request(path + "/reactions?content=rocket&per_page=100", token)
    let mine = reactions.filter { $0.user.id == user.id && $0.user.type == "User" && $0.content == "rocket" }
    try check(reactions.count < 100 && mine.map(\.id) == (plan.approve ? [] : [row.reaction]))
}

@MainActor func dialog(_ title: String, _ message: String) throws {
    NSApplication.shared.setActivationPolicy(.accessory)
    NSApp.activate(ignoringOtherApps: true)
    let alert = NSAlert()
    alert.messageText = title
    alert.informativeText = message
    alert.addButton(withTitle: "Отмена")
    alert.addButton(withTitle: "Продолжить")
    try check(alert.runModal() == .alertSecondButtonReturn)
}

func authenticate(_ reason: String) async throws -> LAContext {
    let context = LAContext()
    context.touchIDAuthenticationAllowableReuseDuration = 0
    try check(try await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason))
    return context
}

func query(_ context: LAContext) -> [CFString:Any] {
    [kSecClass: kSecClassGenericPassword, kSecAttrService: "Handbook.IssueApproval",
     kSecAttrAccount: "github.com", kSecUseDataProtectionKeychain: true,
     kSecUseAuthenticationContext: context]
}

struct Device: Decodable { let device_code, user_code: String; let interval, expires_in: Int }
struct ResultToken: Decodable { let access_token, error: String? }

@MainActor func connect() async throws {
    guard let client = Bundle.main.object(forInfoDictionaryKey: "GitHubClientID") as? String,
          client.range(of: #"\AIv[A-Za-z0-9.]{12,40}\z"#, options: .regularExpression) != nil
    else { throw Stop.invalid }
    let context = try await authenticate("Подключить GitHub App \(client) для реакций владельца")
    let device: Device = try await request("/login/device/code", method: "POST", body: ["client_id":client])
    let deadline = ProcessInfo.processInfo.systemUptime + Double(min(device.expires_in, 900))
    try dialog("Подключение GitHub App",
               "Откройте https://github.com/login/device и введите \(device.user_code). Проверьте приложение и права. После авторизации нажмите «Продолжить».")
    var delay = max(device.interval, 5)
    while ProcessInfo.processInfo.systemUptime < deadline {
        try await Task.sleep(nanoseconds: UInt64(delay) * 1_000_000_000)
        let result: ResultToken = try await request("/login/oauth/access_token", method: "POST",
            body: ["client_id":client, "device_code":device.device_code,
                   "grant_type":"urn:ietf:params:oauth:grant-type:device_code"])
        if result.error == "authorization_pending" { continue }
        if result.error == "slow_down" { delay += 5; continue }
        guard let value = result.access_token, value.hasPrefix("ghu_"),
              let acl = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                                                         .userPresence, nil) else { throw Stop.invalid }
        var attributes = query(context)
        attributes[kSecAttrAccessControl] = acl
        attributes[kSecValueData] = Data(value.utf8)
        try check(SecItemAdd(attributes as CFDictionary, nil) == errSecSuccess)
        return
    }
    throw Stop.invalid
}

@MainActor func execute(_ plan: Plan) async throws {
    try plan.validate()
    let summary = plan.changes.map { row in
        let title = row.title.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) }
        return "#\(row.number) " + String(String.UnicodeScalarView(title)).prefix(70)
    }.joined(separator: "\n")
    try dialog(plan.reason, summary)
    let context = try await authenticate(plan.reason)
    defer { context.invalidate() }
    var attributes = query(context)
    attributes[kSecReturnData] = true
    var value: CFTypeRef?
    try check(SecItemCopyMatching(attributes as CFDictionary, &value) == errSecSuccess)
    guard let data = value as? Data, let token = String(data: data, encoding: .utf8),
          token.hasPrefix("ghu_") else { throw Stop.invalid }
    let deadline = Date().addingTimeInterval(300)
    for row in plan.changes {
        print("ready \(row.number)")
        fflush(stdout)
        guard let line = readLine() else { throw Stop.invalid }
        let ack = try JSONDecoder().decode(Ack.self, from: Data(line.utf8))
        try check(ack.number == row.number && ack.snapshot == row.snapshot)
        try await verify(plan, row, token)
        try check(Date() < deadline)
        let path = "/repos/\(plan.repo)/issues/\(row.number)/reactions"
        if plan.approve {
            let result: Reaction = try await request(path, token, method: "POST",
                                                      body: ["content":"rocket"], codes: [200, 201])
            try check(result.content == "rocket" && result.user.id == plan.ownerID)
        } else {
            let _: Empty = try await request(path + "/\(row.reaction)", token, method: "DELETE", codes: [204])
        }
        print("done \(row.number)")
        fflush(stdout)
    }
}

#if !TESTING
@main struct IssueApproval {
    @MainActor static func main() async {
        var limits = rlimit(rlim_cur: 0, rlim_max: 0)
        guard setrlimit(RLIMIT_CORE, &limits) == 0 else { exit(1) }
        do {
            switch Array(CommandLine.arguments.dropFirst()) {
            case ["connect"]: try await connect()
            case ["disconnect"]:
                let context = try await authenticate("Удалить авторизацию GitHub из связки ключей")
                try check(SecItemDelete(query(context) as CFDictionary) == errSecSuccess)
            case []:
                guard let line = readLine() else { throw Stop.invalid }
                try await execute(JSONDecoder().decode(Plan.self, from: Data(line.utf8)))
            default: throw Stop.invalid
            }
        } catch {
            fputs("Операция остановлена. Проверьте подтверждение, подключение и актуальность задач.\n", stderr)
            exit(1)
        }
    }
}
#endif
