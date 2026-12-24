# Local Cell findings and release checks

The original experiments ran on a single Mac with Lima VZ. Their most useful results were negative. A test that passed in a previous base says little about which process enforces a restriction on a later base.

## Findings carried forward

| Historical observation | Design consequence in v3 |
| --- | --- |
| The default administrative guest account had broad privileges. | Run the agent separately with capabilities dropped and no privilege gains. Keep administrative checks outside its process view. |
| Broad network ranges included unrelated sites. Registry access also allowed write attempts. | Remove general registry access from work sessions. Review inputs before import. |
| Guest traffic could leave through the tested VZ NAT configuration without incrementing the intended host PF counters. | Treat host enforcement as an open release gate. The launcher constrains Lima startup, while the guest has its own network namespace and firewall. |
| The Acme inventory exposed a marker, mount provenance, privileged processes and proxy details. | Keep the marker registry on the host. Use synthetic identity, no shared mounts, a separate relay, a local alias and a private PID namespace. |
| The earlier reader left decrypted databases in temporary directories. | Package and read in memory. Isolate inspection and extraction, and confirm the real macOS sandbox policies on the target system. |
| A linked trace could still be incomplete, and an early stream could reach tools before final verification. | Require ordered signed records, an independent head and full verification before releasing a buffered response. |

The [original evaluation](../../EVALUATION.md) contains the old fixtures and outcomes. Historical proxy commands, permissive model modes, guest credentials and bulk extraction overrides are obsolete.

## Repeatable diagnostics

Use [the installed pilot checks](../../README.md#offline-pilot-checks) to exercise normal discard, interruption after synthetic writes, host network controls and two simultaneous cells. [The scanner](../../bin/cell_checks.py) covers allocated disk extents and surviving changed files. [The network check](../../bin/cell_network.py) compares two boots with the same guest rules and a different host permission. [The gateway smoke test](../../tests/diagnostics_smoke.py) exercises crossed TLS pins and tokens without VMs.

Use `cell inspect NAME` during a real session for fixed counters and the startup acknowledgement. These counters reset on exit. The acknowledgement is a startup observation, and the network check measures a specific path. Keep wider checks below in the release review.

## Pilot evidence to collect

Use only synthetic material, separate service paths and disposable credentials. Keep the existing installation available for recovery. Follow the [operator guide](../../README.md#verification) for commands. Record the build identity, host and Lima versions, base marker, policy digest, test date, expected result and observed result. Keep the record free of prompts and credentials.

| Question | Local evidence | Remaining live check |
| --- | --- | --- |
| Can a new installation start without provider setup? | [First-run tests](../../tests/test_base.py) | Run `cell new pilot` and `cell-egress-test pilot` before installing a policy. Check reuse on a second creation and confirm inference stays blocked. |
| Does the launcher select the right mode? | [Argument and wrapper tests](../../tests/test_modes.py) | Check the absolute wrapper path, `cell --version`, terminal handoff and actual guest command line. |
| Can work cross projects? | [Encrypted store tests](../../tests/test_workspaces.py) and [cross-run fixture](../../tests/test_mode_flow.py) | Exercise normal, fresh, explicit chat, sibling and private runs. Verify the selected chat by inspecting a synthetic request. |
| Does the agent see only its intended environment? | [Guest fixtures](../../tests/test_guest_modes.py) and [privacy tests](../../tests/test_privacy.py) | Repeat the inventory on disposable guests. Inspect mounts, accounts, peers, process arguments, reachable services and model metadata. |
| Is egress constrained outside the guest? | [Paired-socket TLS test](../../tests/gateway_smoke.py) | Identify actual host networking processes and verify effective restrictions from boot through shutdown. Confirm crossed credentials fail with two live cells. |
| Can a failed turn release content? | [Worker tests](../../tests/model.test.mjs) and [gateway tests](../../tests/test_gateway.py) | Run approved cold and warm requests, a denied measurement, a quota failure and an interrupted response. |
| Does private output stay private? | [Receipt tests](../../tests/test_audit.py) and [lifecycle tests](../../tests/test_incognito.py) | Compare discard and opted-in release. Repeat after forced exit. Inspect controlled storage, diagnostics, crash paths, snapshots, process arguments and decrypted retained artifacts with separate synthetic markers. |
| Can review and rollback be trusted? | [Rollback fixture](../../tests/test_lifecycle.py) | Run [reader](../../tests/reader_smoke.py) and [export](../../tests/export_smoke.py) on macOS. Exercise interrupted rollback and independent backup restoration. |

The [live mode smoke test](../../tests/mode_smoke.py) exercises a subset of these checks and makes provider requests. A missing pilot is a failed prerequisite. Keep production migration, new credentials for real clients and external integrations on hold until the applicable checks have evidence.
