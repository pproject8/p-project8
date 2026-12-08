"""운영체제의 코어 정보를 읽기만 한다."""
import os
import platform
from pathlib import Path


def cpu_list(text):
    result = set()
    for entry in text.strip().split(","):
        bounds = entry.split("-")
        if len(bounds) not in (1, 2):
            raise ValueError("잘못된 CPU 목록입니다.")
        low = int(bounds[0])
        high = int(bounds[-1])
        if low < 0 or high < low or high > 65535:
            raise ValueError("CPU 번호 범위가 잘못됐습니다.")
        result.update(range(low, high + 1))
    return result


def detect_hardware(root=Path("/sys"), cpuinfo=Path("/proc/cpuinfo"), system=None, allowed=None):
    info = {"supported": False, "system": system or platform.system(), "model": "확인 불가"}
    if info["system"] == "Windows":
        from thread_windows import detect_windows
        return detect_windows()
    if info["system"] == "Darwin":
        from thread_macos import detect_macos
        return detect_macos()
    if info["system"] != "Linux":
        return {**info, "reason": "자동 탐지는 Windows, Linux, macOS를 지원합니다. 수동 입력을 사용하세요."}
    try:
        raw = cpuinfo.read_text()
        for line in raw.splitlines():
            if line.startswith("model name"):
                info["model"] = line.split(":", 1)[1].strip()
                break
        if "GenuineIntel" not in raw:
            raise ValueError("이 근사식의 자동 탐지는 Intel CPU만 지원합니다.")
        online = cpu_list((root / "devices/system/cpu/online").read_text())
        affinity = set(os.sched_getaffinity(0)) if allowed is None else set(allowed)
        if not online <= affinity:
            raise ValueError("CPU 접근이 제한돼 있습니다. 전체 장비 구성으로 추천할 수 없습니다.")
        groups = []
        for name in ("cpu_core", "cpu_atom"):
            candidates = [root / "devices" / name / "cpus",
                          root / "bus/event_source/devices" / name / "cpus"]
            path = next((p for p in candidates if p.is_file()), None)
            if path is None:
                raise ValueError("P/E코어를 식별할 sysfs 정보가 없습니다. 코어 수를 추측하지 않습니다.")
            groups.append(cpu_list(path.read_text()) & online)
        pcpus, ecpus = groups
        if not pcpus or pcpus & ecpus or pcpus | ecpus != online:
            raise ValueError("P/E코어 집합이 전체 온라인 CPU와 일치하지 않습니다.")
        physical = []
        for cpus in groups:
            cores = set()
            for cpu in cpus:
                sibling = cpu_list((root / f"devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text())
                sibling &= online
                if cpu not in sibling or not sibling <= cpus:
                    raise ValueError("하이퍼스레드 정보가 코어 종류와 일치하지 않습니다.")
                cores.add(frozenset(sibling))
            if sum(map(len, cores)) != len(cpus):
                raise ValueError("하이퍼스레드 집합이 서로 겹칩니다.")
            physical.append(cores)
        p, e = map(len, physical)
        h = len(pcpus) - p
        if any(len(x) > 2 for x in physical[0]) or any(len(x) != 1 for x in physical[1]):
            raise ValueError("지원하지 않는 SMT 구성입니다.")
        return {**info, "supported": True, "p": p, "e": e, "h": h,
                "logical": len(online), "p_cpus": sorted(pcpus), "e_cpus": sorted(ecpus),
                "source": "Linux sysfs / PMU cpus / thread_siblings_list"}
    except (OSError, ValueError, AttributeError) as exc:
        return {**info, "reason": str(exc)}
