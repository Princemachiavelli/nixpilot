import Foundation

/// Exact Codable mirror of `build_ble_telemetry_frame` in `pkgs/nixpilot-nav-bridge/nav_bridge.py`.
public struct TelemetryFrame: Codable, Equatable, Sendable {
    public var destination: NavDestination?
    public var navigationEnabled: Bool?
    public var earlyE2eEnabled: Bool?
    public var confirmNavTurns: Bool?
    public var gps: GpsInfo?
    public var instruction: NavInstruction?
    public var car: CarTelemetry?
    public var desires: [String: Double]?
    public var model: ModelPaths?
    public var modelPlan: ModelPlan?
    public var controlsPlan: ControlsPlan?
    public var e2eBadge: E2EBadge?
    public var e2eDebug: E2EDebug?

    enum CodingKeys: String, CodingKey {
        case destination
        case navigationEnabled = "navigation_enabled"
        case earlyE2eEnabled = "early_e2e_enabled"
        case confirmNavTurns = "confirm_nav_turns"
        case gps
        case instruction
        case car
        case desires
        case model
        case modelPlan = "model_plan"
        case controlsPlan = "controls_plan"
        case e2eBadge = "e2e_badge"
        case e2eDebug = "e2e_debug"
    }
}

public struct NavDestination: Codable, Equatable, Sendable {
    public var latitude: Double
    public var longitude: Double
    public var placeName: String?
    public var placeDetails: String?

    enum CodingKeys: String, CodingKey {
        case latitude
        case longitude
        case placeName = "place_name"
        case placeDetails = "place_details"
    }

    public var displayTitle: String {
        if let name = placeName, !name.isEmpty { return name }
        return String(format: "%.4f, %.4f", latitude, longitude)
    }
}

public struct HistoryEntry: Codable, Equatable, Identifiable, Sendable {
    public var latitude: Double
    public var longitude: Double
    public var placeName: String?
    public var placeDetails: String?
    public var lastUsed: Double?
    public var useCount: Int?

    public var id: String {
        String(format: "%.5f,%.5f", latitude, longitude)
    }

    enum CodingKeys: String, CodingKey {
        case latitude
        case longitude
        case placeName = "place_name"
        case placeDetails = "place_details"
        case lastUsed = "last_used"
        case useCount = "use_count"
    }

    public var displayTitle: String {
        if let name = placeName, !name.isEmpty { return name }
        return String(format: "%.4f, %.4f", latitude, longitude)
    }
}

public struct HistoryPayload: Codable, Equatable, Sendable {
    public var history: [HistoryEntry]
}

public struct GpsInfo: Codable, Equatable, Sendable {
    public var source: String?
    public var latitude: Double
    public var longitude: Double
    public var bearingDeg: Double?

    enum CodingKeys: String, CodingKey {
        case source
        case latitude
        case longitude
        case bearingDeg = "bearing_deg"
    }
}

public struct NavLane: Codable, Equatable, Sendable {
    public var active: Bool
    public var activeDirection: String?
    public var directions: [String]?

    enum CodingKeys: String, CodingKey {
        case active
        case activeDirection = "active_direction"
        case directions
    }
}

public struct NavInstruction: Codable, Equatable, Sendable {
    public var maneuverType: String?
    public var maneuverModifier: String?
    public var maneuverDistanceM: Double?
    public var primaryText: String?
    public var secondaryText: String?
    public var distanceRemainingM: Double?
    public var timeRemainingS: Double?
    public var lanes: [NavLane]?

    enum CodingKeys: String, CodingKey {
        case maneuverType = "maneuver_type"
        case maneuverModifier = "maneuver_modifier"
        case maneuverDistanceM = "maneuver_distance_m"
        case primaryText = "primary_text"
        case secondaryText = "secondary_text"
        case distanceRemainingM = "distance_remaining_m"
        case timeRemainingS = "time_remaining_s"
        case lanes
    }
}

