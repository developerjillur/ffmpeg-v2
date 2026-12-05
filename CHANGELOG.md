# Changelog

## 0.7.2 (2026-12-05)

- Stored file identities survive a restart. They held the volume's device number (`st_dev`), which macOS
  assigns anew at each boot or remount: after the maintainer's restart (16777229 became 16777230) the
  launchers refused the unchanged, hash-pinned engine with `engine_changed`, and a frozen release's engine
  record, the capability cache key and a restarted worker's publish check failed the same way.
  `io.fingerprint` and `bindings.strong_identity` now keep inode, size and times only; the content is still
  checked by SHA-256 wherever it was.
- Records written by 0.7.1 or earlier keep working. Their identities still hold the device number;
  `io.same_identity` leaves it out wherever a stored identity is compared (engine selection, runtime
  bindings, plan sources, publish reconciliation, checkpoints), so an engine pinned before the upgrade still
  matches and the verification that re-pins it can run. Any other difference is still refused.

## 0.7.1 (2026-12-05)

The maintainer's local lab installed this code as 0.7.1 (its 0.7.0 was a local-only first cut of the
system engine), so the public number follows the installed one.

- Add a `system` engine kind: `ffv2 engine activate-system --verification REPORT` pins a packaged
  FFmpeg build (Homebrew under `/opt/homebrew`) by the content hash of its whole library closure after a
  completed system-media verification (`scripts/verify_native_media.py --system`). A system release
  needs three gates (two-runtime unit tests, system media, the MCP pipeline) instead of the native ten;
  the kind is recorded in the engine selection and the acceptance. A package-manager upgrade changes
  the hashes and the launchers refuse until the engine is verified and activated again.
- Contact sheets: accurate per-sample seeks for up to 64 samples within the 8 GiB decoder bound, chosen
  automatically when samples are at least 5 s apart. Each seek starts 0.5 s early (open-GOP leading
  pictures) and selects the first frame at or after its target; single-pass selection gained a 0.1 ms
  tolerance after it skipped frames that sat exactly on a target. Measured on Big Buck Bunny 1080p
  (634 s, 16 samples), FFmpeg 9.0.2, Apple M4 Max, 5 interleaved pairs under load
  75 to 129: median 209.39 s single pass vs 11.60 s seek, per-pair ratio
  0.084 (95% interval 0.035 to 0.114); both sheets decoded to identical pixels at the same file size.
- Add `scripts/bench_ab.py`: interleaved before/after timing with load and memory labels, a bootstrap
  interval and the project's quality limits.
- The per-sample PTS receipt now covers all 64 samples.

## 0.6.1 — 2026-11-05

First public source release of the existing local workflow toolkit.

- Configure project, scratch workspace, host lock and mount requirements per
  deployment; ordinary local workspaces no longer require the original lab drives.
- Make the original owner's boot-used ceiling an explicit optional setting while
  retaining free-space, memory, own-footprint, mount, timeout and output safeguards.
- Add English setup, CLI, MCP, Python and limitations guides, a static documentation
  site, community templates, source CI and publication checks.
- Include all historical Phase 2–11 reports, redacted summary indexes and Phase 11
  paired-block analyses, including failed/insufficient outcomes.
- Replace personal MCP configuration editing with a client-neutral configuration
  printer. No client file is automatically changed.

This version is a portable source/documentation release. It does not promote the
experimental Phase 11 PGO candidate or certify a new native engine. Benchmarks
remain measurements of their original code/engine/workload, not a fresh benchmark
of public 0.6.1 packaging. No native binary or private corpus is distributed.

## Earlier local phases

The 0.2–0.6 local development and experiment reports are retained in
[the report archive](docs/REPORTS.md). Their dates, baselines, outcomes and known
gaps are separate; local immutable release identifiers are not public GitHub tags.
