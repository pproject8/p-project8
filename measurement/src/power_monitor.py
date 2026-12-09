"""RAPL package energy samples. Never change sysfs permissions or power limits."""
import math
from pathlib import Path
import re
import subprocess
import sys
import time

DOMAINS = ("package", "core", "uncore")
ROOT = Path("/sys/class/powercap")
POWER_FIELDS = [field for d in DOMAINS for field in
                (f"cpu_{d}_power_w", f"cpu_{d}_power_status",
                 f"cpu_{d}_energy_start_s", f"cpu_{d}_energy_end_s", f"cpu_{d}_energy_j")]


def empty_power(status):
    return {k: v for d in DOMAINS for k, v in
            ((f"cpu_{d}_power_w", None), (f"cpu_{d}_power_status", status),
             (f"cpu_{d}_energy_start_s", None), (f"cpu_{d}_energy_end_s", None),
             (f"cpu_{d}_energy_j", None))}


def read_energies(paths):
    """Read denied fixed RAPL paths with at most one bounded sudo process."""
    values, denied = {}, []
    for path in paths:
        try:
            values[path] = (int(path.read_text().strip()), "ok")
        except PermissionError:
            if (path.name == "energy_uj" and path.parent.parent == ROOT
                    and re.fullmatch(r"intel-rapl:\d+(?::\d+)?", path.parent.name)):
                denied.append(path)
            else:
                values[path] = (None, "permission_denied")
        except (ValueError, UnicodeError):
            values[path] = (None, "invalid_value")
        except OSError:
            values[path] = (None, "read_error")
    if denied:
        try:
            result = subprocess.run(["sudo", "-n", "/bin/cat", *map(str, denied)],
                                    capture_output=True, text=True, timeout=0.5)
            # A failed cat may omit a line. Never assign shifted values to domains.
            if result.returncode:
                status = "permission_denied"
            else:
                lines = result.stdout.splitlines()
                if len(lines) != len(denied):
                    raise ValueError("Incomplete RAPL batch")
                parsed = [int(line.strip()) for line in lines]
                values.update({p: (v, "ok") for p, v in zip(denied, parsed)})
                return values
        except (OSError, subprocess.TimeoutExpired):
            status = "read_error"
        except (ValueError, UnicodeError):
            status = "invalid_value"
        values.update({p: (None, status) for p in denied})
    return values


def read_energy(path):
    return read_energies([path])[path]


class PowerMonitor:
    def __init__(self, root=ROOT, clock=time.monotonic, reader=read_energies, origin=None):
        self.clock, self.reader = clock, reader
        self.origin = self.clock() if origin is None else origin
        self.zones, self.previous, self.values = {}, {}, {d: [] for d in DOMAINS}
        self.states = {d: {} for d in DOMAINS}
        self.default = "sensor_not_found" if sys.platform.startswith("linux") else "unsupported"
        if self.default == "unsupported":
            return
        # Select package-0 and only its children. Do not double count MMIO aliases.
        try:
            roots = sorted(Path(root).glob("intel-rapl:*"))
            for p in roots:
                if p.name.count(":") != 1:
                    continue
                try:
                    if (p / "name").read_text().strip() != "package-0":
                        continue
                    self.zones["package"] = p
                    for child in roots:
                        if child.name.startswith(p.name + ":"):
                            name = (child / "name").read_text().strip()
                            if name in ("core", "uncore"):
                                self.zones[name] = child
                    break
                except (OSError, UnicodeError):
                    continue
        except OSError:
            self.default = "read_error"

    def sample(self, final=False):
        row = empty_power("process_exited" if final else self.default)
        if not final:
            before = self.clock()
            energies = self.reader([p / "energy_uj" for p in self.zones.values()])
            after = self.clock()
            now = (before + after) / 2 - self.origin
        for domain in DOMAINS:
            status = row[f"cpu_{domain}_power_status"]
            if not final and domain in self.zones:
                path = self.zones[domain]
                energy, status = energies[path / "energy_uj"]
                try:
                    maximum = int((path / "max_energy_range_uj").read_text().strip())
                except (OSError, ValueError, UnicodeError):
                    maximum = 0
                if energy is not None and (maximum <= 0 or not 0 <= energy < maximum):
                    energy, status = None, "invalid_value"
                if energy is None:
                    # Never bridge an unreadable gap with a seemingly valid sample.
                    self.previous.pop(domain, None)
                else:
                    old = self.previous.get(domain)
                    self.previous[domain] = (energy, now, maximum)
                    status = "baseline"
                    if old and now > old[1] and maximum == old[2]:
                        delta = energy - old[0]
                        if delta < 0:
                            delta += maximum
                        seconds = now - old[1]
                        watts = delta / 1e6 / seconds
                        row[f"cpu_{domain}_power_w"] = watts
                        row[f"cpu_{domain}_energy_start_s"] = old[1]
                        row[f"cpu_{domain}_energy_end_s"] = now
                        row[f"cpu_{domain}_energy_j"] = delta / 1e6
                        self.values[domain].append((delta / 1e6, seconds, watts, old[1], now))
                        status = "ok"
                    elif old:
                        status = "counter_reset"
            row[f"cpu_{domain}_power_status"] = status
            counts = self.states[domain]
            counts[status] = counts.get(status, 0) + 1
        return row

    def summary(self, measurement_start_s=None):
        result = {"source": "RAPL energy_uj", "scope": "whole package during live process samples, including startup and internal warmup; final row excluded",
                  "timestamp_method": "midpoint of batch energy read, seconds from monitor origin",
                  "measurement_start_s": measurement_start_s,
                  "joules_per_token_method": "fully post-warmup interval mean_w / benchmark avg_ts; sampled-window estimate, not total inference energy"}
        for domain in DOMAINS:
            values = self.values[domain]
            joules = sum(x[0] for x in values)
            seconds = sum(x[1] for x in values)
            result[domain] = {"samples": len(values), "status_counts": dict(self.states[domain]),
                              "mean_w": joules / seconds if seconds else None,
                              "max_w": max((x[2] for x in values), default=None),
                              "sampled_energy_j": joules if values else None,
                              "sampled_seconds": seconds if values else None,
                              "joules_per_token": None}
            measured = [v for v in values if measurement_start_s is not None and v[3] >= measurement_start_s]
            measured_seconds = sum(v[1] for v in measured)
            measured_joules = sum(v[0] for v in measured)
            result[domain]["measurement"] = {
                "status": "marker_missing" if measurement_start_s is None else "ok" if measured else "no_complete_interval",
                "samples": len(measured), "sampled_energy_j": measured_joules if measured else None,
                "sampled_seconds": measured_seconds if measured else None,
                "mean_w": measured_joules / measured_seconds if measured_seconds else None,
            }
        return result


def attach_token_energy(summary, rows):
    """Only post-internal-warmup intervals can contribute to the estimate."""
    power = summary.get("power")
    if not power:
        return
    rate = None
    if len(rows) == 1:
        try:
            candidate = float(rows[0]["avg_ts"])
            if candidate > 0 and math.isfinite(candidate):
                rate = candidate
        except (ValueError, TypeError, KeyError):
            pass
    for domain in DOMAINS:
        entry = power.get(domain, {})
        watts = (entry.get("measurement") or {}).get("mean_w")
        entry["joules_per_token"] = watts / rate if watts is not None and rate else None
