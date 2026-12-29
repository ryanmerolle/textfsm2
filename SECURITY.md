# Security policy

<!-- --8<-- [start:body] -->
## Supported versions

Only the latest release of TextFSM2 receives security fixes. Upgrade to
the newest version on [PyPI](https://pypi.org/project/textfsm2/) before
reporting.

## Reporting a vulnerability

Report vulnerabilities privately through
[GitHub private vulnerability reporting](https://github.com/ryanmerolle/textfsm2/security/advisories/new).
Do not open a public issue, pull request, or discussion.

Include:

- the `textfsm2` version, Python version, and platform;
- a template and input that reproduce the problem, or a description of the
  attack;
- the impact you expect (crash, hang, memory exhaustion, wrong results).

You can expect an acknowledgement within 7 days. Once the issue is confirmed,
a fix is released as soon as practical, and the advisory is published with
credit to you unless you prefer otherwise.

## Scope

TextFSM2 parses templates and text in-process. In scope:

- crashes, panics, or memory corruption in the Rust extension
  (`textfsm2._core`), whatever the input;
- excessive CPU or memory use from a crafted template or input that upstream
  textfsm does not also show;
- anything that makes the published wheels or sdists untrustworthy.

Out of scope:

- behaviour that is identical in
  [google/textfsm](https://github.com/google/textfsm); report it upstream;
- slow parsing caused by a template's own regular expressions (templates are
  code: only run templates you trust).
<!-- --8<-- [end:body] -->
