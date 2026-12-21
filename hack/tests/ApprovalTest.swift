import Foundation

@main struct ApprovalTest {
    static func main() throws {
        let p = try JSONDecoder().decode(Plan.self, from: FileHandle.standardInput.readDataToEndOfFile())
        try p.validate()
        precondition(p.reason.contains("example/book (10) — #1"))
        for invalid in [
            Plan(repo: "../book", repoID: 10, ownerID: 42, approve: true, issues: p.issues),
            Plan(repo: p.repo, repoID: 10, ownerID: 42, approve: false, issues: p.issues),
            Plan(repo: p.repo, repoID: 10, ownerID: 42, approve: true, issues: p.issues + p.issues)
        ] {
            do { try invalid.validate(); fatalError() } catch Stop.invalid {}
        }
    }
}
