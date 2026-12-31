# Security Policy

## Supported versions

Security fixes are released for the latest version of kube-triage-agent only.

## Reporting a vulnerability

Do not report security vulnerabilities through public GitHub issues, discussions, or pull requests.

Report vulnerabilities privately through GitHub Security Advisories by opening a [new private vulnerability report](https://github.com/danlix2000/kube-triage-agent/security/advisories/new). You can also reach the form from the **Security** tab of the repository by selecting **Report a vulnerability**.

Include as much of the following as you can:

- A description of the vulnerability and its impact
- The affected version or commit
- The configuration and environment needed to reproduce it
- Reproduction instructions or a proof of concept
- Any known mitigations

The maintainer will acknowledge the report, investigate it, and keep you informed through the advisory. Once a fix is available, the advisory is published with credit to the reporter unless you ask to remain anonymous.

## Scope

kube-triage-agent is designed to be strictly read-only against Kubernetes and to never read Secrets. The following are treated as vulnerabilities:

- Any way to make the agent create, update, patch, or delete Kubernetes resources
- Any way to make the agent read Kubernetes Secrets
- Alert content or tool output that makes the agent act outside its read-only tools
- Exposure of credentials or tokens that the agent is configured with

[docs/security.md](docs/security.md) describes the controls and their known limits, such as the read access to every namespace and the pattern-based redaction. A report about one of these limits is welcome when it shows an effect that the page does not describe.
