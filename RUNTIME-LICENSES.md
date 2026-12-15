# Farside runtime artifact license inventory

**Status: AMD64 and ARM64 OS package inventories verified for local alpha images. Release notice review remains open.** This inventory records artifacts pinned in the runtime Dockerfiles, package coverage on the local images, and notices packaged with uBlock Origin.

## Direct runtime artifacts

| Artifact | Pinned identity in this repository | License evidence | Coverage status |
|---|---|---|---|
| Farside original source | Repository source; see [`LICENSE`](LICENSE) | AGPL-3.0-only | Recorded |
| LinuxServer Firefox image | `lscr.io/linuxserver/firefox@sha256:3d7674ea77873beb872c7a8e2e24f0c5cab27895d83926c96f30820cfaf5d2f6`; local OCI metadata reports `1162.0build1-1xtradeb1.2404.1-ls143` | The image's `org.opencontainers.image.licenses` label is `GPL-3.0-only`. This is the upstream image's declared license metadata, not a statement that every bundled package uses GPL. | Label checked; bundled package inventory open |
| Mozilla Firefox | Supplied by the pinned LinuxServer image above | Mozilla says executable software such as Firefox is made available under the MPL; Mozilla also notes projects may contain components under other terms. | Main project license recorded; bundled component notices open |
| FFmpeg decoder libraries | The Firefox image installs Ubuntu 26.04's `libavcodec62` with its dependencies; the local AMD64 build resolved `7:8.0.1-3ubuntu2`. | The distro copyright file records LGPL, GPL and other file-specific licenses. | Preserve each installed package's copyright file and include added dependencies in any published image inventory. |
| uBlock Origin extension | Installed XPI SHA-256 `5ffd52b863d5a02a639423e90252f7a7f8866c5599e360970f4d1f69dfc4b74a`; manifest version `1.77.4` | The archive's `LICENSE.txt` identifies GNU GPL version 3. The archive also carries separate notices for js-beautify, csstree, hsluv, CodeMirror, URLhaus filters, Inter and Metropolis fonts, and Font Awesome. | Main license and archive notices observed; third-party license terms need individual classification |
| NGINX web runtime | `nginx:1.29-alpine@sha256:5616878291a2eed594aee8db4dade5878cf7edcb475e59193904b198d9b830de` | Upstream NGINX Open Source repository identifies its license as BSD-2-Clause. | NGINX source license recorded; Alpine and image package inventory open |
| Python broker runtime | `python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7` | CPython is under the Python Software Foundation License Version 2; CPython documents additional licenses for incorporated software. | Interpreter license recorded; Debian and bundled package inventory open |
| Node build stage | `node:22-alpine@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498` | Node.js project states MIT; it also depends on libraries with separate licenses. This is a build-stage artifact, not a final runtime layer. | Main project license recorded; build image package inventory open |
| npm dependency graph | `package-lock.json` | See [`DEPENDENCY-LICENSES.md`](DEPENDENCY-LICENSES.md), generated from lockfile-backed CycloneDX data. | 297 npm components have declared metadata; report is not a legal determination |
| Farside PWA bundle | Production build emits `/third-party-licenses.txt` in the web root. | Vite collects the installed license text for packages in the generated JavaScript. The current bundle contains MIT notices for React, React DOM, and Scheduler. | Verified in both web images at `818d7d2`. |

## ARM64 software bills of materials

Trivy 0.77.0 generated CycloneDX 1.7 SBOMs for the four locally built images at checkpoint `d3c2227`. The image IDs in the SBOMs matched Docker's image IDs. Each OS package name and full version, including any Debian epoch, matched the installed APK or dpkg database extracted without running the ARM64 containers. [Trivy SBOM documentation](https://trivy.dev/docs/v0.77/guide/supply-chain/sbom/)

| Runtime | Local Docker image ID prefix | Installed OS packages matched | OS packages with license metadata |
| --- | --- | ---: | ---: |
| Web | `4292b26f1074` | 71 | 71 |
| Firefox | `84b22eae7695` | 694 | 614 |
| Egress | `ca92f5eab70c` | 696 | 616 |
| Broker | `547c8b2fc174` | 87 | 83 |

