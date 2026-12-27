import SwiftUI
import UIKit

/// Live Model / Plan / Early E2E Turn-Gate diagnostic view mirroring the HUD debug panel.
struct DebugView: View {
    @EnvironmentObject var ble: BleManager
    @State private var copiedNotice = false

    private let desireKeys = ["turnL", "turnR", "lcL", "lcR", "keepL", "keepR"]

    var body: some View {
        ScrollView {
            VStack(spacing: 12) {
                turnGateCard
                desireComparisonCard
                planCurvatureCard
                controlsAndLongCard
                topicsCard
                copySnapshotButton
            }
            .padding(12)
        }
        .background(NPTheme.bg)
    }

    private var turnGateCard: some View {
        let dbg = ble.latestFrame?.e2eDebug
        let gate = dbg?.turnGate
        let tone = NPTheme.color(forTone: gate?.tone)

        return NPCard(border: tone.opacity(0.85)) {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("EARLY E2E TURN GATE")
                        .font(.caption2.weight(.heavy))
                        .foregroundColor(NPTheme.textSecondary)
                    Spacer()
                    Text(gate?.status ?? "WAITING")
                        .font(.caption.weight(.heavy))
                        .foregroundColor(.white)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(tone)
                        .clipShape(Capsule())
                }

                Text(gate?.summary ?? "Waiting for telemetry over BLE...")
                    .font(.subheadline.weight(.semibold))
                    .foregroundColor(NPTheme.textPrimary)

                if let blocker = gate?.blocker, !blocker.isEmpty, blocker != "NONE" {
                    Text("Blocker: \(blocker)")
                        .font(.caption.weight(.bold).monospaced())
                        .foregroundColor(tone)
                }

                LazyVGrid(columns: [GridItem(.adaptive(minimum: 78), spacing: 6)], spacing: 6) {
                    gatePill("dist", gate?.distOk)
                    gatePill("speed", gate?.speedOk)
                    gatePill("signal", gate?.signalOk)
                    gatePill("lat", gate?.latOk)
                    gatePill("e2e", dbg?.earlyE2eEnabled)
                    gatePill("confirm", dbg?.confirmNavTurns)
                }

                if let win = gate?.gateWinM, let dist = gate?.navDistM {
                    HStack {
                        kv("Target", gate?.targetDesire ?? "--")
                        Spacer()
                        kv("Dist / Win", String(format: "%.1fm / %.1fm", dist, win))
                        Spacer()
                        kv("Max V", gate?.maxSpeedMph.map { String(format: "%.0f mph", $0) } ?? "--")
                    }
                    .padding(.top, 2)
                }
            }
        }
    }

    private var desireComparisonCard: some View {
        let ds = ble.latestFrame?.modelPlan?.desireState ?? [:]
        let dp = ble.latestFrame?.modelPlan?.desirePred ?? [:]

        return NPCard {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("DESIRE STATE vs MODEL PREDICTION")
                        .font(.caption2.weight(.heavy))
                        .foregroundColor(NPTheme.textSecondary)
                    Spacer()
                    Text("Green = Cmd · Cyan = Pred")
                        .font(.caption2)
                        .foregroundColor(NPTheme.textSecondary)
                }

                ForEach(desireKeys, id: \.self) { key in
                    let stateVal = max(0, min(1, ds[key] ?? 0))
                    let predVal = max(0, min(1, dp[key] ?? 0))
                    HStack(spacing: 8) {
                        Text(key)
                            .font(.caption.weight(.bold).monospaced())
                            .foregroundColor(NPTheme.textPrimary)
                            .frame(width: 48, alignment: .leading)

                        VStack(spacing: 3) {
                            barRow(fraction: stateVal, color: NPTheme.emerald)
                            barRow(fraction: predVal, color: NPTheme.teal)
                        }

                        Text(String(format: "%2.0f / %2.0f%%", stateVal * 100, predVal * 100))
                            .font(.caption2.monospacedDigit())
                            .foregroundColor(NPTheme.textSecondary)
                            .frame(width: 64, alignment: .trailing)
                    }
                }
            }
        }
    }

    private var planCurvatureCard: some View {
        let mp = ble.latestFrame?.modelPlan
        return NPCard {
            VStack(alignment: .leading, spacing: 6) {
                Text("MODEL PLAN & TURN BLEND")
                    .font(.caption2.weight(.heavy))
                    .foregroundColor(NPTheme.textSecondary)

                HStack {
                    kv("actK", mp?.actionCurv.map { String(format: "%+.4f", $0) } ?? "--")
                    Spacer()
                    kv("plnK near", mp?.planCurvNear.map { String(format: "%+.4f", $0) } ?? "--")
                    Spacer()
                    kv("plnK peak", mp?.planCurvPeak.map { String(format: "%+.4f", $0) } ?? "--")
                }
                HStack {
                    kv("blendW", mp?.turnPlanWeight.map { String(format: "%.2f", $0) } ?? "--")
                    Spacer()
                    kv("spdS", mp?.turnSpeedScale.map { String(format: "%.2f", $0) } ?? "--")
                    Spacer()
                    kv("curbS", mp?.turnCurbScale.map { String(format: "%.2f", $0) } ?? "--")
                }
                HStack {
                    kv("y@15m", mp?.pathY15m.map { String(format: "%+.2fm", $0) } ?? "--")
                    Spacer()
                    kv("y@30m", mp?.pathY30m.map { String(format: "%+.2fm", $0) } ?? "--")
                    Spacer()
                    kv("edges 5m", edgePair(mp?.leftEdge5m, mp?.rightEdge5m))
                }
                if let dis = mp?.disengage {
                    HStack {
                        kv("Disengage gas", String(format: "%.0f%%", (dis.gas ?? 0) * 100))
                        Spacer()
                        kv("brk", String(format: "%.0f%%", (dis.brake ?? 0) * 100))
                        Spacer()
                        kv("str", String(format: "%.0f%%", (dis.steer ?? 0) * 100))
                    }
                }
            }
        }
    }

    private var controlsAndLongCard: some View {
        let cp = ble.latestFrame?.controlsPlan
        return NPCard {
            VStack(alignment: .leading, spacing: 6) {
                Text("CONTROLS & LONGITUDINAL")
                    .font(.caption2.weight(.heavy))
                    .foregroundColor(NPTheme.textSecondary)

                HStack {
                    kv("SD", cp?.sdState ?? "--")
                    Spacer()
                    kv("Panda", cp?.pandaAllowed == true ? "ALLOW" : "BLOCK")
                    Spacer()
                    kv("TX Blk", cp?.safetyTxBlocked.map { "\($0)" } ?? "0")
                }
                HStack {
                    kv("Long", cp?.longSource ?? "--")
                    Spacer()
                    kv("aTarget", cp?.aTarget.map { String(format: "%+.2f", $0) } ?? "--")
                    Spacer()
                    kv("vTgt", cp?.vTargetMph.map { String(format: "%.0f mph", $0) } ?? "--")
                }
                if let a1 = cp?.alert1, !a1.isEmpty {
                    Text("Alert: \(a1) \(cp?.alert2 ?? "")")
                        .font(.caption.weight(.semibold))
                        .foregroundColor(NPTheme.amber)
                }
            }
        }
    }

    private var topicsCard: some View {
        let topics = ble.latestFrame?.controlsPlan?.topicsAlive ?? [:]
        return NPCard {
            VStack(alignment: .leading, spacing: 6) {
                Text("CEREAL TOPICS ALIVE")
                    .font(.caption2.weight(.heavy))
                    .foregroundColor(NPTheme.textSecondary)

                LazyVGrid(columns: [GridItem(.adaptive(minimum: 68), spacing: 6)], spacing: 6) {
                    ForEach(topics.keys.sorted(), id: \.self) { key in
                        gatePill(key, topics[key])
                    }
                }
            }
        }
    }

    private var copySnapshotButton: some View {
        Button {
            if !ble.latestRawJSON.isEmpty {
                UIPasteboard.general.string = ble.latestRawJSON
                copiedNotice = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) {
                    copiedNotice = false
                }
            }
        } label: {
            Label(
                copiedNotice ? "Copied Raw Telemetry JSON!" : "Copy Debug Snapshot JSON",
                systemImage: copiedNotice ? "checkmark.circle.fill" : "doc.on.doc"
            )
            .font(.subheadline.weight(.semibold))
            .frame(maxWidth: .infinity)
            .padding(.vertical, 10)
            .background(NPTheme.card)
            .foregroundColor(NPTheme.textPrimary)
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(NPTheme.cardBorder, lineWidth: 1))
            .clipShape(RoundedRectangle(cornerRadius: 12))
        }
        .disabled(ble.latestRawJSON.isEmpty)
    }

    private func barRow(fraction: Double, color: Color) -> some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.white.opacity(0.08))
                Capsule()
                    .fill(color)
                    .frame(width: max(2, geo.size.width * CGFloat(fraction)))
            }
        }
        .frame(height: 6)
    }

    private func gatePill(_ title: String, _ ok: Bool?) -> some View {
        let color: Color = ok == nil ? NPTheme.slate : (ok == true ? NPTheme.emerald : NPTheme.red)
        return HStack(spacing: 4) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text(title)
                .font(.caption2.weight(.bold).monospaced())
                .foregroundColor(NPTheme.textPrimary)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .frame(maxWidth: .infinity)
        .background(color.opacity(0.15))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    private func kv(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label).font(.caption2).foregroundColor(NPTheme.textSecondary)
            Text(value).font(.caption.weight(.bold).monospacedDigit()).foregroundColor(NPTheme.textPrimary)
        }
    }

    private func edgePair(_ l: Double?, _ r: Double?) -> String {
        guard let l, let r else { return "--" }
        return String(format: "%.1f / %.1f", l, r)
    }
}
