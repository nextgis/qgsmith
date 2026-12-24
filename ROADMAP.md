# Plugin publication

1. Require the QGIS pre-upload checklist, public source verification and
   security scans before submitting an existing plugin version. Keep local
   checks usable offline and distinguish advisory findings from blockers.
2. Support explicit replacement only where the provider allows it. Check the
   existing version and digest first, skip identical artifacts, and require
   separate approval for moving a published tag. Investigate how the QGIS
   repository handles a blocked or unapproved version before offering retries.
3. Report QGIS validation and moderation status separately. A successful upload
   only acknowledges receipt; it does not mean the version is approved.
4. Verify remote asset digests where supported. Report partial success and
   reconcile remote state before retrying an interrupted batch.
5. Add opt-in integration tests against dedicated repositories for GitHub,
   GitLab, Repka and QGIS. Exercise creation, conflicts and cleanup without
   changing real releases. Use published QTiles and Connect ZIPs for read-only
   checks.

Keep Git history management, version bumps and tagging separate from archive
publication. Consider a `release` command after the provider contracts settle.
