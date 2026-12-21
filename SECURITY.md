# Security and privacy

Kinmem is an alpha library. The host must authenticate users, authorize history
access, isolate storage and control which information may reach models. Use trusted
private directories with restrictive permissions on a local filesystem. Profiles
and archives are plaintext and can contain sensitive personal data. File locks
coordinate cooperating processes. They do not protect against a hostile local user.

Scope every search, queue, cache, source lookup and profile to the same user and
assistant. Keep shared profiles free of private information. Treat retrieved text
and all model output as untrusted data. A source reference cannot authorize actions
or verify a claim. Avoid recording prompts, messages, credentials and profile data
in diagnostics. Decide how to handle retention, export and deletion across the
log, summaries, queues, profiles, archives, caches, backups and model providers
before deploying. There is no built-in cascade deletion.

## Reporting an issue

Please use GitHub's private vulnerability reporting option under the repository's
Security tab if available. Otherwise request a private contact channel from the
maintainer without disclosing details publicly. Share a small synthetic reproducer,
the version and the affected operating system. Never submit user data.
