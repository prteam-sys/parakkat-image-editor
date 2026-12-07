# Sparkle setup — one-time, by Vivek

1. Add Sparkle to the app (free, open source): https://sparkle-project.org/
   Either via Swift Package Manager in a thin native wrapper, or the
   `pyupdater`/`sparkle-py` bridge if staying pure-Python — decide this at
   first real packaging attempt based on what py2app + Sparkle integration
   looks like in practice that week; both are free, this is a build-detail
   choice, not a cost or architecture one.
2. Generate the ed25519 signing keypair ONCE:
   `generate_keys` (ships with Sparkle's release tools).
3. Store the PRIVATE key in this repo's GitHub Actions secrets
   (`SPARKLE_PRIVATE_KEY`) — never commit it.
4. Put the PUBLIC key in the app's Info.plist as `SUPublicEDKey` (committed,
   it's public by design).
5. Point the app's `SUFeedURL` at
   `https://ecommanagerparakkatjewels.github.io/parakkat-image-editor/appcast.xml`
   (GitHub Pages, free, served from this repo).
6. Every tagged release (`git tag v0.2.0 && git push --tags`) triggers
   `build-and-release.yml`, which builds the .app on a macOS GitHub Actions
   runner, signs the appcast entry with the private key secret, and
   publishes both the .app zip and the updated appcast.xml.

Sanal never touches any of this — he just gets a "new version available"
prompt in the app, approves the first-run Gatekeeper warning once (per the
zero-spend decision), and it updates.
