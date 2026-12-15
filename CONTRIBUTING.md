# Contributing

Farside is a small single-session service. Explain the user-visible problem, the supported platform you tested, and how to reproduce the behavior with synthetic profiles. Keep changes focused and preserve existing session and isolation boundaries.

Run `npm ci`, then use the [README checks](README.md#checks) and the Python tests in [CI](.github/workflows/ci.yml). Keep privileged Linux tests separate from ordinary CI. Test browser and profile changes with the [signed runtime acceptance runbook](docs/alpha-acceptance.md), using an isolated project. Remove its resources when finished. Do not include credentials, profile data, private hostnames or browser logs with active tokens in issues, patches or test reports.

See [SECURITY.md](SECURITY.md) for sensitive reports and [LICENSE](LICENSE) for the source license.
