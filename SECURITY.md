# Security

Farside is intended for trusted operators on a private network. The Linux host and whoever administers Docker, HTTPS and the profile store are trusted. Browser pages are untrusted. The broker authorizes an owner's lease, checks origin and CSRF on state changes, and gives the gateway revocable per-lease stream access. Firefox signature enforcement, Landlock, network egress rules and the bounded profile store apply to the browser session. See the [runtime description](README.md#local-authenticated-firefoxselkies-runtime) for the controls and the [deployment guide](docs/deploy.md) for prerequisites.

A single host and engine serve one browsing session at a time. Private mode removes its profile after shutdown; storage backups and host forensics are outside that promise. Browsing traffic exits through the server's public network connection. The service does not provide anonymity or DRM compatibility guarantees. Keep it behind private HTTPS and use unique credentials.

Firefox, uBlock Origin, Selkies, base images and the host operating system all need current security fixes. A pinned version is a recovery and review point. If upstream fixes cannot be applied and validated, stop the service. This alpha does not promise ongoing security maintenance.

Report security issues privately to the repository owner using GitHub private vulnerability reporting when enabled. If that channel is unavailable, request a private contact without posting vulnerability details. Include the affected revision and environment, and omit real credentials, tokens and profiles.
