import SwiftUI

struct HudView: View {
    @EnvironmentObject var ble: BleManager

    var body: some View {
        ScrollView {
            VStack(spacing: 12) {
                maneuverCard
                roadCanvasCard
                speedAndStateRow
                steeringStrip
                if let gate = ble.latestFrame?.e2eDebug?.turnGate {
                    compactGateBar(gate)
                }
            }
            .padding(12)
        }
        .background(NPTheme.bg)
    }

    private var maneuverCard: some View {
        let inst = ble.latestFrame?.instruction
        let dest = ble.latestFrame?.destination
        return NPCard(border: inst != nil ? NPTheme.blue.opacity(0.6) : NPTheme.cardBorder) {
            if let inst, let mtype = inst.maneuverType, !mtype.isEmpty {
                HStack(spacing: 12) {
                    Image(systemName: maneuverSymbol(type: mtype, mod: inst.maneuverModifier))
                        .font(.system(size: 32, weight: .bold))
                        .foregroundColor(NPTheme.emerald)
                        .frame(width: 44, height: 44)
                        .background(NPTheme.emerald.opacity(0.14))
                        .clipShape(RoundedRectangle(cornerRadius: 10))

                    VStack(alignment: .leading, spacing: 3) {
                        HStack(alignment: .firstTextBaseline) {
                            Text(DistanceFormatter.imperial(inst.maneuverDistanceM))
                                .font(.title2.weight(.heavy).monospacedDigit())
                                .foregroundColor(NPTheme.textPrimary)
                            Spacer()
                            Text("\(DistanceFormatter.imperial(inst.distanceRemainingM)) · \(DistanceFormatter.eta(inst.timeRemainingS))")
                                .font(.caption.weight(.semibold).monospacedDigit())
                                .foregroundColor(NPTheme.textSecondary)
                        }
                        if let primary = inst.primaryText, !primary.isEmpty {
                            Text(primary)
                                .font(.headline)
                                .foregroundColor(NPTheme.textPrimary)
                                .lineLimit(1)
                        }
                        if let secondary = inst.secondaryText, !secondary.isEmpty {
                            Text(secondary)
                                .font(.caption)
                                .foregroundColor(NPTheme.textSecondary)
                                .lineLimit(1)
                        }
                    }
                }
                if let lanes = inst.lanes, !lanes.isEmpty {
                    HStack(spacing: 6) {
                        ForEach(Array(lanes.enumerated()), id: \.offset) { _, lane in
                            Image(systemName: laneSymbol(lane))
                                .font(.caption.weight(.bold))
                                .foregroundColor(lane.active ? NPTheme.emerald : NPTheme.textSecondary.opacity(0.45))
                                .frame(width: 24, height: 24)
                                .background(lane.active ? NPTheme.emerald.opacity(0.15) : Color.clear)
                                .clipShape(RoundedRectangle(cornerRadius: 6))
                        }
                    }
                    .padding(.top, 6)
                }
            } else if let dest {
                HStack {
                    Image(systemName: "pin.circle.fill")
                        .foregroundColor(NPTheme.blue)
                        .font(.title3)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Routing to \(dest.displayTitle)")
                            .font(.subheadline.weight(.semibold))
                            .foregroundColor(NPTheme.textPrimary)
                        Text("Waiting for navInstruction from navd...")
                            .font(.caption)
                            .foregroundColor(NPTheme.textSecondary)
                    }
                    Spacer()
                }
            } else {
                HStack {
                    Image(systemName: "location.slash")
                        .foregroundColor(NPTheme.textSecondary)
                    Text("No active route — use Navigate tab or Apple Maps Shortcut")
                        .font(.caption)
                        .foregroundColor(NPTheme.textSecondary)
                }
            }
        }
    }

    private var roadCanvasCard: some View {
        NPCard {
            ZStack(alignment: .topLeading) {
                RoadCanvas(model: ble.latestFrame?.model, car: ble.latestFrame?.car)
                    .frame(height: 220)

                HStack(spacing: 6) {
                    if ble.latestFrame?.car?.leftBlinker == true {
                        blinkerPill("◀ L", color: NPTheme.amber)
                    }
                    if ble.latestFrame?.car?.leftBlindspot == true {
                        blinkerPill("BSM L", color: NPTheme.red)
                    }
                    Spacer()
                    if ble.latestFrame?.car?.rightBlindspot == true {
                        blinkerPill("BSM R", color: NPTheme.red)
                    }
                    if ble.latestFrame?.car?.rightBlinker == true {
                        blinkerPill("R ▶", color: NPTheme.amber)
                    }
                }
                .padding(4)
            }
        }
    }

    private var speedAndStateRow: some View {
        let car = ble.latestFrame?.car
        let mp = ble.latestFrame?.modelPlan
        let mph = car?.vMph.map { String(format: "%.0f", $0) } ?? "--"
        let latOn = car?.latActive == true
        let cruiseOn = car?.cruiseEnabled == true
        let pressed = car?.steeringPressed == true

        return HStack(spacing: 10) {
            NPCard(border: latOn ? NPTheme.emerald.opacity(0.7) : NPTheme.cardBorder) {
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    Text(mph)
                        .font(.system(size: 42, weight: .black, design: .rounded).monospacedDigit())
                        .foregroundColor(NPTheme.textPrimary)
                    Text("mph")
                        .font(.caption.weight(.semibold))
                        .foregroundColor(NPTheme.textSecondary)
                }
                Text(pressed ? "OVERRIDE" : (latOn ? (cruiseOn ? "ENGAGED" : "MADS") : "STANDBY"))
                    .font(.caption.weight(.heavy))
                    .foregroundColor(pressed ? NPTheme.amber : (latOn ? NPTheme.emerald : NPTheme.textSecondary))
            }

            NPCard {
                VStack(alignment: .leading, spacing: 5) {
                    metricLine("Model", mp?.execMs.map { String(format: "%.1f ms", $0) } ?? "--")
                    metricLine("Drop", mp?.frameDropPct.map { String(format: "%.1f%%", $0) } ?? "--")
                    metricLine("Blend W", mp?.turnPlanWeight.map { String(format: "%.2f", $0) } ?? "--")
                    metricLine("Lead", mp?.lead?.dRel.map { String(format: "%.0f m", $0) } ?? "none")
                }
            }
        }
    }

    private var steeringStrip: some View {
        let car = ble.latestFrame?.car
        return NPCard {
            HStack {
                steerCell("Act", car?.steerActDeg.map { String(format: "%+.1f°", $0) } ?? "--")
                Divider().frame(height: 28)
                steerCell("Cmd", car?.steerCmdDeg.map { String(format: "%+.1f°", $0) } ?? "--")
                Divider().frame(height: 28)
                steerCell("Err", car?.steerErrDeg.map { String(format: "%+.1f°", $0) } ?? "--")
                Divider().frame(height: 28)
                steerCell("Torque", car?.steerTorque.map { String(format: "%+.0f", $0) } ?? "--")
            }
        }
    }

    private func compactGateBar(_ gate: TurnGate) -> some View {
        let toneColor = NPTheme.color(forTone: gate.tone)
        return NPCard(border: toneColor.opacity(0.8)) {
            HStack(spacing: 8) {
                Text(gate.status)
                    .font(.caption2.weight(.heavy))
                    .foregroundColor(.white)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(toneColor)
                    .clipShape(Capsule())
                Text(gate.summary ?? "")
                    .font(.caption.weight(.medium))
                    .foregroundColor(NPTheme.textPrimary)
                    .lineLimit(2)
            }
        }
    }

    private func blinkerPill(_ title: String, color: Color) -> some View {
        Text(title)
            .font(.caption2.weight(.heavy))
            .foregroundColor(.white)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(color)
            .clipShape(Capsule())
    }

    private func metricLine(_ k: String, _ v: String) -> some View {
        HStack {
            Text(k).font(.caption).foregroundColor(NPTheme.textSecondary)
            Spacer()
            Text(v).font(.caption.weight(.bold).monospacedDigit()).foregroundColor(NPTheme.textPrimary)
        }
    }

    private func steerCell(_ label: String, _ value: String) -> some View {
        VStack(spacing: 2) {
            Text(label).font(.caption2).foregroundColor(NPTheme.textSecondary)
            Text(value).font(.subheadline.weight(.bold).monospacedDigit()).foregroundColor(NPTheme.textPrimary)
        }
        .frame(maxWidth: .infinity)
    }

    private func maneuverSymbol(type: String, mod: String?) -> String {
        let m = (mod ?? "").lowercased()
        let t = type.lowercased()
        if m.contains("uturn") { return "arrow.uturn.left" }
        if m.contains("sharp left") { return "arrow.turn.up.left" }
        if m.contains("sharp right") { return "arrow.turn.up.right" }
        if m.contains("slight left") { return "arrow.up.left" }
        if m.contains("slight right") { return "arrow.up.right" }
        if m.contains("left") { return "arrow.turn.up.left" }
        if m.contains("right") { return "arrow.turn.up.right" }
        if t.contains("arrive") { return "flag.checkered" }
        return "arrow.up"
    }

    private func laneSymbol(_ lane: NavLane) -> String {
        let dir = (lane.activeDirection ?? lane.directions?.first ?? "").lowercased()
        if dir.contains("left") { return "arrow.turn.up.left" }
        if dir.contains("right") { return "arrow.turn.up.right" }
        return "arrow.up"
    }
}