public struct CarTelemetry: Codable, Equatable, Sendable {
    public var vMs: Double?
    public var vMph: Double?
    public var steerActDeg: Double?
    public var steerCmdDeg: Double?
    public var steerOutDeg: Double?
    public var steerErrDeg: Double?
    public var steerRateDeg: Double?
    public var steerTorque: Double?
    public var enabled: Bool?
    public var latActive: Bool?
    public var longActive: Bool?
    public var leftBlinker: Bool?
    public var rightBlinker: Bool?
    public var leftBlindspot: Bool?
    public var rightBlindspot: Bool?
    public var steeringPressed: Bool?
    public var standstill: Bool?
    public var gasPressed: Bool?
    public var brakePressed: Bool?
    public var cruiseEnabled: Bool?
    public var steerFault: Bool?

    enum CodingKeys: String, CodingKey {
        case vMs = "v_ms"
        case vMph = "v_mph"
        case steerActDeg = "steer_act_deg"
        case steerCmdDeg = "steer_cmd_deg"
        case steerOutDeg = "steer_out_deg"
        case steerErrDeg = "steer_err_deg"
        case steerRateDeg = "steer_rate_deg"
        case steerTorque = "steer_torque"
        case enabled
        case latActive = "lat_active"
        case longActive = "long_active"
        case leftBlinker = "left_blinker"
        case rightBlinker = "right_blinker"
        case leftBlindspot = "left_blindspot"
        case rightBlindspot = "right_blindspot"
        case steeringPressed = "steering_pressed"
        case standstill
        case gasPressed = "gas_pressed"
        case brakePressed = "brake_pressed"
        case cruiseEnabled = "cruise_enabled"
        case steerFault = "steer_fault"
    }
}

public struct ModelPaths: Codable, Equatable, Sendable {
    public var path: [[Double]]?
    public var laneLines: [[[Double]]]?
    public var laneProbs: [Double]?
    public var roadEdges: [[[Double]]]?

    enum CodingKeys: String, CodingKey {
        case path
        case laneLines = "lane_lines"
        case laneProbs = "lane_probs"
        case roadEdges = "road_edges"
    }
}

public struct DisengageProbs: Codable, Equatable, Sendable {
    public var gas: Double?
    public var brake: Double?
    public var steer: Double?
}

public struct LeadInfo: Codable, Equatable, Sendable {
    public var prob: Double?
    public var dRel: Double?
    public var vRel: Double?

    enum CodingKeys: String, CodingKey {
        case prob
        case dRel = "d_rel"
        case vRel = "v_rel"
    }
}

public struct ModelPlan: Codable, Equatable, Sendable {
    public var actionCurv: Double?
    public var actionAccel: Double?
    public var shouldStop: Bool?
    public var planCurvNear: Double?
    public var planCurvPeak: Double?
    public var pathY15m: Double?
    public var pathY30m: Double?
    public var leftEdge5m: Double?
    public var rightEdge5m: Double?
    public var turnPlanWeight: Double?
    public var turnSpeedScale: Double?
    public var turnCurbScale: Double?
    public var execMs: Double?
    public var frameDropPct: Double?
    public var confidence: String?
    public var engagedProb: Double?
    public var hardBrakePred: Bool?
    public var laneChangeState: String?
    public var laneChangeDir: String?
    public var desireState: [String: Double]?
    public var desirePred: [String: Double]?
    public var disengage: DisengageProbs?
    public var lead: LeadInfo?

    enum CodingKeys: String, CodingKey {
        case actionCurv = "action_curv"
        case actionAccel = "action_accel"
        case shouldStop = "should_stop"
        case planCurvNear = "plan_curv_near"
        case planCurvPeak = "plan_curv_peak"
        case pathY15m = "path_y_15m"
        case pathY30m = "path_y_30m"
        case leftEdge5m = "left_edge_5m"
        case rightEdge5m = "right_edge_5m"
        case turnPlanWeight = "turn_plan_weight"
        case turnSpeedScale = "turn_speed_scale"
        case turnCurbScale = "turn_curb_scale"
        case execMs = "exec_ms"
        case frameDropPct = "frame_drop_pct"
        case confidence
        case engagedProb = "engaged_prob"
        case hardBrakePred = "hard_brake_pred"
        case laneChangeState = "lane_change_state"
        case laneChangeDir = "lane_change_dir"
        case desireState = "desire_state"
        case desirePred = "desire_pred"
        case disengage
        case lead
    }
}

