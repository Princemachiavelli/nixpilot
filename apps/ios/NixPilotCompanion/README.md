# NixPilot Companion (iOS)

Native SwiftUI + CoreBluetooth iOS companion app for comma four running `nixpilot-nav-bridge-ble.service`.

Works **over Bluetooth LE with zero LTE** while Wireless CarPlay owns the iPhone's Wi-Fi radio.

## Features

- **Auto-connect BLE GATT (`7a6e0001-4e69-7850-696c-6f744e617600`)**: background central restoration and automatic reconnect when you enter the car.
- **HUD tab**: live speed, MADS/engaged state, Early E2E badge, active turn maneuver + lane arrows, 2D bird's-eye model path/lanes/road-edges canvas, and steering/blindspot telemetry.
- **Model tab**: live Early E2E Turn Gate status & blocker diagnostics, Desire State vs. Model Prediction bars, curvature/turn-plan blend metrics, longitudinal/controls status, and one-tap raw JSON snapshot copy.
- **Navigate tab**: one-tap clipboard Maps link sender, MapKit place search, raw URL/coordinate entry, active destination launcher (Google Maps / Apple Maps), and offline BLE-synced destination history.
- **Apple Maps Share Sheet Shortcut**: built-in `SendDestinationToNixPilotIntent` (`AppIntents`) works over BLE with zero LTE.
- **CarPlay ready**: includes `CarPlaySceneDelegate` (live status + one-tap recent destinations on the head unit), gated by `carplay_entitlement=true` once Apple approves `com.apple.developer.carplay-driving-task`.

## TestFlight Setup (One-Time, ~5 Minutes)

Once your Apple Developer ($99/yr) account is active:

1. **Create Bundle ID & App**:
   - In Apple Developer Portal → *Identifiers*, register an App ID (e.g. `com.nixpilot.companion` or `com.<yourname>.nixpilot`).
   - In App Store Connect → *Apps*, create a new iOS app using that exact Bundle ID.
2. **Create App Store Distribution Certificate & Profile**:
   - Create an **Apple Distribution** certificate and export it as `.p12` (with password).
   - Create an **App Store Connect** provisioning profile for your Bundle ID and download the `.mobileprovision` file.
3. **Create App Store Connect API Key**:
   - In App Store Connect → *Users and Access → Integrations → App Store Connect API*, generate an **App Manager** key and download `AuthKey_<KEY_ID>.p8`.
4. **Add GitHub Repository Secrets** (*Settings → Secrets and variables → Actions*):
   - `APPLE_TEAM_ID` — 10-character Apple Team ID
   - `IOS_BUNDLE_ID` — your registered Bundle ID (e.g. `com.nixpilot.companion`)
   - `IOS_DIST_CERT_P12_BASE64` — `base64 -w0 dist.p12`
   - `IOS_DIST_CERT_PASSWORD` — password used when exporting `.p12`
   - `IOS_PROVISION_PROFILE_BASE64` — `base64 -w0 profile.mobileprovision`
   - `ASC_API_KEY_ID` — App Store Connect Key ID
   - `ASC_API_ISSUER_ID` — App Store Connect Issuer UUID
   - `ASC_API_KEY_P8_BASE64` — `base64 -w0 AuthKey_<KEY_ID>.p8`
5. **Trigger TestFlight Upload**:
   - Go to **Actions → iOS Companion → Run workflow** and set `upload_testflight = true` (or push a tag like `ios-v1.0.0`).
   - Your iPhone receives a TestFlight notification within ~5 minutes.

## Enabling CarPlay Later

1. Submit the one-page CarPlay Driving Task entitlement request at `https://developer.apple.com/contact/carplay/` requesting **Driving Task** (`com.apple.developer.carplay-driving-task`).
2. Once approved, enable the capability on your App ID, regenerate your `.mobileprovision`, update `IOS_PROVISION_PROFILE_BASE64`, and run the workflow with `carplay_entitlement = true`.
