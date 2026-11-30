# OpenMetrics Home Assistant Integration

[![GitHub Release](https://img.shields.io/github/release/txxa/hass-openmetrics.svg?style=for-the-badge)](https://github.com/txxa/hass-openmetrics/releases)
[![GitHub Activity](https://img.shields.io/github/commit-activity/y/txxa/hass-openmetrics.svg?style=for-the-badge)](https://github.com/txxa/hass-openmetrics/commits/main)
[![License](https://img.shields.io/github/license/txxa/hass-openmetrics.svg?style=for-the-badge)](https://github.com/txxa/hass-openmetrics/blob/main/LICENSE)
[![HACS](https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge)](https://hacs.xyz/docs/faq/custom_repositories)

_Integration to integrate with OpenMetrics and Prometheus exposition format providers._

The [OpenMetrics specification](https://github.com/OpenObservability/OpenMetrics/blob/main/specification/OpenMetrics.md) defines a standard for exposing metrics in a text-based format. This integration supports both the OpenMetrics format and the Prometheus exposition format, which is a widely adopted format for exposing metrics. The library used to process the data is coming from the [Python client repository](https://github.com/prometheus/client_python/blob/master/prometheus_client/) of Prometheus.

Example applications that provide metrics data in supported formats:
- [Prometheus](https://prometheus.io/)
- [Thanos](https://thanos.io/)
- [Cortex](https://cortexmetrics.io/)
- [Node Exporter](https://github.com/prometheus/node_exporter)
- [cAdvisor](https://github.com/google/cadvisor)
- [Blackbox Exporter](https://github.com/prometheus/blackbox_exporter)

This integration allows you to monitor various metrics from OpenMetrics and Prometheus exposition format providers within Home Assistant.

## Table of contents

- [Features](#features)
- [Installation](#installation)
- [Configuration](#configuration)
- [Telegraf](#telegraf)
- [Compatibility](#compatibility)
- [Development and Maintenance](#development-and-maintenance)
- [Contributions](#contributions)

## Features

- Monitor CPU, memory, disk, network, and uptime metrics of hosts and containers.
- Support for multiple metrics providers (Node Exporter, cAdvisor, Telegraf).
- Multi-container support for container metrics providers.
- Basic authentication support.
- SSL/TLS support.
- Dynamic sources management for multi-container metrics providers.
- Dynamic metrics management.
- Native Telegraf support for host, PSI, disk I/O, network, systemd, WireGuard, Fail2ban, Postfix, PostgreSQL, Redis, nginx, HAProxy, Rspamd, ClamAV and Telegraf self-monitoring metrics, selectable as metric groups with essential entities enabled by default.
- Configurable scan interval for sensor data updates.

## Installation

1. Add this repository as a custom repository to HACS: [![Add Repository](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=txxa&repository=hass-openmetrics&category=integration)
2. Use HACS to install the integration.
3. Restart Home Assistant.
4. Set up the integration using the UI: [![Add Integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=openmetrics)

## Configuration

Configuration is done through the Home Assistant UI.

### Initial Setup

To add the integration, go to Settings ➤ Devices & Services ➤ Integrations, click ➕ Add Integration, and search for "OpenMetrics".

The initial setup requests the following information:

- **Provider URL**: The URL of the metrics provider.
- **Username**: The username for the metrics provider web interface.
- **Password**: The password for the metrics provider web interface.
- **Verify SSL certificate**: Whether to verify the SSL certificate of the metrics provider.

### Options

Find configuration options under Settings ➤ Devices & Services ➤ Integrations ➤ OpenMetrics ➤ Configure.

The following options can be configured after the initial setup:

- **Resources to monitor**: The resources to monitor.
- **Metrics to collect**: The metrics to collect.
- **Scan interval [s]**: The interval at which to gather the metrics.

## Telegraf

Telegraf is supported natively through its Prometheus output (`outputs.prometheus_client`). One HTTP request per configured endpoint and polling cycle is used.

### Detection

The provider is detected automatically from the metric families and labels Telegraf's input plugins produce. Explicit Node Exporter and cAdvisor identifiers always take precedence. An endpoint is recognized as Telegraf if it exposes, with the required labels (`host`, plus `cpu`, `path`, `interface` or `jail` where applicable), either

- at least three of the supported families listed below, or
- one of these combinations on the same host: `net_bytes_recv` + `net_bytes_sent`, `mem_used_percent` + `mem_total`, `swap_used_percent` + `swap_total`, `disk_used_percent` + `disk_total`, `fail2ban_banned` + `fail2ban_failed`.

Minimal configurations such as a network-only, memory-only or Fail2ban-only Telegraf are therefore detected, but an endpoint which only exposes e.g. `system_load1` and `system_uptime` is not.

### Telegraf configuration

```toml
[[inputs.cpu]]
  percpu = true
  totalcpu = true
  collect_cpu_time = false
  report_active = false

[[inputs.mem]]
[[inputs.swap]]
[[inputs.disk]]
  ignore_fs = ["tmpfs", "devtmpfs", "devfs", "iso9660", "overlay", "aufs", "squashfs"]
[[inputs.net]]
[[inputs.system]]
# Optional, requires fail2ban-client access for the Telegraf user
[[inputs.fail2ban]]
  use_sudo = true

[[outputs.prometheus_client]]
  listen = ":9273"
  metric_version = 2
  path = "/metrics"
```

Required input plugins depend on the sensors you want: `cpu` (`totalcpu = true` is recommended, per-core values are used as a fallback), `mem`, `swap`, `disk`, `net`, `system` and `fail2ban` (optional). Do not set `omit_hostname = true`: hosts are identified by Telegraf's `host` tag. Additional tags (e.g. `location`) are ignored. Any number of hosts can be exposed through one endpoint.

### Home Assistant setup

Add the integration and use the Telegraf metrics URL (e.g. `http://telegraf.example.com:9273/metrics`). Select the hosts to monitor, then the metrics. Filesystems (`path` label), network interfaces (`interface` label, any valid Linux name such as `wg-home`) and Fail2ban jails (`jail` label) are discovered dynamically. Sensors are only offered and created if the required Telegraf metrics exist for the same host, filesystem, interface or jail.

### Supported Telegraf metrics

| Telegraf metric                                              | Entity (attributes)                                                                       |
| :----------------------------------------------------------- | :---------------------------------------------------------------------------------------- |
| `cpu_usage_idle`, `system_n_cpus`                            | CPU usage in % (`100 - idle` of `cpu="cpu-total"`, otherwise the per-core average); attribute `cpu_cores` |
| `mem_used_percent`, `mem_used`, `mem_total`, `mem_available` | Memory usage in % and in bytes; attribute `memory_size`                                   |
| `swap_used_percent`, `swap_used`, `swap_total`               | Swap usage in % and in bytes, not offered for hosts without swap; attribute `swap_size`   |
| `disk_used_percent`, `disk_used`, `disk_free`, `disk_total`  | Filesystem usage in % and bytes per mount point; attributes `disk_size` and `disk_device` |
| `net_bytes_recv`, `net_bytes_sent`                           | Network receive/transmit rate per interface                                               |
| `system_uptime`                                              | Uptime in seconds; attribute `last_start_time`                                            |
| `system_load1`, `system_load5`, `system_load15`              | Load averages (not percentages)                                                           |
| `fail2ban_banned`, `fail2ban_failed`                         | Fail2ban *Currently banned* and *Currently failed* per jail, plus the *(total)* sensors per host |

Values are used directly where Telegraf provides them (percentages in the range 0..100, small rounding errors are clamped) and calculated from the byte values otherwise (e.g. `mem_total - mem_available`).

### Fail2ban

The `fail2ban_banned` and `fail2ban_failed` gauges of Telegraf's `inputs.fail2ban` are exposed per jail (labels `host` and `jail`) and as a total per host:

- *Fail2ban – Currently banned (&lt;jail&gt;)* and *Fail2ban – Currently failed (&lt;jail&gt;)* for each discovered jail.
- *Fail2ban – Currently banned (total)* and *Fail2ban – Currently failed (total)* per host. These are the **sum over the jails**, not the number of unique IP addresses (an address banned in two jails is counted twice).

The values are gauges with the state class `measurement`; they can rise and fall and no rates are calculated. Only finite, non-negative integers are accepted (e.g. `5`, `5.0`, `5e0`). A missing or invalid value makes the sensor *unknown*, never `0`. A total is only provided if every jail of the host has a valid value for that metric, so there are never misleading partial sums. Jail and total sensors can be selected independently as metrics.

### Extended Telegraf metrics (metric groups)

In addition to the basic sensors above, the Telegraf provider supports many more native input plugins and custom `inputs.exec` metrics. They are organised in **metric groups** which you select in the same *Metrics to collect* list (initial setup and options). Only groups for which the endpoint actually exposes metrics are offered, and only resources found in the metric labels get entities. Nothing is hardcoded: hosts, units, interfaces, jails, databases, queues and plugin instances are all discovered from the labels.

The goal is a lightweight monitoring integration, not a replacement for Prometheus. Therefore:

- A group which is not selected extracts no samples, creates no entities and keeps no rate state.
- Only a small set of essential entities is enabled by default (25 of 239 specifications, see below). All others are created **disabled** in the entity registry (`entity_registry_enabled_default`) and marked as *diagnostic*. Enable the ones you need via Settings ➤ Devices & Services ➤ Entities.
- The groups *Systemd units*, *Systemd resource accounting* and *Telegraf self-monitoring* have a high cardinality and are **not preselected** during the initial setup.
- **Resource selection:** for high-cardinality resources (systemd units, Telegraf plugin instances and outputs, block devices, network interfaces and PostgreSQL databases) entities are only registered for the resources you select. The *Resources of high-cardinality groups* field of the setup and options step lists every discovered resource (e.g. `systemd · nginx.service`, `disk · vda`). Resources which are not selected get **no entity registry entries, no calculated values and no rate state**; selecting them in the options adds their entities, deselecting them removes the entities again. Nothing is truncated or limited: you decide.
  - Existing entries (without the field) use a conservative default: no systemd units and no plugin instances, no disk partitions; all interfaces and databases. Saving the options stores an explicit selection. Resources which appear later are listed the next time the options are opened; resources of the opt-in scopes (systemd units, plugin instances) are never selected automatically.
  - Low-cardinality resources (Fail2ban jails, Postfix queues, WireGuard peers, Redis instances, nginx servers, Rspamd actions, PSI identities) are always registered when their group is selected.
  - For the example fixture with 160 systemd units, selecting all groups without selecting units registers about 400 entities instead of about 3,300.
- Existing entries keep their selection (only the basic metric keys). Updating the integration neither adds nor removes entities, entity IDs, unique IDs or units; new groups only appear when you select them in the options.
- Entities only change their state when the value changes (Home Assistant's default, no `force_update`). Cumulative counters have the state class `total_increasing`, instantaneous values `measurement`; text, timestamps and enum states have none, so they are not stored as long-term statistics.

| Group (option key)                              | Telegraf source                                   | Specs | Enabled by default |
| :---------------------------------------------- | :------------------------------------------------ | ----: | -----------------: |
| `telegraf_host`                                 | `cpu`, `mem`, `swap`, `conntrack`, `system`       |    16 |                  1 |
| `telegraf_psi`                                  | `kernel` pressure stall information               |     2 |                  0 |
| `telegraf_network`                              | `net` (raw counters, packets, errors, drops)      |    14 |                  0 |
| `telegraf_diskio`                               | `diskio`                                          |    19 |                  0 |
| `telegraf_systemd` (opt-in)                     | `systemd_units`                                   |    16 |                  1 |
| `telegraf_systemd_accounting` (opt-in)          | custom `systemd_accounting_*`                     |    22 |                  0 |
| `telegraf_wireguard`                            | custom `wireguard_*`                              |    15 |                  2 |
| `telegraf_fail2ban`                             | `fail2ban_*_total`, `fail2ban_up`                 |     5 |                  2 |
| `telegraf_postfix`                              | `postfix`                                         |     6 |                  2 |
| `telegraf_postgresql`                           | `postgresql`                                      |    31 |                  1 |
| `telegraf_redis`                                | `redis`                                           |    24 |                  2 |
| `telegraf_nginx`                                | `nginx`                                           |     8 |                  2 |
| `telegraf_haproxy`                              | HAProxy exporter                                  |     5 |                  1 |
| `telegraf_rspamd`                               | custom `rspamd_*`                                 |    19 |                  5 |
| `telegraf_clamav`                               | custom `clamav_*`                                 |     7 |                  3 |
| `telegraf_internal` (opt-in)                    | `internal`                                        |    17 |                  0 |
| `telegraf_maintenance`                          | optional `fc_maintenance_*`                       |    13 |                  3 |

#### Enabled by default

Operational health only (25 specifications; the number of entities depends on the discovered resources):

| Entity (per resource where noted)                      | Metric                                  | Unit                   | State class        |
| :----------------------------------------------------- | :-------------------------------------- | :--------------------- | :----------------- |
| Memory available                                       | `mem_available`                         | B                      | measurement        |
| Systemd failed units (host)                            | `systemd_units_active_code`             | –                      | measurement        |
| WireGuard peers; recent handshake (binary)             | `wireguard_peers`, `wireguard_peer_*`   | –                      | measurement / –    |
| Fail2ban banned/failed total, all jails                | `fail2ban_*_total`                      | events                 | total_increasing   |
| Postfix queued messages, oldest message (all queues)   | `postfix_queue_length`, `_age`          | messages, s            | measurement / –    |
| PostgreSQL connections (per database)                  | `postgresql_numbackends`                | –                      | measurement        |
| Redis clients, memory used (per instance)              | `redis_*`                               | –, B                   | measurement        |
| nginx active connections, request rate                 | `nginx_active`, `nginx_requests`        | connections, requests/s| measurement        |
| HAProxy reachable (binary)                             | `haproxy_up`                            | –                      | –                  |
| Rspamd running, version, scanned/spam/ham totals       | `rspamd_*`                              | messages               | total_increasing   |
| ClamAV running, engine version, database age           | `clamav_*`                              | s                      | –                  |
| Maintenance pending, running, failed requests          | `fc_maintenance_requests_*`             | requests               | measurement        |

#### Optional entities

Everything else is disabled by default and marked as *diagnostic*. This includes in particular the **detailed** groups: Pressure stall information (all identities), disk I/O (throughput, IOPS, latency, utilisation, counters), network interface counters and rates, connection tracking, CPU split (user/system/iowait/nice/idle/steal), memory used/free/cached/buffered, swap, PostgreSQL cache hit ratio and all other database statistics, per-unit systemd states/timestamps/memory/restarts/uptime, per-unit CPU/IO/network accounting (CPU % of one logical CPU, optionally normalised to the host CPU count), WireGuard transfer totals and rates, per-jail counters, per-queue size/length/age, all other Redis, nginx, Rspamd, ClamAV and maintenance values, and **all Telegraf self-monitoring** entities.

Counter based entities with the unit suffix `total` can be used as source for `utility_meter` helpers. No helpers are created automatically.

#### Recorder implications

- Only enabled entities write states (and statistics). Home Assistant writes a state only when it changes; the integration never forces updates.
- With the defaults roughly 25-30 entities per host are active, in addition to the basic sensors.
- State classes are assigned sparingly: cumulative counters use `total_increasing`; instantaneous values and rates use `measurement`; ages, uptimes, durations, peaks, limits, text, enum states, timestamps and binary sensors have **no** state class and therefore create no long-term statistics.
- Rates change on nearly every poll. Exclude such entities from the recorder (`recorder: exclude`) or increase the scan interval if the database grows too fast.
- Disabled entities do not write state or statistics, but they do exist in the entity registry once their group (and resource) is selected. Select only the units, disks, interfaces and databases you actually need.

#### Required labels of custom metric families

| Family                                             | Identity labels                                           |
| :------------------------------------------------- | :-------------------------------------------------------- |
| `diskio_*`                                         | `host`, `name` (partitions are detected from the names)   |
| `net_*`                                            | `host`, `interface`                                       |
| `psi_cpu`, `psi_memory`, `psi_io`                  | `host`, `extent` (`some`/`full`), `period` (`avg10`, `avg60`, `avg300`, `total`) |
| `systemd_units_*`, `systemd_accounting_*`          | `host`, `name` (`*.service`, `*.timer`; `state`/`preset` are never part of the identity) |
| `wireguard_*`                                      | `host`, `interface`, `peer`                               |
| `fail2ban_*`                                       | `host`, `jail`                                            |
| `postfix_*`                                        | `host`, `queue`                                           |
| `postgresql_*`                                     | `host`, `server`, `datname` (or `db`). The connection string of `server` is never exposed; a short hash is used |
| `redis_*`                                          | `host`, `server`, `port` or `socket`, `database` for keyspace samples |
| `nginx_*`                                          | `host`, `server`, `port`                                  |
| `haproxy_*`                                        | `host` (`server` if present)                              |
| `rspamd_*`, `clamav_*`                             | `host` (`rspamd_action_*` additionally `action`)          |
| `internal_*`                                       | `host`, `input`, `alias`, `_id` (an alias is the identity; without alias the plugin name and the short `_id`; duplicates get a suffix) |

Systemd state codes follow Telegraf's `systemd_units` implementation. An inactive oneshot service is not treated as unhealthy and an active timer is a normal state; only the `failed` state is counted as failed. Timestamps in microseconds (`active_enter_timestamp_us`) are converted to timezone-aware timestamps; the service uptime is only calculated for active services with a valid timestamp. `wireguard_up` is the *collection* status, not proof of a reachable tunnel; a peer which had a handshake at some point is not necessarily connected (see *Recent handshake*).

#### Entity IDs

Entities of the extended groups use `<domain>.<endpoint>_<host>_<key>[_<identity>]`, where the identity is lower-cased and reduced to `a-z0-9_`. If this changes the identity (e.g. `wg-home/ab12…` or `tcp:127.0.0.1:6379`), a six character hash of the original identity is appended so that e.g. `eth-0` and `eth_0` never collide. The unique ID is `<endpoint>_<host>_<key>[_<raw identity>]`. Examples:

| Resource    | Entity ID                                                                     |
| :---------- | :---------------------------------------------------------------------------- |
| Host        | `sensor.<endpoint>_sweh00_conntrack_usage_pct`                                |
| Disk        | `sensor.<endpoint>_sweh00_disk_utilisation_vda`                               |
| Interface   | `sensor.<endpoint>_sweh00_network_received_total_ethfe`                       |
| Systemd unit| `sensor.<endpoint>_sweh00_unit_active_state_nginx_service_<hash>`             |
| WireGuard   | `sensor.<endpoint>_sweh00_wg_peer_rx_total_wg_home_<peer-hash>_<hash>`        |
| Jail        | `sensor.<endpoint>_sweh00_fail2ban_banned_cumulative_sshd`                    |
| Postfix     | `sensor.<endpoint>_sweh00_postfix_queue_length_deferred`                      |
| PostgreSQL  | `sensor.<endpoint>_sweh00_pg_connections_<server-hash>_<database>_<hash>`     |
| Redis       | `sensor.<endpoint>_sweh00_redis_clients_tcp_127_0_0_1_6379_<hash>`            |
| nginx       | `sensor.<endpoint>_sweh00_nginx_requests_rate_localhost_81_<hash>`            |
| Binary      | `binary_sensor.<endpoint>_sweh00_rspamd_up`                                   |

All entities belong to the device of the host.

#### Counters, resets and cached samples

Counters are identified explicitly by the catalog; the `# TYPE` line of the exposition is **not** trusted (custom `exec` metrics are untyped, and some Telegraf `diskio` metrics such as `diskio_io_util` and `diskio_io_await` are declared as counters but are instantaneous values).

- Rates use the monotonic time between two observations of the same series and require a valid previous sample.
- Counters which one calculation combines are *linked* and share one baseline: disk latency (`*_time` / operations) and the PostgreSQL cache hit and rollback ratios (deltas of two counters). If any member is reset, invalid or reappears after a gap, all members start a new baseline together and the derived value is unknown for that interval, so deltas of different intervals are never combined. Counters used alone (e.g. a rate of bytes) are independent of other counters of the same resource.
- Removing a metric group only drops the rate state of that group; the other groups keep their baselines.
- A decreasing counter, a decreasing host `system_uptime`, a changed systemd `active_enter_timestamp_us` (service restart) or a decreasing Redis `uptime` starts a new baseline; a rate is never negative and never replaced by `0` for invalid samples (NaN, infinite, negative, out of range).
- The Prometheus output caches samples (up to the `expiration_interval`) and the Telegraf collection interval (10–300 s) differs from the polling interval. Because Telegraf exposes neither per-sample timestamps nor its collection interval, an unchanged counter **cannot reliably be distinguished** from a cached sample. It is therefore treated as a genuine absence of activity: the rate is `0` and the baseline advances. A previously calculated rate is never held. Consequently, polling faster than Telegraf collects produces alternating `0` and peak values; set the scan interval to at least the collection interval (see *Known limitations*).
- CPU usage of systemd units (percent of **one** logical CPU, and the host-normalised variant dividing by `system_n_cpus`) is an **approximate windowed utilisation**, deliberately not capped at 100 %. Because systemd accounting counters are refreshed by Telegraf only every 60–120 s, it is a rolling average over a **300 s window** instead of a rate between two polls: the counter increase in the last 300 s divided by the elapsed time. Only the points where the counter changed are kept (at most 64 per unit); between two changes less than 300 s apart the counter is assumed to grow linearly to interpolate its value at the window start, after a longer pause the increase is attributed to the change itself. Unchanged polls count as elapsed time. Both sensors share one series. Behaviour:
  - The first value appears after two observed changes (about 70 s for 60 s collection, about 140 s for 120 s collection); before that the sensor is *unknown*. While the history is shorter than the window the average starts at the oldest change, which can overestimate a first burst after a restart.
  - Activity fades out over one window after it stops, and a counter that did not change for a full window is `0`. The same increase is never reported for longer than 300 s.
  - Resets, invalid samples, missing series and restarts discard the window.
  - Without source timestamps this is an estimate. The newest counter value can lag the true counter by up to one collection interval, so a steady load oscillates between about `1 − collection interval / 300 s` and `1` times its true value and the integral over time is short by roughly `collection interval / 600 s` (about 10 % for 60 s and 20 % for 120 s collection); isolated bursts may be placed up to a window early or late. Collection intervals should stay well below 300 s. All other rates are unchanged.
- Telegraf provides no per-sample timestamps through the Prometheus output, so the age of cached data cannot be determined exactly. Use `fail2ban_up`, `rspamd_up`, `clamav_up`, `haproxy_up` and the `internal` group to judge freshness.
- If `fail2ban_up`, `rspamd_up` or `clamav_up` is `0`, the dependent values (including the existing Fail2ban jail and total sensors) become *unavailable* even though the endpoint still exposes cached values. The `up` metrics are optional; older installations work without them.
- Redis `maxmemory` of `0` means *no limit* and is shown as unknown, never as `0` bytes. Per-command Redis statistics are not supported.

#### Daily and monthly statistics with `utility_meter`

```yaml
utility_meter:
  ethfe_received_daily:
    source: sensor.telegraf_local_9128_sweh00_network_received_total_ethfe
    cycle: daily
  ethfe_received_monthly:
    source: sensor.telegraf_local_9128_sweh00_network_received_total_ethfe
    cycle: monthly
  fail2ban_banned_daily:
    source: sensor.telegraf_local_9128_sweh00_fail2ban_banned_cumulative_sum
    cycle: daily
  rspamd_spam_monthly:
    source: sensor.telegraf_local_9128_sweh00_rspamd_spam_total
    cycle: monthly
  rspamd_scanned_monthly:
    source: sensor.telegraf_local_9128_sweh00_rspamd_scanned_total
    cycle: monthly
```

(Enable the raw network total entity first: it is disabled by default.)

### Known limitations

- Resources which appear after the integration was set up (new units, databases, peers, interfaces, ...) are discovered when the integration is reloaded or the options are opened; entities of vanished resources become *unavailable*.
- Cached and idle samples are indistinguishable (see above): polling faster than Telegraf collects produces `0` values followed by one peak.
- New resources of opt-in scopes (systemd units, plugin instances) have to be selected manually in the options.
- A resource which disappears from the endpoint (unit stopped, database dropped, interface removed) is **never removed** automatically: its entities become *unavailable*, keep their entity IDs, names and enabled/disabled state, and recover when it returns. Only deselecting a currently exposed resource removes its entities. Saving the options keeps the selection of resources which are not currently exposed. Remove entities of resources that are gone for good manually.
- Plugin instances (`internal` group) are identified by their `alias`, or by the plugin name and the short `_id` if no alias is set. The identity does not depend on how many other instances exist, but an unaliased plugin gets a new identity when its configuration (and thus its `_id`) changes; set an `alias` for stable entities. Duplicate aliases are separated by the short `_id`.
- If saving the options fails, the coordinator and the resource selection are restored to the persisted options. Adding or removing whole metric groups cannot be rolled back (removed entities lose their custom entity IDs and settings): if a Home Assistant platform call fails while devices are being updated, devices processed before the failure keep the new groups although the stored options are unchanged. Saving the options again reconciles this; the case needs an unexpected error in Home Assistant itself.
- Only the supported metric families are used; HAProxy frontend/backend metrics and Redis per-command statistics are ignored.
- Network rates are the difference between two consecutive counter samples divided by the actual time between the two measurements. Telegraf only refreshes its samples at its own collection `interval` and the exporter serves cached samples in between. Polling faster than that, or at an interval that is not a multiple of it, results in uneven instantaneous estimates (alternating 0 and peaks). Set the scan interval to at least the Telegraf `interval`.
- A rate of `0` is a valid measurement (no traffic, or unchanged counters). No value (the sensor shows *unknown*) is exposed for the first sample after startup, after a counter reset, after a host reboot (detected by decreasing counters or a decreasing `system_uptime`), for interfaces which just (re)appeared, and for invalid measurements (NaN/infinite, negative or out of range values). Invalid values are never replaced by zero.
- Without `system_uptime` a reboot is only detected by decreasing counters.
- Samples without a `host` tag (or without a `jail` tag for Fail2ban) are not discovered.
- Fail2ban totals are not offered for hosts on which not every jail exposes both families; the per-jail sensors still are.
- Metadata (hosts, filesystems, interfaces) is read when the integration is set up or reconfigured. Reload the integration or open its options after adding hosts, filesystems or interfaces.
- If the endpoint cannot be reached, the entities of all providers become *unavailable* and recover automatically with the next successful poll (see the coordinator note in the development section).

## Compatibility

This integration has been tested with specific versions of metrics providers. To ensure proper functionality, please use the version of this integration that corresponds to your installed metrics providers.

Refer to the compatibility matrix below:

| Integration | Node Exporter | cAdvisor   |
| :---------- | :------------ | :--------- |
| v0.1.x      | 1.8.2        | 0.49.1    |
| v0.2.0      | 1.8.2        | 0.49.1    |
| v0.3.x      | 1.8.2<br>1.9.1        | 0.49.1<br>0.52.1    |

**Important notes:**

- The integration may work with versions of metrics providers not listed here, but these combinations have not been explicitly tested.
- It is recommended to use the most recent integration version compatible with your metrics provider version.
- If you encounter any issues with untested version combinations, please report them in the [Issues](../../issues) section of this repository.

For the best experience, try to keep both the integration and metrics providers updated to their latest compatible versions.

## Development and maintenance

I basically created this integration for my personal purpose. As it fulfils all my current needs I won't develop it further for now.\
However, as long as I am using this integration in my Home Assistant setup I will maintain it actively.

## Running the tests

The tests require **Python 3.13** (Home Assistant 2025.12 needs ≥ 3.13.2). `requirements_test.txt` is standalone and pins a mutually compatible set (`pytest-homeassistant-custom-component` brings Home Assistant 2025.12.4 and pytest 9), so no manual overrides are needed:

```bash
python3.13 -m venv .venv && source .venv/bin/activate
pip install -r requirements_test.txt
pytest
ruff check . && ruff format . --check
```

Polling failures raise `UpdateFailed` in the coordinator (for all providers) so that entities become unavailable during an outage and recover automatically; unexpected errors are logged with a traceback.

## Contributions

If you want to contribute to this integration, please read the [Contribution guidelines](CONTRIBUTING.md)

### Providing translations for other languages

If you would like to use the integration in another language, you can help out by providing the necessary translations in [custom_components/openmetrics/translations/](./custom_components/openmetrics/translations/) and open a pull request with the changes.
