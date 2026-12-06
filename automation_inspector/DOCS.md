# Automation Inspector App documentation

Automation Inspector performs read-only health analysis of Home Assistant automations and scripts. Open it from the Home Assistant sidebar after starting the App.

## Configuration

| Option | Default | Description |
|---|---:|---|
| `refresh_interval` | 300 | Seconds between background inspections |
| `request_timeout` | 15 | Timeout for each WebSocket response |
| `include_disabled` | `true` | Analyze automations that are turned off |
| `inspect_traces` | `true` | Retrieve details for recent failed automation and script traces |
| `scan_automations_file` | `true` | Find UI-managed automations that did not load |

Restart the App after changing options.

## Reading the report

- **Missing** — no current state or registry entry exists for an explicit reference.
- **Disabled** — the entity still exists in the registry but is disabled.
- **Unavailable / unknown** — Home Assistant has a state object, but its current state is unhealthy.
- **Not loaded** — the automation exists in `automations.yaml` but has no runtime automation entity.
- **Unresolved target** — a referenced device, area, floor, or label no longer exists.
- **Runtime target** — a Jinja template such as `{{ sonos_speaker }}` that Home Assistant resolves only when the automation or script runs; this is informational, not a failure.
- **Compatibility** — Home Assistant validation failed or the configuration uses a removed/deprecated construct.
- **Trace failure** — the latest retained execution ended in an error or contains template errors.

Select an automation or script row to expand dependency sources, target expansion, validation findings, replacements, and trace notes. The **Open configuration** and **View traces** icon controls open the corresponding Home Assistant page. Navigation separates automations, scripts, ignored findings, and unreferenced helpers. The overview counters summarize the selected view.

Registered services, including legacy notify services and notify groups, are shown as available when used as service values. Explicit entity targets and template state lookups still require real entities.

Action targets using `entity_id: all` or `entity_id: none` appear as **Entities** chips and do not add dependencies. Entity registry IDs in targets are resolved to their entity IDs; an unknown registry ID is reported as **Missing**. Home Assistant `target.exclude` blocks subtract excluded entities, devices, areas, floors, and labels from the resolved target instead of reporting them as dependencies, and appear as **Exclude** chips in the **Targets** panel.

Active Home Assistant Repairs (`repairs/list_issues`) that reference an automation or script appear in **Validation & compatibility**, and **Source & execution** shows retained non-firing trigger evaluation counts (`not_triggered`) and links to child script or automation traces when present.

## Ignoring known findings

Use the eye-off control beside a dependency finding to ignore it for the current configuration. The **Ignored** view lists items with ignored findings and provides a restore control. Other validation and trace errors remain visible.

An ignore is tied to the automation or script configuration, the entity ID, and its failure status. Editing the parsed configuration or changing the failure status makes the finding visible again. State updates and last-run timestamps alone do not reset it. Ignoring is disabled when the source configuration could not be retrieved.

These choices are stored in the current browser, not Home Assistant, and do not change the API report. They are not shared across browsers. If browser storage is blocked, changes apply only for the current page session and the interface displays a warning. Clearing browser storage removes saved choices.

## Troubleshooting

### Inspection unavailable

Home Assistant may still be starting, or its WebSocket API may be unavailable. Check the App log and wait for an automatic retry. `/ready` returns 503 until the first successful snapshot.

An HTTP 502 from the Supervisor WebSocket proxy means Supervisor could not reach the Home Assistant Core API at that moment. Automation Inspector retries every 10 seconds until it succeeds. If the error persists after Home Assistant has fully started, restart Home Assistant and then restart the App; persistent 502 responses indicate a Core/Supervisor connectivity problem rather than an automation configuration problem.

A Python error name such as `ValueError` or `TypeError`, rather than a connection message, indicates an Automation Inspector defect. From 1.2.2, an error while analyzing one automation or script affects only that item, which shows an `analysis_failed` finding. Please [open an issue](https://github.com/ITSpecialist111/Automation-Inspector/issues) and include the App log, which records the traceback.

### Last-known-good inspection

The current refresh failed, but an older successful report remains visible. The banner and API status identify this state. Check Home Assistant connectivity and run another inspection.

### Unavailable scripts and suffixed entity IDs

Script status comes from Home Assistant's state machine. Opening a script in the editor only confirms that a configuration can be edited, not that the script loaded or can run. An unavailable item remains a finding even when no dependency errors were detected.

Expand **Source & execution** to compare the Home Assistant state, configuration key, configuration source, and restored-placeholder flag. A restored placeholder is an entity state retained by Home Assistant without confirmation that its integration loaded it. Check **Settings > System > Repairs** and Core logs before changing or deleting it.

The entity ID and configuration key can differ after a rename or naming collision. From 1.2.1, script editor and trace links use the script registry's unique ID when available. Two entities with similar names are still two separate Home Assistant state entries; the Inspector does not merge them or strip `_2` suffixes.

Scripts defined in included YAML files or packages can be inspected through Home Assistant's runtime configuration, but Home Assistant's script editor only edits scripts managed in `scripts.yaml`. Runtime configuration retrieval does not identify the underlying YAML file. The Inspector cannot determine where a failed editor save went or whether it created a duplicate.

### High resource usage

Increase `refresh_interval`, disable recent trace inspection, or disable the `automations.yaml` scan. Manual refreshes are coalesced, so repeated clicks do not create parallel scans.

### Direct port no longer works

This is intentional in 1.0.0. Automation definitions and entity states are sensitive; use authenticated Home Assistant Ingress via **Open Web UI** or the sidebar.

### Unreferenced helper appears in use elsewhere

The helper list considers inspected automations and scripts only. Dashboards, integrations, templates, and external clients are outside its scope. Always verify before deleting a helper.

## Data handling

The App does not send telemetry or Home Assistant data externally. Its only external network activity is the image pull during installation/update. Runtime analysis communicates with Home Assistant over the Supervisor's internal network.