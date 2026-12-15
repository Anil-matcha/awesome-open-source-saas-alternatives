import Foundation
import OpenSkydiveCore

/// `openskydive-client update ...`: the app's updater without the UI, for app/scripts/e2e_update.sh.
/// Same code path as "Check for Updates…" (UpdateCheck + UpdateInstaller);
/// the two dialogs are stood in for by `--confirm download,restart`.
///
///   openskydive-client update check    --app APP [--python PY]
///   openskydive-client update install  --app APP --profile DIR [--python PY] --confirm download,restart
///   openskydive-client update brain    --app APP --profile DIR --result ok|fail
///   openskydive-client update rollback --app APP --profile DIR --confirm yes
///
/// Prints one JSON object per step with its time in ms. Exit 0 when the
/// step did what was asked, 1 when it was refused or failed.
enum UpdateCommand {
    static func emit(_ fields: [String: Any]) {
        if let d = try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys]) {
            print(String(decoding: d, as: UTF8.self))
            fflush(stdout)
        }
    }

    static func ms(_ start: Date) -> Int { Int(Date().timeIntervalSince(start) * 1000) }

    static func run(_ args: Args) {
        guard let sub = args.positional.first else { fail("update needs check|install|brain|rollback") }
        guard let appPath = args.options["app"] else { fail("update needs --app PATH") }
        let app = URL(fileURLWithPath: appPath).standardizedFileURL
        guard let version = UpdateInstaller.bundleInfo(app).version else { fail("no version in \(app.path)") }
        let confirm = Set((args.options["confirm"] ?? "").split(separator: ",").map(String.init))
        let installer = args.options["profile"].map { UpdateInstaller(profile: URL(fileURLWithPath: $0)) }

        switch sub {
        case "check":
            let t = Date()
            report("check", runner(args, app).check(current: version), t)
        case "install":
            guard let installer else { fail("install needs --profile DIR") }
            var t = Date()
            let r = runner(args, app)
            let checked = r.check(current: version)
            guard case .available(let offer) = checked else { report("check", checked, t); exit(1) }
            emit(["step": "check", "ms": ms(t), "status": "available", "version": offer.version, "current": version])
            guard confirm.contains("download") else { emit(["step": "download", "status": "waiting for the user"]); exit(1) }
            t = Date()
            let got = r.download(current: version, to: installer.updatesDir.path)
            guard case .downloaded(let file) = got, let path = file.path else { report("download", got, t); exit(1) }
            emit(["step": "download", "ms": ms(t), "status": "downloaded", "bytes": file.asset.size])
            t = Date()
            let staged: UpdateInstaller.Staged
            do {
                staged = try installer.stage(dmg: URL(fileURLWithPath: path), runningApp: app,
                                             expectedVersion: file.version, manifestTeamID: file.asset.teamID)
            } catch {
                try? FileManager.default.removeItem(atPath: path)
                emit(["step": "stage", "ms": ms(t), "status": "error", "error": "\(error)"])
                exit(1)
            }
            try? FileManager.default.removeItem(atPath: path)
            emit(["step": "stage", "ms": ms(t), "status": "staged", "note": staged.note ?? ""])
            guard confirm.contains("restart") else { emit(["step": "install", "status": "waiting for the user"]); exit(1) }
            t = Date()
            do {
                let s = try installer.install(staged, runningApp: app)
                emit(["step": "install", "ms": ms(t), "status": "installed", "from": s.fromVersion, "to": s.toVersion])
            } catch {
                emit(["step": "install", "ms": ms(t), "status": "error", "error": "\(error)"])
                exit(1)
            }
        case "brain":
            guard let installer else { fail("brain needs --profile DIR") }
            installer.recordLaunch(version: version)
            let h = installer.recordBrain(ok: args.options["result"] == "ok", version: version)
            var out: [String: Any] = ["step": "brain", "version": version]
            switch h {
            case .nothingPending: out["health"] = "nothing pending"
            case .confirmed: out["health"] = "confirmed"
            case .watching(let n): out["health"] = "watching"; out["failures"] = n
            case .offerRollback(let to): out["health"] = "offer rollback"; out["to"] = to
            }
            emit(out)
        case "rollback":
            guard let installer else { fail("rollback needs --profile DIR") }
            guard confirm.contains("yes") else { emit(["step": "rollback", "status": "waiting for the user"]); exit(1) }
            let t = Date()
            do {
                try installer.rollback(runningApp: app)
                emit(["step": "rollback", "ms": ms(t), "status": "rolled back",
                      "version": UpdateInstaller.bundleInfo(app).version ?? "?"])
            } catch {
                emit(["step": "rollback", "ms": ms(t), "status": "error", "error": "\(error)"])
                exit(1)
            }
        default:
            fail("unknown update command '\(sub)' (check|install|brain|rollback)")
        }
    }

    static func runner(_ args: Args, _ app: URL) -> UpdateCheck.Runner {
        if let py = args.options["python"] {
            return UpdateCheck.Runner(executable: py, prefix: ["-I"])
        }
        guard let cmd = try? BrainLaunch.pythonCommand(UpdateCheck.module, install: nil, bundlePath: app.path,
                                                       uvCandidates: [], exists: { FileManager.default.fileExists(atPath: $0) })
        else { fail(BrainLaunch.notInstalledMessage) }
        return UpdateCheck.Runner(command: cmd)
    }

    static func report(_ step: String, _ o: UpdateCheck.Outcome, _ t: Date) {
        var out: [String: Any] = ["step": step, "ms": ms(t)]
        switch o {
        case .available(let x): out["status"] = "available"; out["version"] = x.version
        case .downloaded(let x): out["status"] = "downloaded"; out["version"] = x.version
        case .upToDate(let m): out["status"] = "up_to_date"; out["message"] = m
        case .noKey(let m, _): out["status"] = "no_key"; out["message"] = m
        case .noBuild(let m): out["status"] = "no_build"; out["message"] = m
        case .failed(let m, _): out["status"] = "error"; out["error"] = m
        }
        emit(out)
        if case .failed = o { exit(1) }
    }
}
