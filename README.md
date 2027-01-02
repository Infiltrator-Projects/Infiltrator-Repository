# Package Repository — Beta

**Project copyright:** © 1993-2026 Shannon Smith

Package Repository is the distribution layer for the Linux applications published by Shannon Smith. Each application remains independently developed and released in its own repository; this project turns approved GitHub Release packages into a normal APT source and a browsable software centre.

## Engineering ethos

What does it take to build a normal, inspectable APT source from first principles without making publication depend on opaque repository services? Package Repository owns the rules that discover, verify, retain and publish approved release artifacts.

APT, Debian metadata and GitHub releases define external interfaces the repository must interoperate with; they do not own this project's publication policy. Repository state, package selection, retention, catalogue generation, verification and release materialisation remain first-party behaviour. Small external command-line tools may provide replaceable mechanisms, while the semantics that decide what is published stay in this source tree and are regression-tested.

The project values deterministic, explainable publication over novelty. A new dependency or workflow is adopted only when it improves correctness, resilience, security or maintainability without surrendering the repository's source of truth.

## Current applications

- InfiltratorOS
- System Monitor
- System Settings
- Software
- Files
- Graphics (shared library)
- Intuition (shared library)
- GadTools (shared library)
- ASL (shared library)
- Image Viewer
- Calendar
- Slicer
- Defragmenter
- InfiltratorFS
- Calculator
- MBLink
- JAGLink
- FORDLink
- AUDILink
- BMWLink
- Egypt
- WHERE'S WALLY
- Intune Zabbix Bridge
- RunnerScope
- Backyard Racer

InfiltratorFS also publishes three separately versioned support packages through the same repository: Desktop Integration, GNOME Disks Integration and libblockdev Integration.

The 31 `Calendar-*` and 23 `Clock-*` repositories each own their copied implementation, tests, generic Debian package, native source installer and source archive. Common (`Libraries`) retains its original implementations and owns the shared resource ABIs, discovery, validation, loading and policy integration. Each independent provider package owns one module and its documentation; its `Replaces` declaration transfers that module from the earlier `infiltrator-calendar-resources` package. Removing Calendar, Files or another consumer leaves the individual provider packages installed. InfiltratorOS 1.0.192 builds and installs all 54 from their published source RUNs. The central APT index publishes their generic Debian packages. Modules install in `/System/Libraries/Calendars` and `/System/Libraries/Clocks`. The matching manuals live under `/System/Resources/Manuals`. Common’s combined package is retired from current APT indexes; historical Common release assets remain unchanged.

InfiltratorOS 1.0.193 adds the `expansion`, `filesystem` and `dos` packages. They own `Expansion.so`, `Filesystem.so` and `DOS.so` in `/System/Libraries`. DOS depends on the Filesystem registry. All 48 driver packages still own individual modules in `/System/Libraries/Filesystems`. The full installation builds the three libraries from their public native installers. APT also carries their portable amd64 packages.

InfiltratorOS 1.0.193 builds Graphics, Intuition, GadTools, ASL, Image Viewer and all 25 file providers from their own native installers by default. The seven image providers are JPEG, PNG, SVG, BMP, AVIF, GIF and TIFF. Each offers thumbnails, reading and writing. Standalone installers install only the selected package. Image formats are a separate choice.

Image Viewer 0.2.12 uses GadTools for shared menu labels, keyboard shortcuts and controls. Intuition manages windows and input and uses Graphics to fill menu backgrounds and draw lines and ellipses. ASL supplies the graphical file chooser. Graphics, Intuition, GadTools and ASL each install their own module in `/System/Libraries/Interface`. Choose File → Open, press Ctrl+O or drop pictures or folders onto the viewer.

The seven image plugins use version 0.2.3. The other 18 providers use version 0.0.5 and accept only test records. Modules use the lowercase project name, such as `image-jpeg.so` and `video-h264.so`. Debian package names match the module names without the extension, such as `image-jpeg` and `video-h264`. The installation directories are unchanged.

The allow-list lives in `catalogue/apps-source.json`. A catalogue application is published only when a release contains exactly the expected primary `.deb` asset. Product-owned supplemental `.deb` packages may also be declared for APT-only publication; they are independently verified and indexed without creating duplicate Software Centre cards. Entries marked pending remain hidden until their first eligible release appears. Multi-package releases can declare an asset-version extraction rule so every Debian package is validated against its own package version rather than being assumed to share the parent release tag.

