# Native Unraid installation and publication

## Public registry installation

Images are published with unique version tags and the moving `ghcr.io/cozened/immich-local-backup:beta` tag. The public [native template](../packaging/unraid-native.xml) uses `:beta`. Follow [Unraid installation](UNRAID.md) for a fresh installation or switching an existing pilot without moving its data. Community Apps submission/review remains pending.

## Runtime and login

The native template uses a short root bootstrap with only CHOWN/SETUID/SETGID/KILL capabilities. It changes ownership only on empty root-owned mount directories, then drops to the application UID/GID before starting the web server. KILL lets Docker's root init process forward shutdown to the non-root app. Configuration directories are prepared as private; archive mount permissions are retained. New archive folders/media follow the destination permissions and default ACLs. Existing trees are never recursively chowned or chmodded. Existing folders owned by a different UID require a matching PUID or a separate empty destination.

Set **Admin username** and **Admin password** in the Unraid template. The username defaults to `admin` when blank on a new installation. A custom password needs at least 4 characters. On a fresh installation, blank password uses the shared default `immich-backup`; changing it is optional. Nonempty values replace the saved dashboard login on startup; blank values retain it, so the fields can be cleared after a successful login. Existing logins remain unchanged when both fields are blank. The old r5 `ILB_SETUP_PASSWORD` still works for first use only. Custom credentials are saved atomically together in mode-600 `dashboard-auth.json`; legacy `dashboard-token` is used only when no new credential file exists. The browser uses the normal Sign in page, with password-manager autocomplete and cookie sessions. Set HTTPS cookies (`ILB_COOKIE_SECURE=true`) only when accessing through HTTPS; leave false for direct LAN HTTP. API keys are entered only in the authenticated webpage. Source downloads exclude runtime environment, credentials and media.

## GitHub source and registry

The project owner is `cozened`. The public source repository is `https://github.com/cozened/immich-local-backup` and images use `ghcr.io/cozened/immich-local-backup`. The source and first beta image are public; an anonymous registry request matched the digest pulled by the Unraid pilot. A [fresh Linux VM installation and reboot](FRESH-INSTALL-VM.md) passed with the published image. A registry-backed Unraid installation/upgrade still needs the supervised check.

Prepare a clean source tree from the development folder:

```bash
python3 packaging/release.py prepare \
  --github-owner cozened \
  --image ghcr.io/cozened/immich-local-backup \
  --version 0.1.0-beta.2
```

This only creates local files in `dist/release/`: `github/` contains curated source, license, workflow and native template, with `ca_profile.xml` at its root; `release.json` describes the version/image/source. Research notes, runtime config, API keys, photos, Git metadata and existing artifacts are excluded. No Codeberg mirror or Docker Hub account is required. The older `--codeberg-owner` option remains available for legacy preparation.

The output folder must be empty. Preparation does not create repositories, push code/images, accept terms or submit to Community Applications. The local workspace path does not control where Git hosts the project.

## Test and publish

The pinned GitHub Actions workflow builds and tests on pushes to main, pull requests and manual runs, without publishing images. Publishing a GitHub beta release tagged, for example, `v0.1.0-beta.2` invokes a separate package-write job using the temporary `GITHUB_TOKEN`. It builds/tests before pushing the version tag and moving `beta` tag. No personal registry token is stored in the workflow.

For equivalent local verification with no push:

```bash
python3 packaging/release.py verify dist/release/release.json
```

For a deliberate local image publication, log into GHCR locally first, then run:

```bash
python3 packaging/release.py publish dist/release/release.json
```

Build/test includes Linux amd64, the application/engine/source suite as a non-root user, isolated root cleanup/bootstrap tests without a Docker socket, and a disposable native-container setup/shutdown check. Any failure stops publication. Use a new version for every release; do not reuse published version tags. Native arm64 remains outside the tested release scope.

GHCR packages initially default to private. Before distributing the public template, set the intended package visibility to public and verify an anonymous pull from a fresh client. Private source or a passing workflow alone does not make an installable public release.

The Docker template points to `:beta`, so Unraid can check the registry for new images and use its normal Update action. The app does not access the Docker socket or update itself. Unattended application of updates remains an Unraid host preference; leave it off during the pilot so updates do not interrupt a family backup. Publishing a new image and applying it on Erebus are separate operations. Stop/pause controls and retained-data checks remain available after replacement.

## Submit the Community Applications candidate

After the source/image are actually public and tested on Unraid, submit the GitHub repository containing the native template, LICENSE and ca_profile.xml. The registry-backed native template is the only app XML in the repository. The private pilot installer and notification bridge have been removed. Use the CA portal's Validate and Scan steps, then submit it for review. Approval/catalog timing is external and is not guaranteed overnight. Submitting also involves the portal's own terms; the project tooling does not accept them or send messages on your behalf.

The first beta release build/test/push succeeded on GitHub, and an anonymous GHCR manifest read matched the image downloaded on Unraid. A registry-based Unraid installation/upgrade, host reboot persistence and Community Apps review still require their own checks.
