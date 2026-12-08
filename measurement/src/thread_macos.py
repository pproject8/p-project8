"""macOS의 공개 sysctl 코어 정보를 읽는다. 벤치마크는 실행하지 않는다."""
import subprocess


def read_sysctl(name):
    result = subprocess.run(['/usr/sbin/sysctl', '-n', name], capture_output=True,
                            text=True, timeout=3, check=True)
    return result.stdout.strip()


def detect_macos():
    info = {'supported': False, 'system': 'Darwin', 'model': '확인 불가'}
    try:
        info['model'] = read_sysctl('machdep.cpu.brand_string')
        physical = int(read_sysctl('hw.physicalcpu'))
        logical = int(read_sysctl('hw.logicalcpu'))
        if not 1 <= physical <= logical <= 4096:
            raise ValueError('macOS 코어 수가 일치하지 않습니다.')
        if info['model'].startswith('Apple '):
            levels = int(read_sysctl('hw.nperflevels'))
            if not 1 <= levels <= 16:
                raise ValueError('지원하지 않는 성능 등급 수입니다.')
            p = e = h = total_logical = 0
            for level in range(levels):
                prefix = f'hw.perflevel{level}'
                name = read_sysctl(prefix + '.name').casefold()
                cores = int(read_sysctl(prefix + '.physicalcpu'))
                threads = int(read_sysctl(prefix + '.logicalcpu'))
                if not 1 <= cores <= threads <= 2 * cores:
                    raise ValueError('성능 등급의 코어 정보가 일치하지 않습니다.')
                if name == 'performance':
                    p += cores
                    h += threads - cores
                elif name == 'efficiency' and threads == cores:
                    e += cores
                else:
                    raise ValueError('성능 등급을 P/E로 구분하지 못했습니다. 직접 입력하세요.')
                total_logical += threads
            if p < 1 or p + e != physical or total_logical != logical:
                raise ValueError('성능 등급 합계가 전체 CPU 수와 다릅니다.')
        else:
            if read_sysctl('machdep.cpu.vendor') != 'GenuineIntel':
                raise ValueError('지원하지 않는 Mac CPU입니다. 직접 입력하세요.')
            p, e, h = physical, 0, logical - physical
            if h > p:
                raise ValueError('지원하지 않는 SMT 구성입니다.')
        return {**info, 'supported': True, 'p': p, 'e': e, 'h': h,
                'logical': logical, 'source': 'macOS sysctl / performance levels',
                'classification_note': 'Intel 실험 계수를 그대로 적용한 추정입니다. Mac 최적값으로 검증하지 않았습니다.'}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {**info, 'reason': f'자동 탐지를 사용할 수 없습니다. 직접 입력하세요. ({exc})'}
