"""Windows의 코어 관계와 EfficiencyClass를 읽기만 한다."""
import ctypes
import struct


def parse_core_records(data):
    """64비트 SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX 가변 길이 레코드."""
    cores = []
    offset = 0
    occupied = set()
    while offset < len(data):
        if len(data) - offset < 8:
            raise ValueError("Windows CPU 정보 헤더가 잘렸습니다.")
        relation, size = struct.unpack_from("<II", data, offset)
        if size < 8 or offset + size > len(data):
            raise ValueError("Windows CPU 정보 길이가 잘못됐습니다.")
        if relation != 0 or size < 48:
            raise ValueError("지원하지 않는 CPU 관계 정보입니다.")
        flags, efficiency = struct.unpack_from("<BB", data, offset + 8)
        count = struct.unpack_from("<H", data, offset + 30)[0]
        if count != 1:
            raise ValueError("여러 프로세서 그룹의 코어는 수동 입력을 사용하세요.")
        mask, group = struct.unpack_from("<QH", data, offset + 32)
        if group != 0:
            raise ValueError("여러 프로세서 그룹은 수동 입력을 사용하세요.")
        cpus = {cpu for cpu in range(64) if mask & (1 << cpu)}
        if not cpus or occupied & cpus or bool(flags & 1) != (len(cpus) > 1):
            raise ValueError("Windows 코어 및 HT 정보가 일치하지 않습니다.")
        occupied.update(cpus)
        cores.append((efficiency, cpus))
        offset += size
    if not cores:
        raise ValueError("Windows에서 코어 정보를 얻지 못했습니다.")
    return cores


def windows_snapshot():
    import winreg
    from ctypes import wintypes
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise ValueError("Windows 자동 탐지는 64비트 Python이 필요합니다.")
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        vendor = winreg.QueryValueEx(key, "VendorIdentifier")[0]
        model = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetLogicalProcessorInformationEx
    query.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    size = wintypes.DWORD()
    if query(0, None, ctypes.byref(size)) or ctypes.get_last_error() != 122:
        raise OSError("Windows CPU 정보의 버퍼 크기를 읽지 못했습니다.")
    if not 0 < size.value <= 16 * 1024 * 1024:
        raise ValueError("Windows CPU 정보 크기가 잘못됐습니다.")
    buffer = ctypes.create_string_buffer(size.value)
    if not query(0, buffer, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    current = kernel.GetCurrentProcess
    current.argtypes = []
    current.restype = wintypes.HANDLE
    affinity = kernel.GetProcessAffinityMask
    affinity.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
    affinity.restype = wintypes.BOOL
    process_mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
    if not affinity(current(), ctypes.byref(process_mask), ctypes.byref(system_mask)):
        raise ctypes.WinError(ctypes.get_last_error())
    return vendor, model, buffer.raw[:size.value], process_mask.value, system_mask.value


def detect_windows():
    info = {"supported": False, "system": "Windows", "model": "확인 불가"}
    try:
        vendor, model, data, process_mask, system_mask = windows_snapshot()
        info["model"] = model
        if vendor != "GenuineIntel":
            raise ValueError("이 근사식의 자동 탐지는 Intel CPU만 지원합니다.")
        cores = parse_core_records(data)
        classes = sorted({efficiency for efficiency, _ in cores})
        if len(classes) < 2:
            raise ValueError("Windows가 P/E 성능 등급을 구분하지 않습니다. 수동 입력을 사용하세요.")
        high = max(classes)
        pcores = [cpus for efficiency, cpus in cores if efficiency == high]
        ecores = [cpus for efficiency, cpus in cores if efficiency != high]
        if any(len(cpus) > 2 for cpus in pcores) or any(len(cpus) != 1 for cpus in ecores):
            raise ValueError("지원하지 않는 SMT 구성입니다. 수동 입력을 사용하세요.")
        pcpus = set().union(*pcores)
        ecpus = set().union(*ecores)
        mask = sum(1 << cpu for cpu in pcpus | ecpus)
        if process_mask != system_mask or mask != system_mask:
            raise ValueError("CPU 접근 제한 또는 여러 프로세서 그룹이 있습니다. 수동 입력을 사용하세요.")
        return {**info, "supported": True, "p": len(pcores), "e": len(ecores),
                "h": len(pcpus) - len(pcores), "logical": len(pcpus | ecpus),
                "p_cpus": sorted(pcpus), "e_cpus": sorted(ecpus),
                "efficiency_classes": classes,
                "classification_note": "최고 EfficiencyClass는 P, 나머지는 E로 집계합니다. 여러 E 등급은 같은 근사 계수를 사용합니다.",
                "source": "Windows API / GetLogicalProcessorInformationEx / EfficiencyClass"}
    except (OSError, ValueError, AttributeError, ImportError) as exc:
        return {**info, "reason": str(exc)}