## Repository behaviour

Every publish run:

1. reads recent non-draft, non-prerelease GitHub Releases for each approved project;
2. retains up to five recent package versions per application;
3. downloads the matching `.deb` files;
4. requires and verifies each GitHub release asset SHA-256 digest;
5. reads package metadata from the `.deb` itself with `dpkg-deb`;
6. generates multiversion APT `Packages`, `Packages.gz` and `Release` metadata;
7. publishes SHA256/SHA512 APT `by-hash` paths and retains verified previous index bytes for 24 hours across CDN/cache transitions;
8. generates the software-centre catalogue from the same verified packages; and
9. deploys the result to GitHub Pages.

A missing latest package, ambiguous release asset or SHA-256 mismatch fails the publication rather than silently publishing questionable content.

Slicer starts its Infiltrator product version at `0.0.1`. The mistakenly inherited `2.9.6` DEB is explicitly retired from APT discovery; it must not outrank the corrected product version. Its original GitHub tag and assets remain intact.

## APT installation diagnostics

Files is published as Debian package `files` (the graphical executable is
also named `files`). To check whether the package is already installed and
which version the beta repository exposes:

```bash
dpkg-query -W files
sudo apt update
apt-cache policy files
sudo apt install files
```

An installed package is not proof that APT can upgrade it: `apt-cache policy`
must show the Infiltrator beta source and a candidate version. New GitHub
releases are not automatically visible until the central APT publisher has
generated and deployed the index. APT sources must reference the current
`infiltrator-projects.github.io` beta URL, not an old organisation URL.

When investigating a newly tagged Files release (such as 0.1.42), verify the
*public catalogue* independently of the source repository's green release run.
The central publisher accepts application-release dispatches and performs
periodic recovery checks, but GitHub Actions scheduled runs can be delayed or
skipped. If the latest release is absent, inspect the central publisher's run
history rather than repeatedly reinstalling the current APT candidate:

```bash
# Run from the publisher checkout after building the repository tool.
curl -fsSL https://infiltrator-projects.github.io/Infiltrator-Repository/catalogue/apps.json |
  build/repository-tool app-field - files version
```

Only after that version reaches the central catalogue should a fresh
`sudo apt update` be expected to expose it through `apt-cache policy files`.
This distinguishes a source-release success from an actual APT publication.

## Add to Linux Mint

The primary beta suite is:

```text
deb [trusted=yes arch=amd64] https://infiltrator-projects.github.io/Infiltrator-Repository beta main
```

The Software Centre setup command normalises earlier repository entries without editing unrelated APT sources. It removes only lines that reference either the pre-organisation or current Infiltrator repository URL, then writes exactly one current beta entry. This makes repeated setup safe and prevents unsigned-to-signed transitions from leaving conflicting APT options:

```bash
OLD='https://the-first-infiltrator.github.io/Infiltrator-Repository'
NEW='https://infiltrator-projects.github.io/Infiltrator-Repository'
for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list; do
  [ -f "$f" ] || continue
  sudo sed -i -e "\\#$OLD#d" -e "\\#$NEW#d" "$f"
done
echo 'deb [trusted=yes arch=amd64] https://infiltrator-projects.github.io/Infiltrator-Repository beta main' \
  | sudo tee /etc/apt/sources.list.d/infiltrator-beta.list
sudo install -d -m 0755 /etc/apt/preferences.d
curl -fsSL "$NEW/infiltrator-calendar.pref" \
  | sudo tee /etc/apt/preferences.d/infiltrator-calendar >/dev/null
sudo apt update
sudo rm -f /var/cache/mintinstall/pkginfo.json
rm -f "$HOME/.cache/mintinstall/pkginfo.json"
```

Mint/Ubuntu also publishes an unrelated `calendar` utility with a higher numeric version. Setup installs a preference for `Package: calendar`, `Pin: release o=Infiltrator`, priority 999, so new installations and normal upgrades select Infiltrator Calendar. A version preference at priority 1000 preserves deliberately installed `+nativepgo` builds. The origin preference does not force replacement of an installed newer distribution utility; an explicit versioned install selects the displayed Infiltrator release when replacing the namesake. This policy applies only to `calendar`. The Software Centre's install command also names the displayed package version explicitly. Mint qualification verifies the candidate and installed version against the published catalogue before testing Calendar's native runtime and resource preservation.