The local evidence bundle is `test-results/alpha-runtime-sbom-d3c2227.tar.gz`. It contains the four SBOMs, an index with full image IDs, file checksums, and the notices listed below. These inventories cover the detected packages. The built frontend bundle, manually installed components such as the broker's CPython interpreter, and the deployment-supplied tabs XPI need separate provenance and notices.

The refreshed ARM64 web image at `dbe0f69` has its own local SBOM in `test-results/alpha-dbe0f69-arm64-web.cdx.json`. Its config digest is `sha256:387d28a7cf5145912f8ddc5961a0a36afe2f8c32b9fb6e9635095cccbded64a6`. Its layer IDs and 71 APK package records match the inspected image, and all 71 packages have license metadata.

The `a1fbeea` evidence bundle at `test-results/alpha-runtime-sbom-a1fbeea.tar.gz` includes new web, Firefox, and broker SBOMs and OS scans, plus the prior SBOM for the unchanged egress image. The SBOM image IDs and layer lists match all four local ARM64 images. The bundle includes full IDs, checksums, and nine notices from the same pinned uBlock artifact. Copy local evidence out of `test-results/` before running Playwright, which clears that directory.

The `4d72251` evidence bundle at `test-results/alpha-runtime-sbom-4d72251.tar.gz` includes the refreshed web, Firefox, and broker SBOMs and OS scans, the unchanged egress SBOM, and the nine uBlock notices. The layer lists match all four inspected ARM64 images.

The expanded ARM64 bundle at `test-results/alpha-runtime-sbom-4d72251-arm64.tar.gz` also verifies every installed APK or dpkg package name and version against its SBOM. It includes the packaged copyright files for all 164 records without SBOM license metadata, the installed CPython notice, and nine notices checked against the ARM64 Firefox image's pinned uBlock XPI. The copyright files match the corresponding AMD64 files byte for byte, including the two records for architecture-specific GCC packages. The archive retains the ARM64 copies and image IDs for release review.

To repeat an inventory on a final local image, set `image_ref` to its local tag:

```sh
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image_ref"
trivy image --image-src docker --format cyclonedx --output runtime.cdx.json "$image_ref"
sha256sum runtime.cdx.json
```

Match the SBOM's `aquasecurity:trivy:ImageID` property to the inspected ID. Record that ID, the platform, and the release revision with the output.

## uBlock Origin packaged notices

Nine license files were extracted from the ARM64 browser image's XPI after its SHA-256 matched the pinned artifact. The names below describe the terms in those files.

| Component | Packaged notice |
| --- | --- |
| uBlock Origin | GNU GPL v3 license text |
| js-beautify, css-tree, HSLuv, CodeMirror | MIT |
| URLhaus filter | CC0 1.0 |
| Inter | SIL Open Font License 1.1 |
| Metropolis | Unlicense |
| Font Awesome 4.7 | SIL Open Font License 1.1 for the font, MIT for styling files, and CC BY 3.0 for documentation |

## AMD64 release candidate inventory

The four production targets were built from the runtime source at `4d72251`. Trivy 0.77.0 produced CycloneDX inventories and OS vulnerability scans. Each SBOM matched the Docker image layers and every installed APK or dpkg package name and version.

| Runtime | Local image ID prefix | Installed OS packages | SBOM license metadata | High / critical scan records |
| --- | --- | ---: | ---: | ---: |
| Web | `7c79b2fe4102` | 71 | 71 | 0 / 0 |
| Firefox | `e68ad75bd5ed` | 707 | 627 | 0 / 0 |
| Egress | `2af0b64873df` | 709 | 629 | 0 / 0 |
| Broker | `d73be5afe17a` | 87 | 83 | 47 / 0 |

