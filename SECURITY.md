# Security

Report suspected vulnerabilities privately to the repository owner. Use GitHub's **Report a vulnerability** option when enabled. Include the affected commit, deployment mode, expected behavior and a minimal reproduction using synthetic data. Omit keys, invite codes, transcripts and identifying information. Avoid public issues for unresolved findings.

## Deployment checklist

- Keep the local profile on loopback. Its generated owner access, captured email and HTTP cookies are for development. Use TLS and configure the public API and dashboard URLs explicitly in production.
- Separate migration credentials from the API role. The runtime role must have neither superuser nor BYPASSRLS privileges. Restrict direct access to storage and the API's trusted reverse proxy network.
- Use a secret manager for signing and encryption keys, provider credentials and service passwords. Rotate exposed credentials immediately. Review CI permissions, deployment secrets and production environment approvals before enabling deployment on a fork.
- Treat prompts, results, audit records, telemetry, account metadata and database backups as sensitive. Set access and retention policies before onboarding real users. Review which classifiers send content to external providers.
- Enforce decisions in the application before side effects. A disconnected assistant can run without hooks. Use managed installation and select the blocking outage policy where enforcement is required. See [assistant administration](docs/CODING_ASSISTANT_GOVERNANCE.md).

Run the [dependency and test checks](CONTRIBUTING.md) before release. Scan both the working tree and Git history for credentials. Inspect screenshots, recordings and archived logs manually. Automated checks have limited coverage.
