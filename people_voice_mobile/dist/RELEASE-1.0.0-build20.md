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

Build 20 was not uploaded. The local keychain exposes the Apple certificates
but no accessible private signing key, so Xcode cannot sign the iOS archive
(`errSecInternalComponent`). Install or import the matching private signing
certificate into the login keychain before exporting and uploading this build.