Linux Mint Software Manager keeps its own package cache. The setup command invalidates both the system and invoking user's Mint Software Manager caches after refreshing APT so newly added or renamed repository applications are rebuilt from the current APT package set. No repository metadata package is installed.

The primary suite is `beta`. The publisher also emits `alpha` metadata for compatibility with existing APT entries. Both suites use the same verified package set and qualification gates. The `stable` suite remains reserved for a future stable channel.

## Signing readiness

No private signing key is stored in this repository.

The publisher supports optional GitHub Actions secrets:

- `APT_SIGNING_KEY_B64` — base64-encoded private OpenPGP signing key;
- `APT_SIGNING_KEY_FINGERPRINT` — exact fingerprint to use;
- `APT_SIGNING_PASSPHRASE` — optional key passphrase.

When configured, the build creates `InRelease`, `Release.gpg` and `repository-key.gpg`. The web software centre automatically changes its installation instructions from `trusted=yes` to a dedicated `signed-by=` keyring.

Until those secrets are deliberately configured, the site clearly identifies the repository as an unsigned beta.

A local helper is provided at `scripts/create-signing-key.sh`. It creates a dedicated two-year APT signing key outside the repository and writes the two values that must be added as GitHub Actions secrets. The private key output must never be committed to Git.

## Validation

Release automation is built as a portable C++17 command-line tool
(`scripts/repository-tool.cpp`). GitHub Actions compiles it with the system
compiler and uses it for verified Intune mirroring and private-payload
materialisation. The tool consumes generic primitives from Common where the contract is product-neutral: output escaping and durable file publication belong to Common, while Debian/APT metadata, GitHub release discovery, retention, signing, mirroring and catalogue semantics remain local to this repository. The static Software Centre consumes Common's neutral web design adapter but keeps repository-specific status and package presentation locally. Pages artifact deployment is delegated to Common's reusable deployment action. It uses `curl`, `sha256sum`, `base64`, and `dpkg-deb`
from the runner rather than embedding protocol or Debian implementations.
The production release path is C++17. The former Python publisher, mirror
materialiser and Intune synchroniser have been removed rather than retained as
a second implementation. Regression tests invoke the compiled C++ executable,
so a green workflow validates the code that actually publishes the repository. Slicer publication has a regression fixture with both `v0.0.1` and the mistaken `v2.9.6` release, proving that only the corrected product package reaches the catalogue and APT indexes.

The `publish` command performs release discovery, authenticated GitHub API
access when `GITHUB_TOKEN` is available, published-mirror reuse, asset/hash
validation, five-version retention, catalogue generation, package indexing,
by-hash metadata, generated timestamps, and optional OpenPGP signing.
`dpkg-scanpackages`, `apt-ftparchive`, `curl`, and GnuPG remain
distribution tools invoked by the C++ executable.

`site/index.html` remains a static GitHub Pages application. It is copied into
the generated Pages artifact; converting it into a server-side C++ page would
break offline/static hosting and is neither necessary nor supported.

Every non-scheduled publish runs the signing self-test. The heavier Mint lifecycle test runs on manual workflow dispatch, or on an explicitly tagged promotion push containing `[mint-e2e]`, after publication succeeds.

The signing self-test creates a disposable CI-only OpenPGP key, signs the `alpha` and `beta` suites through the real repository signing code, imports the generated public key into a fresh keyring and verifies both `InRelease` and `Release.gpg`.

The Mint lifecycle test downloads the Linux Mint 22.3 Cinnamon ISO from the kernel.org Linux Mint mirror, verifies the ISO against its published SHA-256 list, extracts the genuine Mint `filesystem.squashfs`, and performs APT testing inside that clean Mint userspace. It checks repository discovery for the published package set, installs an older System Monitor and upgrades it to the current version, installs and removes the standard desktop applications, and runs `apt-get check` throughout. InfiltratorFS is dependency-resolved but not kernel-loaded in the chroot because DKMS runtime validation requires a booted Mint kernel. WHERE'S WALLY and Intune Zabbix Bridge are retrieved and Debian-metadata validated because complete installation also requires external Zabbix packages.

## Runner placement

Repository publication, signing checks and the Mint chroot test use GitHub-hosted `ubuntu-latest` runners. They do not occupy the organisation’s self-hosted Linux desktop runners. An idle desktop runner monitor does not mean repository publication has stopped; check this repository’s Actions runs.

