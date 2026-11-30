"""Validate taskset CPU lists against CPUs available to this worker."""
import os
import re
import shutil
import sys


def parse_cpu_list(value, available):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:-[0-9]+)?(?:,[0-9]+(?:-[0-9]+)?)*", value):
        raise ValueError("cpus 항목은 '0-7' 또는 '0,2-3' 형식의 문자열이어야 합니다")
    selected = set()
    limit = max(available, default=-1)
    for part in value.split(","):
        bounds = [int(x) for x in part.split("-")]
        start, end = bounds[0], bounds[-1]
        # Bound ranges before expanding them, including malformed huge inputs.
        if start > end or end > limit:
            raise ValueError(f"사용할 수 없는 CPU 범위: {part}")
        selected.update(range(start, end + 1))
    if not selected <= available:
        raise ValueError(f"존재하지 않거나 허용되지 않은 CPU: {sorted(selected - available)}")
    return selected


def validate_cpus(req, *, for_submission=False):
    """제출 때는 노트북 CPU 번호, 실행 때는 워커의 허용 범위를 검사한다."""
    if "cpus" not in req:
        return
    values = req["cpus"]
    if not isinstance(values, list) or not values:
        raise ValueError("cpus는 CPU 집합 문자열의 비어 있지 않은 목록이어야 합니다")
    if for_submission:
        # 공용 측정 노트북의 논리 CPU는 0~15다. 제출자 셸의 제한과 구분한다.
        for value in values:
            parse_cpu_list(value, set(range(16)))
        return
    if sys.platform != "linux" or not hasattr(os, "sched_getaffinity"):
        raise ValueError("cpus 코어 고정은 Linux에서 지원합니다")
    available = os.sched_getaffinity(0)
    for value in values:
        parse_cpu_list(value, available)
    if shutil.which("taskset") is None:
        raise ValueError("cpus 코어 고정에는 taskset이 필요합니다")
