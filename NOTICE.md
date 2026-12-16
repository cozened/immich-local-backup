# Third-party notices

The image bundles a modified immich-archiver by PixelUnion, licensed under GNU AGPL version 3. Its license is retained at `engine/ARCHIVER-LICENSE`; exact upstream source, applied patch and regression tests are included at `/usr/share/immich-archiver-source` in the image.

Pinned upstream revision: `05d0522d0bf35a2440d624a9735df8edfb4e8a5f`.

Local changes filter the personal library by the API-key owner, validate Live Photo component ownership, add filename/template/symlink checks, disable HTTP redirects, verify supplied download checksums, check file-sync/close errors, and allow archive directories/sidecars to inherit destination access through their creation modes and the app-supplied child process mask. These local changes are not accepted or endorsed by PixelUnion.

Original Immich Local Backup code, documentation and packaging are licensed under GNU Affero General Public License version 3 only (SPDX: AGPL-3.0-only), as stated in LICENSE. Third-party components retain their respective notices and licenses. No endorsement by Immich or PixelUnion is implied.

The application license and exact source archive are included in the image at /usr/share/immich-local-backup and offered through the authenticated dashboard. The source archive includes the modified pinned archiver source and the application build inputs. Runtime configuration, API keys, dashboard passwords and backed-up media are excluded.
