# The People Voice 1.0.0 (19)

Created December 8, 2026 from the workspace including the Saved and Community card layout fixes.

## macOS local installer

- File: `The-People-Voice-1.0.0-build19.dmg`
- SHA-256: `bf2c43ba1b7ad1f34dfac495ba1cdcca7fe74c8481537a496f07af4a4bc29718`
- Apple Development signed; intended for local use, not notarized public distribution.
- Built outside the synced Desktop directory. The local package uses the library validation exception documented in `docs/LOCAL_MACOS_DMG.md`; production entitlements were not changed.
- Deep strict signature verification passed on the staged and mounted app.
- DMG checksum verification passed. Mounted read-only, launched the bundled app, and confirmed its process remained running and its bundle reported build 19.

## Validation

- 134 Flutter tests passed.
- Updated the article column regression test to account for the existing 16-point row spacing.
- Flutter analyze reported only two existing style notices in `lib/ui/article_link.dart`.
- iOS Release archive compiled successfully: version 1.0.0 (19), iOS 15+, bundle `com.fayettevillepeoplevoice.peopleVoice`.
- Flutter reported the existing default launch image warning.

## TestFlight

Upload and processing verification in progress.
