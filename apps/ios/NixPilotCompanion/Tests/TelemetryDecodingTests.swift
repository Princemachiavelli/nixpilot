import XCTest
@testable import NixPilot

final class TelemetryDecodingTests: XCTestCase {
    func testDecodesFullNavBridgeBlePayload() throws {
        let json = """
        {
          "destination": {
            "latitude": 33.7901,
            "longitude": -118.1234,
            "place_name": "Trader Joe's",
            "place_details": "Long Beach, CA"
          },
          "navigation_enabled": true,
          "early_e2e_enabled": true,
          "confirm_nav_turns": false,
          "gps": {
            "source": "gpsLocationExternal",
            "latitude": 33.78,
            "longitude": -118.12,
            "bearing_deg": 92.4
          },
          "instruction": {
            "maneuver_type": "turn",
            "maneuver_modifier": "left",
            "maneuver_distance_m": 26.8,
            "primary_text": "E Willow St",
            "secondary_text": "",
            "distance_remaining_m": 1820.0,
            "time_remaining_s": 240.0,
            "lanes": [
              {"active": true, "active_direction": "left", "directions": ["left"]},
              {"active": false, "active_direction": "straight", "directions": ["straight"]}
            ]
          },
          "car": {
            "v_ms": 6.5,
            "v_mph": 14.5,
            "steer_act_deg": -2.1,
            "steer_cmd_deg": -2.4,
            "steer_out_deg": -2.4,
            "steer_err_deg": -0.3,
            "steer_rate_deg": 0.5,
            "steer_torque": 4.0,
            "enabled": true,
            "lat_active": true,
            "long_active": false,
            "left_blinker": true,
            "right_blinker": false,
            "left_blindspot": false,
            "right_blindspot": false,
            "steering_pressed": false,
            "standstill": false,
            "gas_pressed": false,
            "brake_pressed": false,
            "cruise_enabled": false,
            "steer_fault": false
          },
          "desires": {"turnL": 0.94},
          "model": {
            "path": [[0.0, 0.0], [10.0, -0.4], [25.0, -4.2]],
            "lane_lines": [[[0.0, -1.8], [20.0, -1.9]]],
            "lane_probs": [0.88],
            "road_edges": [[[0.0, -3.5], [20.0, -3.6]]]
          },
          "model_plan": {
            "action_curv": 0.0124,
            "action_accel": -0.35,
            "should_stop": false,
            "plan_curv_near": 0.0180,
            "plan_curv_peak": 0.0420,
            "path_y_15m": -1.45,
            "path_y_30m": -6.20,
            "left_edge_5m": -3.1,
            "right_edge_5m": 4.4,
            "turn_plan_weight": 0.82,
            "turn_speed_scale": 1.0,
            "turn_curb_scale": 1.0,
            "exec_ms": 29.4,
            "frame_drop_pct": 0.0,
            "confidence": "green",
            "engaged_prob": 0.97,
            "hard_brake_pred": false,
            "lane_change_state": "off",
            "lane_change_dir": "none",
            "desire_state": {"turnL": 0.94, "turnR": 0.0},
            "desire_pred": {"turnL": 0.96, "turnR": 0.01},
            "disengage": {"gas": 0.02, "brake": 0.05, "steer": 0.08},
            "lead": {"prob": 0.91, "d_rel": 28.4, "v_rel": -1.2}
          },
          "controls_plan": {
            "topics_alive": {"model": true, "car": true, "ctrl": true, "nav": true},
            "curv_actual": 0.0110,
            "curv_desired": 0.0124,
            "sd_state": "enabled",
            "panda_allowed": true,
            "safety_tx_blocked": 0
          },
          "e2e_badge": {"label": "TURN L", "tone": "green"},
          "e2e_debug": {
            "early_e2e_enabled": true,
            "confirm_nav_turns": false,
            "experimental_mode": false,
            "turn_gate": {
              "status": "APPROACH",
              "tone": "amber",
              "blocker": "DIST_OUTSIDE_WIN",
              "summary": "DIST 26.8m > gate 18.0m · model pred 96%!",
              "target_desire": "turnL",
              "gate_win_m": 18.0,
              "nav_dist_m": 26.8,
              "max_speed_mph": 25.0,
              "dist_ok": false,
              "speed_ok": true,
              "signal_ok": true,
              "lat_ok": true,
              "model_desire_prob": 0.94,
              "model_pred_prob": 0.96
            }
          }
        }
        """
        let frame = try JSONDecoder().decode(TelemetryFrame.self, from: Data(json.utf8))
        XCTAssertEqual(frame.destination?.displayTitle, "Trader Joe's")
        XCTAssertEqual(frame.car?.vMph, 14.5)
        XCTAssertEqual(frame.e2eBadge?.label, "TURN L")
        XCTAssertEqual(frame.e2eDebug?.turnGate?.blocker, "DIST_OUTSIDE_WIN")
        XCTAssertEqual(frame.modelPlan?.execMs, 29.4)
        XCTAssertEqual(frame.controlsPlan?.pandaAllowed, true)
    }

    func testDecodesMinimalOffroadFrame() throws {
        let json = """
        {"destination":null,"navigation_enabled":true,"early_e2e_enabled":true}
        """
        let frame = try JSONDecoder().decode(TelemetryFrame.self, from: Data(json.utf8))
        XCTAssertNil(frame.destination)
        XCTAssertNil(frame.car)
        XCTAssertEqual(frame.earlyE2eEnabled, true)
    }
}
