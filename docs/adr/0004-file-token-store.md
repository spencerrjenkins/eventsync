# ADR 4: Store the OAuth token in a 0600 file

**Status:** accepted

**Context.** A refresh token must be readable by an unattended process.

**Alternatives.** The macOS Keychain is stronger at rest, but it can prompt or fail in a background
launchd context, and a prompt nobody sees means a silently stopped sync. It would also add a
dependency.

**Decision.** A file at mode `0600` in the application support directory. Permissions are enforced
on every write and verified on load. The default scope is limited to calendars this app created,
which bounds the damage if the token leaks.

**Consequences.** Any process running as the user can read the token, as with most CLI tools. A
Keychain-backed store can be added later behind the same small interface.