The local bundle at `test-results/alpha-runtime-sbom-4d72251-amd64.tar.gz` includes the complete image IDs and a checksum manifest. It includes the original package copyright files for all 164 AMD64 package records with missing SBOM license metadata, the notice from the installed CPython 3.13.18 interpreter, and the nine uBlock notices verified against the pinned XPI. The copyright files preserve the packaged terms for release review.

## Web notice refresh

The local bundle at `test-results/alpha-web-sbom-818d7d2.tar.gz` updates the web image evidence for both platforms. Docker identified the AMD64 build as `3ddcb6c031f3` and the ARM64 build as `bfe48031bf82`. Both images carry byte-identical PWA notices. Each Trivy 0.77.0 SBOM matches the local image ID, layers, and all 71 installed Alpine package names and versions. All 71 have license metadata, and the OS vulnerability scans reported zero high or critical records for either image.

The archive includes both notice files, full image IDs, APK databases, SBOMs, scan results, and the checksum manifest. Use this archive for the web images and the architecture-specific `4d72251` archives for the identical local Firefox, egress, and broker images. The SHA-256 of the web archive is `217ec5e7bc79d204915d2a192ad5a8f8f28dde7df413abba279c47e3072fdb37`.

The startup-feedback web builds supersede those two web images. The AMD64 image ID starts with `ec26611effc6` and the ARM64 image ID starts with `1cdfadda4d8d`. Their notice files have the same checksum as the earlier web builds. Both refreshed SBOMs match all 71 installed packages, and both OS scans reported zero high or critical records. The local evidence archive is `test-results/alpha-web-sbom-startup.tar.gz`, with SHA-256 `633129963db44bd0fb68bf0fa5d9c0881408e9dffb49dc7aaaf4c4475989120c`.

## Remaining release inventory work

- Match the SBOMs to the final published digests and review the collected copyright files for the packages without SBOM license metadata.
- Review manually installed components, the upstream Selkies client bundle, and the full XPI contents for additional notices and corresponding source. The inspected AMD64 Firefox image includes Selkies' Inter font and libopus-wasm notices under `/opt/selkies/share/selkies/fonts` and `/usr/share/selkies/web/codecs/libopus-wasm`.
- Preserve upstream notices for Firefox, LinuxServer, NGINX, Python, Node build tooling, and all transitive OS packages when distributing images.
- Re-run this review whenever any image digest, XPI checksum, or lockfile changes.

## Evidence commands

The observed Firefox image metadata and installed extension were inspected locally without network access:

```sh
docker image inspect lscr.io/linuxserver/firefox@sha256:3d7674ea77873beb872c7a8e2e24f0c5cab27895d83926c96f30820cfaf5d2f6 \
  --format '{{.RepoDigests}} {{index .Config.Labels "org.opencontainers.image.version"}} {{index .Config.Labels "org.opencontainers.image.licenses"}}'
docker run --rm --network none --read-only --tmpfs /tmp \
  --entrypoint python3 farside/firefox:local -c 'import hashlib,json,pathlib,zipfile; p=pathlib.Path("/usr/lib/firefox/distribution/extensions/uBlock0@raymondhill.net.xpi"); z=zipfile.ZipFile(p); print(json.dumps({"sha256":hashlib.sha256(p.read_bytes()).hexdigest(),"version":json.loads(z.read("manifest.json"))["version"],"licenseFiles":[n for n in z.namelist() if "license" in n.lower() or n.upper().startswith("LICENSE")] }))'
```

The browser image command verifies the local artifact only. It does not prove ARM64 image contents or establish licenses for the full container filesystem.

## Upstream license references

- [LinuxServer Firefox image source and architecture documentation](https://github.com/linuxserver/docker-firefox)
- [Mozilla licensing information](https://www.mozilla.org/en-US/foundation/licensing/)
- [uBlock Origin license file](https://github.com/gorhill/uBlock/blob/master/LICENSE.txt)
- [NGINX Open Source repository](https://github.com/nginx/nginx)
- [CPython license documentation](https://github.com/python/cpython/blob/main/Doc/license.rst)
- [Node.js license summary](https://github.com/nodejs/node#license)
