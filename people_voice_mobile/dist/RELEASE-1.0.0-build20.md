# The People Voice 1.0.0 (20)

Prepared December 9, 2026 with active promotion management and the carousel
image flicker fix.

## macOS local installer

- File: `The-People-Voice-1.0.0-build20.dmg`
- SHA-256: `4fc30afa88e3eba2a85306a13bb7fea90f06b0aedc1d38fd36de9373f687e8a1`
- Ad hoc signed for local testing; not notarized or suitable for public distribution.
- Built outside the synced Desktop directory.
- `codesign --verify --deep --strict` and `hdiutil verify` passed.
- The DMG mounted successfully. GUI launch could not be verified in this
  execution environment because LaunchServices returned `RBSRequestErrorDomain`.

## Validation

- 135 Flutter tests passed.
- 14 podcast service tests passed with Python 3.12.
- Flutter analysis reported only the two existing style notices in
  `lib/ui/article_link.dart`.

## TestFlight

Build 20 was uploaded successfully on December 10, 2026 at 16:51 UTC.
Xcode reported `Upload succeeded`, `Uploaded package is processing`, and
`EXPORT SUCCEEDED`. Processing completion and tester availability have not
yet been independently confirmed in App Store Connect.

- App Store Connect app ID: `6822493119`.
- iOS bundle: `com.fayettevillepeoplevoice.peopleVoice`.
- Version: `1.0.0 (20)`; minimum iOS: 15.0.
- Archive: `/private/tmp/people-voice-ios-build20/build/ios/archive/Runner.xcarchive`.
- The archive was built outside the synced Desktop folder and signed successfully.
- The first IPA export encountered a TLS error; a subsequent Xcode export/upload
  using the configured Apple account succeeded.
- Xcode reported the existing default launch image warning.

## December 10 verification and production limitation

- All 135 Flutter tests passed.
- All 14 backend tests passed in an isolated Python 3.12 environment.
- Flutter analysis reported only the two existing style notices in
  `lib/ui/article_link.dart`.
- iOS release configuration checks passed.
- Public website posts, categories, events, businesses, and promotion pricing
  returned HTTP 200; anonymous preferences returned HTTP 401 as expected.
- The separate podcast/promotion service initially returned Cloudflare 1033.
  On recheck it responded, but `/promotions/admin/active` returned JSON HTTP 404.
  The new promotion-management endpoint is therefore not available in production.
- SSH to the configured server timed out twice. No backend deployment was made.
  Deploy the updated `podcast_service/app.py` to
  `/opt/people-voice-podcasts/podcast_service/app.py`, restart
  `people-voice-podcasts`, and verify the route before testing active promotion
  management on the phone.
- Real-device flows, live payments, push delivery, and final TestFlight processing
  were not verified by this run.