## Publication

GitHub Actions publishes on pushes to this repository's `main`, on manual request, on `application-release` repository dispatches from source projects when their dispatch credential is available, and from its own five-minute pull schedule using GitHub's canonical `*/5` cron form. GitHub scheduled workflows and cross-repository dispatch are both treated as recoverable triggers rather than publication state: source release workflows verify the public catalogue after requesting publication, while this repository's release watcher independently detects catalogue/release drift. A central `main` push remains the authoritative immediate pull refresh when a newly released application must be indexed without waiting for GitHub's scheduled-run queue. Intune Zabbix Bridge is public and its release mirror is pulled and SHA-256/package-metadata verified without a PAT or cross-repository secret before publication. Scheduled runs refresh packages without re-downloading the multi-gigabyte Mint ISO; the signing self-test runs on non-scheduled publication, while the Mint lifecycle test runs only on manual dispatch.

Live software centre:

`https://infiltrator-projects.github.io/Infiltrator-Repository/`

## Architecture

```text
Approved application repositories
            ↓
      GitHub Releases
            ↓
  verified SHA-256 .deb files
            ↓
 Infiltrator-Repository build
       ↙              ↘
APT multiversion       catalogue JSON
metadata + by-hash          ↓
       ↘              ↙
          GitHub Pages
                ↓
        Linux Mint / APT
```

## Website family contract

The Software Centre is the distribution surface of the same website family as `ssmithnet.net`. The [publication workflow](.github/workflows/publish.yml) owns the immutable `ssmithnet.net` family source revision and copies its self-contained typography, graphics and interaction layer into the Pages artifact. The shared acceptance test from that same immutable commit checks canonical metadata, landmarks, navigation, local assets and the three real Corpo font files.

Common remains the lower-level neutral design and infrastructure dependency. Its immutable revision is owned by the [publication workflow](.github/workflows/publish.yml), alongside the family source pin. During pre-release estate development, Package Repository tracks the latest qualified Common contract directly and must not lag by more than five published Common releases. Package Repository owns catalogue behaviour, APT setup and package presentation. Application icons are extracted from the verified current DEB when the package contains a standard application icon, so a released icon update follows the package rather than a separate website illustration map; the compact built-in symbols are only a fallback for packages without a GUI icon.

Without optional modules, consumers use normal host Gregorian dates, system time
and system timezones. Installing the Common-owned resource package through APT
adds shared capabilities. Calendar, Files and System Settings suggest that pack
and contain no custom fallback implementation. InfiltratorOS requires the current
resource release so its normal install populates the system resource folders.

## Independent calendar and clock releases

The source catalogue includes all 31 calendar and 23 clock repositories. Each contributes exactly one generic amd64 Debian package; its native installer remains in its own release. For example, `Calendar-Gregorian` publishes `calendar-gregorian` and `Clock-Standard-24` publishes `clock-standard-24`. InfiltratorOS downloads the RUN and builds each provider aggressively on the target machine. Native package versions include `+native1`, so an equal-version generic repository package does not replace local CPU tuning. Provider packages declare `Replaces: infiltrator-calendar-resources` for their own module’s ownership transition. Common preserves its original source and historical releases while its new SDK releases contain no resource Debian package. Custom calendars own their filtered translation catalogues. All 54 providers now have qualified 1.0.0 releases and are required catalogue sources.

OFS is published as `filesystem-ofs` from `Filesystem-OFS`.
The native snapshot at `catalogue/native-installers-v2.json` adds OFS to the
62-component set. The original `native-installers.json` retains its exact
61-component set for existing OS releases. Both are generated in one pass
from the same catalogue and verified immutable assets.

### Publishing Image Viewer, Graphics, Intuition, GadTools and ASL

A main-branch catalogue version update with Image Viewer, Graphics, Intuition, GadTools or ASL in its commit message can reuse the last successful deployment. The publisher compares the source revisions and app records and requires a matching live repository, catalogue and compressed package index. It accepts only changes to these five descriptions and version floors, the README and the independently maintained native installer catalogue.

When the previous snapshot is current, the publisher downloads its verified Pages archive once and replaces just the five desktop package families. It retains the other package files and index records, signs both suites and preserves clients' older by-hash indexes. Missing, expired or mismatched archives use the full build. Scheduled and manual rebuilds still discover all releases.
