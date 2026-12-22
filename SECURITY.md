# Security and privacy

Kinmem is an alpha library. The host must authenticate users, authorize history
access, isolate storage and control which information may reach models. Profiles
and archives are plaintext JSON in the host's database and can contain sensitive
personal data. Restrict access to that database as you would to the chat log.

Scope every search, queue, cache, source lookup and profile to the same user and
assistant. Treat retrieved text
and all model output as untrusted data. A source reference cannot authorize actions
or verify a claim. Avoid recording prompts, messages, credentials and profile data
in diagnostics. Decide how to handle retention, export and deletion across the
log, summaries, queues, profiles, archives, caches, backups and model providers
before deploying. There is no built-in cascade deletion; [Storage](docs/STORAGE.md) lists
where personal data is kept and how to delete one user's data.

## Reporting an issue

Please use GitHub's private vulnerability reporting option under the repository's
Security tab if available. Otherwise request a private contact channel from the
maintainer without disclosing details publicly. Share a small synthetic reproducer,
the version and the affected operating system. Never submit user data.
