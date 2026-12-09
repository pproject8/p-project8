"""PR #96의 경험식. 측정 및 시스템 설정 변경을 하지 않는다."""
import math

FORMULA_REVISION = "4fa500d8ae0d3fc5ce65e60384eb1abf8340dd90"
SOURCE = "https://github.com/pproject8/p-project8/pull/96"
A, B, C = 0.8361355751267681, 0.23368694955964775, 0.05264211369095273
D, F, G = 0.6842105263157894, 0.05216165413533835, 0.05733082706766912
ALPHA, BETA = 0.6301450992004738, 0.3698549007995262


def validate_counts(p, e, h):
    if any(type(v) is not int for v in (p, e, h)):
        raise ValueError("코어 수는 정수여야 합니다.")
    if p < 1 or e < 0 or not 0 <= h <= p or p + e + h > 4096:
        raise ValueError("P는 1 이상, E는 0 이상, 추가 HT는 0 이상 P 이하여야 합니다.")


def relative_time(n, p, e, h):
    """512:128에 대한 정규화된 합성 시간. 실제 초 단위가 아니다."""
    validate_counts(p, e, h)
    if not math.isfinite(n) or not 1 <= n <= p + e + h:
        raise ValueError("스레드 수가 장비 범위를 벗어났습니다.")
    extra_p = min(n - 1, p - 1)
    extra_e = min(max(n - p, 0), e)
    extra_h = max(n - p - e, 0)
    prefill = 1 + A * extra_p + B * extra_e + C * extra_h
    decode = 1 + D * extra_p + F * extra_e + G * extra_h
    return ALPHA / prefill + BETA / decode


def recommend(p, e, h, q):
    validate_counts(p, e, h)
    if isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or not 50 <= q <= 100:
        raise ValueError("원하는 성능 비율은 50~100%의 유한한 숫자여야 합니다.")
    total = p + e + h
    target = relative_time(total, p, e, h) / (q / 100)
    # PR의 구간별 이차방정식과 같은 단조식을 이분법으로 푼다.
    # P=1, E=0, H=0 같은 길이 0인 구간에서도 동일하게 동작한다.
    lo, hi = 1.0, float(total)
    for _ in range(80):
        mid = (lo + hi) / 2
        if relative_time(mid, p, e, h) <= target:
            hi = mid
        else:
            lo = mid
    continuous = (lo + hi) / 2
    threads = min(total, max(1, math.floor(continuous + 0.5)))
    ratio = relative_time(total, p, e, h) / relative_time(threads, p, e, h) * 100
    return {"threads": threads, "continuous": continuous, "requested_percent": q,
            "estimated_percent": ratio, "below_target": ratio + 1e-9 < q,
            "configuration": {"p": min(threads, p), "e": min(max(threads - p, 0), e),
                              "h": max(threads - p - e, 0)},
            "total": total, "source": SOURCE, "formula_revision": FORMULA_REVISION}
