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
                (f"cpu_{d}_power_w", f"cpu_{d}_power_status")]


def empty_power(status):
    return {k: v for d in DOMAINS for k, v in
            ((f"cpu_{d}_power_w", None), (f"cpu_{d}_power_status", status))}


def read_energy(path):
    """Use existing noninteractive sudo access only for a fixed RAPL energy path."""
    try:
        return int(path.read_text().strip()), "ok"
    except PermissionError:
        # Custom roots used by tests cannot invoke privileged commands.
        if path.parent.parent != ROOT or not re.fullmatch(r"intel-rapl:\d+(?::\d+)?", path.parent.name):
            return None, "permission_denied"
        try:
            result = subprocess.run(["sudo", "-n", "/bin/cat", str(path)],
                                    capture_output=True, text=True, timeout=0.5)
            if result.returncode:
                return None, "permission_denied"
            return int(result.stdout.strip()), "ok"
        except (OSError, subprocess.TimeoutExpired):
            return None, "read_error"
        except (ValueError, UnicodeError):
            return None, "invalid_value"
    except (ValueError, UnicodeError):
        return None, "invalid_value"
    except OSError:
        return None, "read_error"


class PowerMonitor:
    def __init__(self, root=ROOT, clock=time.monotonic, reader=read_energy):
        self.clock, self.reader = clock, reader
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
        for domain in DOMAINS:
            status = row[f"cpu_{domain}_power_status"]
            if not final and domain in self.zones:
                path = self.zones[domain]
                energy, status = self.reader(path / "energy_uj")
                now = self.clock()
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
                        self.values[domain].append((delta / 1e6, seconds, watts))
                        status = "ok"
                    elif old:
                        status = "counter_reset"
            row[f"cpu_{domain}_power_status"] = status
            counts = self.states[domain]
            counts[status] = counts.get(status, 0) + 1
        return row

    def summary(self):
        result = {"source": "RAPL energy_uj", "scope": "whole package during live process samples, including startup and internal warmup; final row excluded",
                  "joules_per_token_method": "mean_w / benchmark avg_ts (estimate, not isolated inference energy)"}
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
        return result


def attach_token_energy(summary, rows):
    """Package power divided by throughput, explicitly marked as an estimate."""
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
        watts = entry.get("mean_w")
        entry["joules_per_token"] = watts / rate if watts is not None and rate else None