/// Top-down forward bird's-eye road trajectory canvas (`x` ahead 0..70m, `y` lateral +/-10m).
private struct RoadCanvas: View {
    let model: ModelPaths?
    let car: CarTelemetry?

    var body: some View {
        Canvas { ctx, size in
            // Distance grid lines (15m, 30m, 50m)
            for dist in [15.0, 30.0, 50.0] {
                let y = mapX(dist, height: size.height)
                var grid = Path()
                grid.move(to: CGPoint(x: 0, y: y))
                grid.addLine(to: CGPoint(x: size.width, y: y))
                ctx.stroke(grid, with: .color(.white.opacity(0.08)), style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
            }

            guard let model else {
                return
            }

            // Road edges (amber)
            for edge in model.roadEdges ?? [] {
                if let p = buildPath(edge, size: size) {
                    ctx.stroke(p, with: .color(NPTheme.amber.opacity(0.75)), lineWidth: 2)
                }
            }

            // Lane lines weighted by laneProbs
            let lines = model.laneLines ?? []
            let probs = model.laneProbs ?? []
            for (idx, line) in lines.enumerated() {
                let prob = idx < probs.count ? probs[idx] : 0.4
                guard prob >= 0.1 else { continue }
                if let p = buildPath(line, size: size) {
                    ctx.stroke(
                        p,
                        with: .color(Color.white.opacity(max(0.18, min(0.9, prob)))),
                        style: StrokeStyle(lineWidth: 1.8, dash: [8, 6])
                    )
                }
            }

            // Model planned driving path (emerald when latActive, blue otherwise)
            if let pathPts = model.path, let p = buildPath(pathPts, size: size) {
                let pathColor = (car?.latActive == true) ? NPTheme.emerald : NPTheme.blue
                ctx.stroke(p, with: .color(pathColor.opacity(0.28)), style: StrokeStyle(lineWidth: 14, lineCap: .round, lineJoin: .round))
                ctx.stroke(p, with: .color(pathColor), style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
            }

            // Ego car triangle at bottom center
            let cx = size.width / 2
            let cy = size.height - 10
            var ego = Path()
            ego.move(to: CGPoint(x: cx, y: cy - 12))
            ego.addLine(to: CGPoint(x: cx - 8, y: cy + 4))
            ego.addLine(to: CGPoint(x: cx + 8, y: cy + 4))
            ego.closeSubpath()
            ctx.fill(ego, with: .color(.white))
        }
    }

    private func mapX(_ xMeters: Double, height: CGFloat) -> CGFloat {
        let clamped = max(0.0, min(65.0, xMeters))
        return height - 14 - CGFloat(clamped / 65.0) * (height - 24)
    }

    private func mapY(_ yMeters: Double, width: CGFloat) -> CGFloat {
        // openpilot modelV2 y: negative = left, positive = right
        let halfSpan = 10.0
        let norm = max(-1.0, min(1.0, yMeters / halfSpan))
        return (width / 2) + CGFloat(norm) * (width / 2 - 12)
    }

    private func buildPath(_ pts: [[Double]], size: CGSize) -> Path? {
        guard pts.count >= 2 else { return nil }
        var path = Path()
        var started = false
        for pt in pts where pt.count >= 2 {
            let p = CGPoint(x: mapY(pt[1], width: size.width), y: mapX(pt[0], height: size.height))
            if !started {
                path.move(to: p)
                started = true
            } else {
                path.addLine(to: p)
            }
        }
        return started ? path : nil
    }
}