public struct ControlsPlan: Codable, Equatable, Sendable {
    public var topicsAlive: [String: Bool]?
    public var curvActual: Double?
    public var curvDesired: Double?
    public var forceDecel: Bool?
    public var longState: String?
    public var angleDesDeg: Double?
    public var angleSaturated: Bool?
    public var angleActive: Bool?
    public var longSource: String?
    public var aTarget: Double?
    public var longShouldStop: Bool?
    public var hasLead: Bool?
    public var vNowPlanMph: Double?
    public var vTargetMph: Double?
    public var sdState: String?
    public var sdEnabled: Bool?
    public var sdEngageable: Bool?
    public var personality: String?
    public var alert1: String?
    public var alert2: String?
    public var pandaAllowed: Bool?
    public var safetyTxBlocked: Int?

    enum CodingKeys: String, CodingKey {
        case topicsAlive = "topics_alive"
        case curvActual = "curv_actual"
        case curvDesired = "curv_desired"
        case forceDecel = "force_decel"
        case longState = "long_state"
        case angleDesDeg = "angle_des_deg"
        case angleSaturated = "angle_saturated"
        case angleActive = "angle_active"
        case longSource = "long_source"
        case aTarget = "a_target"
        case longShouldStop = "long_should_stop"
        case hasLead = "has_lead"
        case vNowPlanMph = "v_now_plan_mph"
        case vTargetMph = "v_target_mph"
        case sdState = "sd_state"
        case sdEnabled = "sd_enabled"
        case sdEngageable = "sd_engageable"
        case personality
        case alert1
        case alert2
        case pandaAllowed = "panda_allowed"
        case safetyTxBlocked = "safety_tx_blocked"
    }
}

public struct E2EBadge: Codable, Equatable, Sendable {
    public var label: String
    public var tone: String
}

public struct TurnGate: Codable, Equatable, Sendable {
    public var status: String
    public var tone: String
    public var blocker: String?
    public var summary: String?
    public var navType: String?
    public var navMod: String?
    public var navDistM: Double?
    public var targetDesire: String?
    public var gateWinM: Double?
    public var maxSpeedMph: Double?
    public var distOk: Bool?
    public var speedOk: Bool?
    public var signalOk: Bool?
    public var latOk: Bool?
    public var modelDesireProb: Double?
    public var modelPredProb: Double?
    public var madsPauseHint: String?

    enum CodingKeys: String, CodingKey {
        case status
        case tone
        case blocker
        case summary
        case navType = "nav_type"
        case navMod = "nav_mod"
        case navDistM = "nav_dist_m"
        case targetDesire = "target_desire"
        case gateWinM = "gate_win_m"
        case maxSpeedMph = "max_speed_mph"
        case distOk = "dist_ok"
        case speedOk = "speed_ok"
        case signalOk = "signal_ok"
        case latOk = "lat_ok"
        case modelDesireProb = "model_desire_prob"
        case modelPredProb = "model_pred_prob"
        case madsPauseHint = "mads_pause_hint"
    }
}

public struct E2EDebug: Codable, Equatable, Sendable {
    public var earlyE2eEnabled: Bool?
    public var confirmNavTurns: Bool?
    public var experimentalMode: Bool?
    public var turnGate: TurnGate?

    enum CodingKeys: String, CodingKey {
        case earlyE2eEnabled = "early_e2e_enabled"
        case confirmNavTurns = "confirm_nav_turns"
        case experimentalMode = "experimental_mode"
        case turnGate = "turn_gate"
    }
}

public enum DistanceFormatter {
    public static func imperial(_ meters: Double?) -> String {
        guard let m = meters, m.isFinite else { return "--" }
        let clamped = max(0, m)
        let ft = clamped * 3.28084
        if ft >= 1000 {
            return String(format: "%.1f mi", clamped / 1609.344)
        }
        return "\(Int((ft / 10.0).rounded()) * 10) ft"
    }

    public static func eta(_ seconds: Double?) -> String {
        guard let s = seconds, s.isFinite, s > 0 else { return "--" }
        let mins = Int((s / 60.0).rounded())
        if mins >= 60 {
            return "\(mins / 60)h \(mins % 60)m"
        }
        return "\(max(1, mins)) min"
    }
}
