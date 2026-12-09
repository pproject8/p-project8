# 공용 측정 워커

**현재 팀원 실행 방식:** 노트북의 본인 홈 폴더에 저장소를 클론한 뒤 직접 측정합니다. [개인 폴더 측정 실행 안내](docs/personal-run.md)를 먼저 확인하세요. 아래 `pp8` 명령과 서비스 설정은 기존 공용 큐 방식의 운영 안내이며, 개인 직접 실행에 필요한 절차는 아닙니다.

YAML 요청을 제출하면 단일 Linux 워커가 llama-bench를 순차 실행합니다.
워커는 결과를 요청별로 저장합니다.
SSH 연결을 끊어도 systemd 서비스는 계속 요청을 처리합니다.
TPS, 준비 시간, 별도 모델 로딩 시간, TTFT를 기록합니다.
CPU 사용률, 클럭, 패키지 온도, 메모리도 기록합니다.
디스크 읽기량과 페이지 폴트도 기록합니다.
메모리와 저장장치 제한은 별도 작업입니다.

TTFT는 TPS 다음, 캐시를 비우는 별도 로딩 이전에 측정합니다. 기존 명령과 `ttft.csv`, `./summary`를 유지하며 `shuffle`/`seed`로 TTFT 순서도 제어합니다. [측정 정의와 실패 처리](docs/ttft.md)를 확인하세요.


## Mac 데스크톱 앱

Python을 포함한 `.app`을 macOS에서 빌드합니다.
Apple Silicon과 Intel Mac용 ZIP을 별도로 만듭니다.
빌드는 `bash measurement/build-macos.sh`로 실행합니다.
GitHub Actions의 Mac desktop build도 사용할 수 있습니다.
실제 측정 없이 PR #96의 계수를 그대로 적용한 추정입니다.
[사용법과 배포 제한](docs/macos-app.md)을 확인하세요.

## Windows 데스크톱 앱

브라우저나 서버 없이 독립 창으로 실행합니다.
`start-desktop.cmd`를 더블클릭하세요.
64비트 Python 3에 포함된 Tk를 사용합니다.
첫 화면에서 CPU 정보 사용 안내를 확인하세요.
자동으로 읽기는 버튼을 누른 뒤에만 정보를 읽습니다.
직접 입력하기는 실제 CPU 정보를 읽지 않습니다.
자동 탐지가 실패해도 직접 입력으로 바꿀 수 있습니다.
처음으로 버튼은 입력 방식을 다시 선택하게 합니다.
선택이나 CPU 정보를 파일에 저장하지 않습니다.
외부 전송, 벤치마크, 시스템 설정 변경은 하지 않습니다.

`build-desktop.cmd`는 PyInstaller 6.22.3을 전용 환경에 설치합니다.
빌드 결과는 `dist/ThreadGuide.exe`입니다.
이 실행 파일은 Python을 포함합니다.
빌드 환경과 실행 파일은 커밋하지 않습니다.
서명하지 않은 실행 파일은 Windows 제어 정책에 차단될 수 있습니다.
이 경우 보안 설정을 해제하지 말고 원본 실행 방식을 사용하세요.

## 근사식 기반 스레드 추천 앱

실제 측정 없이 장비의 코어 구성과 성능 비율로 추천합니다.
Python 3 기본 라이브러리만 사용합니다. sudo는 필요하지 않습니다.

1. Windows 또는 Linux 장비에서 저장소의 measurement 폴더로 이동하세요.
2. 다음 명령으로 로컬 앱을 실행하세요.

```sh
python3 src/thread_app.py --serve
```

3. 같은 장비의 브라우저에서 http://127.0.0.1:8765 를 여세요.
4. 자동 탐지가 실패하면 P코어, E코어, 추가 HT 수를 직접 입력하세요.
   입력 칸은 비어 있습니다. 장비 사양을 확인해 입력하세요.
5. 원하는 성능 비율을 50~100%로 입력하세요. 기본은 90%입니다.
6. 추천 계산을 누르세요. 수동 결과는 사용자 입력 기준으로 표시됩니다.

예를 들어 P=4, E=8, 추가 HT=4, 비율=90이면 10스레드입니다.
수동 입력값은 실제 장비 구성과 일치하는지 검증하지 않습니다.
P와 E는 물리 코어 수입니다. 추가 HT는 논리 CPU 전체 수가 아닙니다.
수는 정수여야 합니다. P는 1 이상, E는 0 이상입니다.
추가 HT는 0 이상 P 이하여야 하며 합계는 4096 이하여야 합니다.

CLI는 `python3 src/thread_app.py --q 90`으로 실행합니다.
포트를 바꾸려면 `--serve --port 8766`을 사용하세요.
SSH 장비는 로컬 포트 포워딩으로 접속하세요.
화면은 앱 서버가 실행되는 장비의 구성을 사용합니다.

Linux sysfs의 cpu_core/cpus, cpu_atom/cpus와 thread_siblings_list를 읽습니다.
P는 물리 P코어 수, E는 물리 E코어 수입니다.
H는 첫 스레드를 제외한 추가 HT 수입니다. 전체 논리 CPU는 P+E+H입니다.
온라인 CPU만 읽습니다. CPU 접근 제한이나 식별 정보 누락 시 원인을 표시합니다.
자동 탐지로 추측하지 않고 수동 입력을 제공합니다.
Windows는 64비트 Python에서 자동 탐지합니다.
`start-thread-app.cmd`를 더블클릭하면 WSL 없이 실행됩니다.
Windows 실행 주소는 http://127.0.0.1:8767 입니다.
CMD에서 `py -3 src/thread_app.py --serve --port 8767`로 실행해도 됩니다.
Python 실행 창은 사용 중 열어 두세요. 종료는 Ctrl+C입니다.

Windows는 GetLogicalProcessorInformationEx의 EfficiencyClass를 읽습니다.
최고 등급을 P, 나머지 등급을 E로 집계합니다.
E와 저전력 E가 여러 등급이면 같은 E 계수를 적용하는 추정입니다.
같은 물리 코어의 논리 CPU 수에서 추가 HT를 계산합니다.
등급 구분이 없거나 다중 프로세서 그룹이면 수동 입력을 제공합니다.
실제 코어 정보만 읽으며 부하나 벤치마크를 실행하지 않습니다.
공식 근거: https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-processor_relationship

macOS는 sysctl 성능 등급과 물리 코어 정보를 읽습니다. 탐지 실패 시 직접 입력합니다.

[PR #96](https://github.com/pproject8/p-project8/pull/96)의
4fa500d8ae0d3fc5ce65e60384eb1abf8340dd90 버전을 사용합니다.
P코어마다 하나, E코어, 추가 HT 순서의 구간식을 계산합니다.
같은 단조 시간식을 이분법으로 풀고 반올림합니다.
공식의 예제 11개와 다른 CPU 구성 5개로 원 계산기와 대조합니다.
P4/E8/H4, 90%이면 연속값 10.2380, 추천 10스레드입니다.
예상 성능은 약 89.3%로, 입력값 이상을 보장하지 않습니다.

계수는 Llama 3.2 3B Q4_K_M, 입력 512/출력 128에서 얻었습니다.
터보 끔, P 2.1 GHz, E 1.5 GHz, PL1/PL2 28 W, 언코어 1.7 GHz 기준입니다.
다른 CPU는 같은 계수를 가정한 추정입니다. 실제 최적값은 아닙니다.
최고 성능도 전체 논리 CPU에 대한 근사식 값입니다.
앱은 모델을 다운로드하거나 CPU 배치와 설정을 바꾸지 않습니다.

## 팀원 사용 방법

Tailscale 연결 후 본인 계정으로 노트북에 SSH 접속합니다. 호스트 주소는 팀 내부 안내를 확인하세요. 처음 그룹에 추가됐다면 SSH에 다시 접속해야 합니다.

```sh
pp8 submit baseline
pp8 submit threads
pp8 submit baseline --threads 4 --repeat 5 --prompt 512 --gen 128
pp8 submit baseline --threads 1 2 4 8 12 16 --repeat 5
pp8 submit baseline --model Llama-3.2-3B-Instruct-Q8_0.gguf
pp8 submit ~/my-request.yaml
pp8 status
```

기본 모델은 Llama 3.2 3B Instruct Q4_K_M입니다. 관리자가 `/srv/pp8/settings.yaml`의 `default_model`을 지정하면 baseline/threads 예시의 모델을 덮어쓰고, `--model`을 주면 그 요청에만 적용합니다. 사용자 YAML의 model은 기본 모델 설정으로 덮어쓰지 않습니다. Q8_0 등 다른 모델은 관리자가 먼저 models_dir에 다운로드해야 합니다.

baseline 기본 조건은 12스레드, Prefill 512토큰, Decode 128토큰, 내부 반복 10회입니다. `threads`는 1·2·4·8·12·16스레드, 내부 반복 5회와 순서 섞기를 사용하는 예시입니다. 장비가 바뀌면 조건도 조정하세요.

출력되는 전체 요청 ID로 상태와 결과를 조회합니다. 아래의 `여기에_전체_요청ID`는 출력된 실제 ID로 바꿉니다. 사용자명만 넣는 것이 아닙니다.

```sh
pp8 status 여기에_전체_요청ID
pp8 result 여기에_전체_요청ID
```

상태는 queue(대기), running(실행), done(전체 성공), partial(일부 조건 실패), failed(전체 실패·오류·중단)입니다. `result`는 결과 경로와 meta.json, CSV, 오류 정보를 출력합니다. 실행 중에는 아직 완성되지 않은 결과일 수 있습니다.

현재 pp와 tg는 분리 측정합니다. `--repeat`는 llama-bench 내부 반복이며 프로세스를 새로 시작하는 독립 반복 횟수가 아닙니다. 반복 1회의 표준편차 0은 안정성을 검증한 결과가 아닙니다. 실험 중 별도 벤치마크를 직접 실행하지 말고 요청으로 제출하세요. 팀원은 `pp8 worker`를 실행할 필요가 없습니다.

## 파일 구성

[모델 로딩 시간 측정](docs/model-loading.md)은 time으로 로딩 전용 프로세스 경과시간을 재고 기존 준비 시간과 별도로 model_loading.csv에 저장합니다.
기본은 TPS 이후 콜드 캐시 독립 반복입니다. 기존 명령과 ./summary로 사용합니다.

```text
measurement/
  src/team.py             제출·조회·단일 큐 워커
  src/worker.py           조건 조합별 llama-bench 실행
  requests/               3B 요청 예시
  tests/                  큐·실패·결과 저장 테스트
  settings.example.yaml   기계별 설정 예시
  deploy/                 서비스 및 기존 환경 전환 스크립트
```

코드는 Git으로 관리합니다. 모델과 llama.cpp 바이너리, 머신별 실제 설정, 공용 큐, 원시 측정 결과는 노트북에 남겨둡니다. 모델 파일을 Git에 올리지 않습니다.

```text
/srv/pp8/repo/             이 저장소의 clone
/srv/pp8/settings.yaml     기존 설정 유지
/srv/pp8/models/           GGUF
/srv/pp8/llama/            llama-bench와 라이브러리
/srv/pp8/work/             queue/running/done/failed/results
/srv/pp8/backups/          전환 전 코드·설정·서비스·실행 상태 백업
```

결과의 `meta.json`에는 모델 SHA256, 환경, 성공/실패 개수와 함께 `pipeline_commit` 및 `pipeline_dirty`를 남깁니다. CSV의 `build`는 llama.cpp 커밋이며 파이프라인 커밋과 별개입니다. 실행 중 코드를 갱신하면 서로 다른 모듈 버전이 섞일 수 있으므로 반드시 워커를 멈춘 뒤 업데이트합니다. Git 밖에서 실행하면 파이프라인 커밋은 null입니다.

## CPU 사용률 기록

기존 실행 명령과 YAML 요청을 그대로 사용합니다. Linux에서는 각 조건의 llama-bench PID를 약 1초마다 관찰하여 결과 폴더에 `monitor.csv`를 자동 생성합니다. 추가 패키지나 sudo 권한은 필요 없습니다. 1초보다 짧은 프로세스도 종료 전 최종 관측값을 남기며, 마지막 관측 구간은 1초보다 짧을 수 있습니다.

| 열 | 의미 |
| --- | --- |
| request_id, order | 요청 ID와 조건 실행 순서. results.csv와 연결 |
| test, threads, repeat | pp/tg 요청 조건, 지정 스레드 수, 내부 반복 횟수 |
| pid, timestamp | 관찰 대상 프로세스와 시간대가 포함된 관측 시각 |
| elapsed_s | 조건 실행 시작 기준 경과 시간 |
| interval_s | 해당 CPU 사용률을 계산한 실제 관측 구간 길이 |
| cpu_percent | 구간 CPU 사용률. 논리 CPU 1개를 완전히 쓰면 100% |
| cpu_time_s | 프로세스의 누적 user+system CPU 시간 |
| cpu_freq_avg_mhz, cpu_freq_min_mhz, cpu_freq_max_mhz | 해당 관측에서 읽힌 논리 CPU 클럭의 평균·최소·최대 (MHz) |
| cpu_freq_mhz_by_cpu | 논리 CPU 번호별 MHz 값의 JSON. 미수집 CPU는 null |
| cpu_freq_cpus_total, cpu_freq_cpus_read | 관측 대상 논리 CPU 수와 읽기 성공 개수 |
| cpu_freq_source, cpu_freq_status | scaling_cur_freq 출처와 ok/partial/unavailable/process_exited 상태 |

여러 스레드를 사용하면 cpu_percent가 100%를 넘을 수 있습니다. 예를 들어 400%는 해당 구간에 논리 CPU 약 4개 분량의 CPU 시간을 사용했다는 뜻이며, 물리 코어 4개에 고정됐다는 의미는 아닙니다. 전체 노트북 CPU 사용률이 아니라 해당 PID의 모든 스레드가 사용한 값이고 별도 자식 프로세스는 포함하지 않습니다.

**관측 범위:** pp/tg라는 표시는 그 조건을 실행하는 프로세스의 구분입니다. 모델 로딩·워밍업·모든 내부 반복과 종료 구간을 포함하며, llama-bench가 보고하는 순수 계산 시간만을 분리한 CPU 기록은 아닙니다. 반복별 CPU 기록이나 초당 순간 최대치를 뜻하지 않습니다. 샘플링 자체의 작은 실행 부하도 있습니다.

`meta.json`의 `cpu_monitor.conditions`에는 조건별 표본 수, 시간 가중 평균(`avg_cpu_percent`), 관측 구간 최대값(`max_cpu_percent`), 누적 CPU 시간과 상태를 저장합니다. 최대값은 관측 구간 평균 중 최대이며 순간 피크가 아닙니다. 종료 코드가 0이 아니거나 시간 초과된 조건도 수집된 CPU 기록은 보존합니다. `/proc` 관찰에 실패하면 상태와 오류를 기록하며 알 수 없는 사용률을 0으로 채우지 않습니다.

Windows 등 비Linux 환경에서는 기존 벤치마크 실행을 유지하지만 CPU 기록은 지원하지 않습니다. 이때 monitor.csv는 헤더만 생성되고 메타데이터에 unsupported로 표시됩니다. 과거 결과 폴더에 CPU 기록을 소급 생성하지 않습니다.

### CPU 코어 고정 요청

Linux 요청에 `cpus: ["0-7", "8-15"]`를 추가합니다.
워커는 각 CPU 집합에서 Prefill과 Decode 조건을 실행합니다.
`threads`와 `load_mode` 조합에 CPU 집합 수를 곱합니다.
`"0,2-3"`처럼 쉼표와 범위도 사용할 수 있습니다.
CPU 번호는 실행 장비의 논리 CPU 번호로 지정합니다.

워커는 측정 명령 앞에 `taskset -c <집합>`을 붙입니다.
결과 CSV와 조건별 메타데이터에 `cpus`를 기록합니다.
대상 CSV는 `results.csv`, `monitor.csv`, `loading.csv`입니다.
`./summary`도 CPU 집합을 표시합니다.
실행 중 `taskset -pc <PID>`로 허용 CPU를 확인할 수 있습니다.
제출 검사는 형식과 공용 노트북의 CPU 번호 0~15를 확인합니다.
제출자 셸의 CPU 제한이나 `taskset` 설치 여부는 검사하지 않습니다.
워커는 실행 전에 자신의 허용 CPU 범위와 `taskset`을 확인합니다.
요청이 큐에 들어가도 워커의 실제 범위에 맞지 않으면 실행을 거부합니다.
시작, 종료, 위험 알림과 콘솔 진행 줄도 CPU 집합을 표시합니다.

`cpus`를 생략하면 워커는 기존 명령과 CSV 열을 유지합니다.
코어 고정은 측정용 llama-bench 프로세스 전체에 적용합니다.
이 범위에는 로딩, 내부 워밍업, Prefill과 Decode가 들어갑니다.
`warmup_s` 사전 워밍업은 기존처럼 코어 고정 없이 먼저 실행합니다.
별도 TTFT와 로딩 전용 도구도 기존 실행 조건을 유지합니다.
코어 고정 처리량만 검증할 때는 두 보조 측정을 끕니다.
요청에 `ttft: false`, `measure_loading: false`를 지정합니다.
workspace 요청 검증기 지원은 workspace #21에서 다룹니다.

### CPU 클럭 기록과 해석

CPU 사용률과 같은 관측 행에서 `/sys/devices/system/cpu/cpuN/cpufreq/scaling_cur_freq`를 읽고 kHz를 MHz로 변환합니다. 대상은 그 시점의 llama-bench 메인 스레드 affinity에 포함된 논리 CPU입니다. 코어 고정을 하지 않은 현재 장비에서는 보통 16개 전체가 대상이며, P/E코어와 쉬는 CPU도 섞입니다. 별도 스레드가 서로 다른 affinity를 가지면 그 스레드의 허용 CPU 집합까지 추적하지는 않습니다.

**클럭 평균은 실제 작업 코어만의 평균이나 사용률 가중 평균이 아닙니다.** 드라이버가 보고한 주파수 표본이고 정확한 순간 하드웨어 클럭 또는 프로세스의 유효 클럭으로 단정하지 않습니다. P/E코어 구분이나 개별 CPU의 경향은 `cpu_freq_mhz_by_cpu` 원본으로 확인합니다. 같은 주파수 정책을 공유하는 논리 CPU는 보고값이 중복될 수 있습니다. 값은 순차적으로 읽으므로 모든 CPU가 정확히 동일한 순간의 값은 아닙니다.

`meta.json`의 조건별 `frequency`에 유효 표본 수, `mean_sample_avg_mhz`(유효 관측별 CPU 평균의 단순 평균), `min_observed_mhz`, `max_observed_mhz`, 상태별 개수를 남깁니다. CPU 사용률 평균은 시간 가중 평균이지만 이 클럭 요약은 스냅샷 표본의 단순 평균입니다. 수집 실패는 빈 칸/null로 남기며 0MHz로 대체하지 않습니다.

프로세스가 끝난 뒤의 최종 행은 직전 구간 CPU 사용률을 남깁니다.
종료 후 클럭과 온도는 비우고 `process_exited`로 표시합니다.
1초보다 빨리 끝나는 실행은 클럭과 온도 표본이 없을 수 있습니다.
기존 `monitor.csv` 열 뒤에 새 관측 열을 추가합니다.
거버너와 클럭 제한값은 변경하지 않습니다.

### CPU 패키지 온도 기록

`cpu_temp_c`는 실행 중 관측한 CPU 패키지 온도이며 단위는 °C입니다.
`coretemp`의 `Package id N` 센서를 찾습니다.
패키지가 여러 개면 가장 뜨거운 패키지 값을 기록합니다.
유효 범위는 0°C 초과, 150°C 미만입니다.
온도를 읽지 못하면 값은 비우고 `cpu_temp_status`에 이유를 남깁니다.

| 상태 | 의미 |
| --- | --- |
| `ok` | 패키지 센서를 정상으로 읽음 |
| `partial` | 확인된 coretemp 센서 중 일부만 읽음 |
| `sensor_not_found` | coretemp 패키지 센서를 찾지 못함 |
| `read_error` | hwmon 탐색 또는 확인된 coretemp 센서 읽기 실패 |
| `invalid_value` | 센서 값의 형식이나 온도 범위가 잘못됨 |
| `process_exited` | 프로세스 종료 후 표본이며 온도는 비어 있음 |
| `unsupported` | Linux 이외 환경 |

워커는 조건별 집계를 `meta.json`에 함께 저장합니다.
위치는 `cpu_monitor.conditions[].temperature`입니다.
`samples`와 `status_counts`는 유효 표본 수와 상태별 표본 수입니다.
`first_c`, `mean_c`, `max_c`는 시작, 평균, 최고 온도입니다.
시작은 실행 중 첫 유효 표본이며 실행 전 온도가 아닙니다.
평균은 `ok`와 `partial` 표본의 산술 평균입니다.
종료 표본과 `warmup_s` 사전 워밍업은 집계에서 제외합니다.
유효 표본이 없으면 값은 `null`입니다.

TPS와의 비교는 `request_id`와 `order`로 results.csv와 연결합니다. 클럭은 약 1초마다 관찰하지만 현재 TPS는 조건의 내부 반복 전체를 집계한 값이므로 초별 TPS 또는 각 반복의 정확한 계산 구간과 직접 대응하지 않습니다. 클럭이 낮을 때 TPS도 낮아지는지 탐색하는 자료이며, 이것만으로 속도 변화의 인과관계나 발열 원인을 확정하지 않습니다.

출처: [Linux CPUFreq 공식 문서](https://docs.kernel.org/admin-guide/pm/cpufreq.html#policy-interface-in-sysfs).

## 로컬 개발과 테스트

```sh
git clone https://github.com/pproject8/p-project8.git
cd p-project8
python3 -m venv .venv
.venv/bin/pip install -r measurement/requirements.txt
.venv/bin/python -m unittest discover -s measurement/tests -v
```

별도 개발 환경에서 직접 실행할 때는 settings.example.yaml을 measurement/settings.yaml로 복사해 자신의 절대 경로로 수정한 뒤 사용합니다. 실제 설정은 커밋하지 않습니다.

```sh
.venv/bin/python measurement/src/team.py --settings measurement/settings.yaml submit baseline
.venv/bin/python measurement/src/team.py --settings measurement/settings.yaml worker
```

공용 `/srv/pp8/work`를 지정한 설정으로 개발용 워커를 함께 실행하지 마세요. 같은 큐의 중복 워커는 Linux flock으로 차단하지만 직접 llama-bench를 실행하는 것까지 막지는 않습니다. 이 코드는 신뢰하는 팀 그룹에서 사용하는 방식이며 계정별 작업 파일 격리 시스템은 아닙니다.

## 디스코드 알림

공용 워커와 개인 직접 실행(`worker.py`)은 `settings.yaml` 에 `discord_webhook_url` 이 있으면 요청 시작(요청 ID, 제출자, 조건 수), 종료(done, partial, failed와 소요 시간), 조건 실패와 시간 초과(요청당 처음 3건, 나머지는 종료 알림에 개수로)를 그 웹훅으로 보냅니다. 개인 설정에 키가 없으면 `/srv/pp8/settings.yaml` 의 값을 쓰고, 빈 값이면 알림을 끕니다. 시작과 종료 알림만 `@everyone` 으로 팀 전원을 부르고, 그 밖의 멘션은 막아 둡니다. 설정이 없으면 알림 없이 측정만 합니다. 전송이 실패해도 측정은 계속되고, 워커 로그에는 예외 종류와 상태 코드만 남깁니다. 웹훅 URL은 비밀 값이므로 커밋하지 않습니다.

## 기존 공용 환경의 Git 전환

아래 절차는 기존 `jungwon` 서비스 계정, `pp8` 그룹, 설정 및 모델·결과 폴더를 유지하는 노트북용입니다. 다른 장비에서는 서비스 계정과 경로를 먼저 조정하세요.

1. 기존 코드가 수정됐다면 먼저 diff를 확인합니다. 팀원에게 잠시 요청 제출을 중단하도록 안내합니다.
2. `/srv/pp8/repo`에 저장소를 clone하고 사용할 커밋을 확인합니다.
3. 기존 `/srv/pp8/settings.yaml`을 유지한 채 테스트와 짧은 3B 측정을 별도 임시 작업 폴더에서 확인합니다.
4. 대기·실행 중 요청이 없을 때 다음을 실행합니다.

```sh
sudo bash /srv/pp8/repo/measurement/deploy/migrate-existing.sh
systemctl status pp8-worker --no-pager
pp8 submit baseline --threads 12 --repeat 1 --prompt 32 --gen 8
pp8 status
```

전환 스크립트는 큐가 비었는지 확인하고, 기존 서비스·명령 래퍼와 코드·요청·설정·결과를 백업합니다. 서비스와 명령을 clone 경로로 바꾸며, 시작 실패 시 이전 서비스와 래퍼를 복구합니다. 설정·모델·결과와 이전 코드 디렉터리를 삭제하지 않습니다. 팀원이 전환 중 새 요청을 제출하지 않도록 협의해야 합니다.

다른 팀원 계정에서도 짧은 요청 제출과 결과 읽기를 확인하세요. Git 전환만으로 계정별 검증까지 완료되는 것은 아닙니다.

## 이후 코드 업데이트

진행 중 측정이 끝나고 큐가 비었는지 확인한 뒤 업데이트합니다. 서비스 시작 실패 시 이전 커밋으로 돌아가야 하므로 커밋 ID를 기록합니다.

```sh
pp8 status
sudo systemctl stop pp8-worker
cd /srv/pp8/repo
git rev-parse HEAD
git status --short
git pull --ff-only origin main
python3 -m unittest discover -s measurement/tests -v
sudo systemctl start pp8-worker
systemctl status pp8-worker --no-pager
```

로컬 수정이나 테스트 실패가 있으면 갱신을 중단하고 원인을 해결하세요. 임의의 강제 reset으로 덮어쓰지 않습니다. 워커 중단 시 남은 요청은 다음 시작 때 failed로 이동하며 자동 재시도하지 않습니다. 조건 시간 초과는 기본 3600초이고 설정의 condition_timeout_seconds로 변경할 수 있습니다.

## 수동 복구

전환 시 출력된 백업 디렉터리의 `pp8-worker.service`와 `pp8`를 각각 원래 위치에 복원한 후 daemon-reload와 start를 실행하면 됩니다. 기존 team-src는 복구 확인 전 삭제하지 않습니다. 결과 폴더를 과거 백업으로 덮어쓰면 새 결과를 잃을 수 있으므로 서비스 복구 과정에서는 결과를 복원하지 않습니다.


### 모델 준비 시간 기록

기존 실행 명령을 그대로 사용하면 결과 폴더에 `loading.csv`도 저장됩니다.
`startup_to_warmup_s`는 프로세스 실행 직전부터 llama-bench의 첫 워밍업 직전 진행 메시지를 관찰할 때까지의 시간(초)입니다. 프로세스 시작, 백엔드 및 모델 로딩, 컨텍스트와 스레드 풀 초기화를 포함합니다. 순수 파일 읽기 시간, TTFT, 첫 워밍업 계산 시간은 아닙니다.

이 값은 폴링 관찰 시점의 상한이며 `lower_bound_s`와 `upper_bound_s`로 관찰 범위를 함께 저장합니다. 약 50 ms 간격으로 확인하되 실제 간격은 시스템 부하에 따라 길어질 수 있습니다. 메시지가 없으면 `marker_missing`, 지원하지 않는 플랫폼은 `unavailable`로 표시하고 시간은 빈 값으로 둡니다. 실패/시간 초과에서도 이미 관찰한 값은 보존하며 성공 여부는 meta.json의 ok/failed와 run.log를 함께 확인합니다.

각 pp/tg 조건은 별도 프로세스이므로 준비 시간이 하나씩 기록됩니다. `repeat: 10`은 계산 반복 수이며 로딩 시간 표본 10개를 뜻하지 않습니다. OS 파일 캐시는 통제하지 않고, 실행 전에 모델 해시도 읽으므로 cold load 측정으로 해석하지 않습니다. 캐시를 비우거나 모델 로딩 방식, 기존 TPS/CPU 기록 형식을 변경하지 않습니다. 원본 진행 메시지는 run.log에 저장되고 요약은 meta.json의 loading_measurement에 저장됩니다. llama-bench는 `--progress` 옵션이 필요합니다.


### 메모리 사용량 기록

기존 실행 명령으로 `monitor.csv` 뒤에 다음 열도 저장합니다. 별도 패키지나 sudo 없이 Linux `/proc/PID/status`를 약 1초마다 읽습니다.

| 열 | 의미 |
| --- | --- |
| memory_rss_bytes | VmRSS: 현재 RAM에 상주하는 프로세스 메모리 |
| memory_hwm_bytes | VmHWM: 해당 시점까지 커널이 보고하는 RSS 최고값 |
| memory_vms_bytes | VmSize: 가상 주소 공간 크기이며 실제 RAM 사용량이 아님 |
| memory_swap_bytes | VmSwap: 비공유 익명 메모리의 스왑 사용량이며 shmem 스왑은 제외 |
| memory_source / memory_status | 출처 및 ok / partial / unavailable / process_exited 상태 |

단위는 bytes이며 proc의 kB에 1024를 곱합니다. MiB로 읽으려면 1,048,576으로 나눕니다. 누락/권한 오류/프로세스 종료는 빈 값으로 저장하고 실제 스왑 0과 구분합니다. Windows에서는 기존과 같이 모니터링이 지원되지 않으며 CSV는 헤더만 저장합니다.

RSS는 공유 라이브러리 및 mmap 파일의 상주 페이지를 포함합니다. 모델 파일 크기, 노트북 전체 사용량, cgroup의 memory.current와 다른 지표이며 자식 프로세스는 합산하지 않습니다. RSS 계수는 커널의 근사값이고 짧은 순간의 피크를 놓칠 수 있습니다.

`meta.json`의 `cpu_monitor.conditions[].memory`에 유효 RSS 표본의 단순 평균(mean_sample_rss_bytes), 관측 RSS 최대(max_observed_rss_bytes), 관측된 VmHWM의 최대(max_observed_hwm_bytes), 관측 스왑 최대 및 표본 수/상태 개수를 저장합니다. 평균은 시간 가중 평균이 아니며 두 최대값 모두 프로세스 전체 수명의 정확한 최대 사용량을 보장하지 않습니다. CPU/클럭/준비 시간 및 TPS 기록은 유지하며 메모리 제한이나 스왑 설정은 변경하지 않습니다.


### 디스크 읽기와 페이지 폴트 기록

기존 실행 명령을 유지하며 `monitor.csv`에 다음 네 누적 카운터를 추가합니다. 별도 패키지·sudo 없이 기존 CPU/메모리 관측과 함께 약 1초마다 읽습니다.

| 열 | 의미 |
| --- | --- |
| io_read_bytes | /proc/PID/io read_bytes: 해당 프로세스에 계상된 저장장치 계층 읽기 바이트 |
| io_rchar_bytes | /proc/PID/io rchar: read 계열 호출에서 읽은 바이트, 파일 캐시 적중도 포함 |
| minor_faults | /proc/PID/stat minflt: 디스크에서 페이지를 가져올 필요 없이 처리한 페이지 폴트 누적 횟수 |
| major_faults | /proc/PID/stat majflt: 디스크에서 페이지를 가져와야 했던 페이지 폴트 누적 횟수 |

각 열에 `_delta`(이전 유효 관측 이후 증가량), `_interval_s`(그 관측 간 실제 시간), `_per_s`(증가량/초), `_status`도 저장합니다. 읽기량은 bytes와 bytes/s, 폴트는 횟수와 횟수/s입니다. 첫 증가량은 프로세스 실행 전 0을 기준으로 계산합니다. 누락이 끼면 해당 카운터의 마지막 유효 관측부터 시간을 계산하며 누락을 0으로 대체하지 않습니다. 감소한 카운터는 counter_decreased로 표시합니다.

`meta.json`의 `cpu_monitor.conditions[].io_and_faults`에 카운터별 마지막 누적값, 관측 시각, 평균 및 관측 최대 속도, 상태 개수와 `final_observed`를 저장합니다. 종료 전 최종 카운터 읽기를 시도하되 이 장비에서는 종료 후 `/proc/PID/io`를 읽지 못할 수 있습니다. `final_observed: false`이면 전체 실행의 확정 총량이 아닌 마지막 관측 누적값입니다. 짧게 끝난 실행은 I/O 표본이 없을 수 있습니다. 정상/실패/시간 초과에서도 가능한 값은 보존합니다.

관측 대상은 로딩·워밍업·계산을 포함한 llama-bench 프로세스이며 모델 파일만의 I/O나 SSD 전체 사용량이 아닙니다. stat의 자식 폴트 필드는 제외하며 프로세스 트리를 별도 합산하지 않습니다. OS I/O 계상 규칙은 적용됩니다.

캐시가 데워져 있으면 `io_read_bytes`가 0이어도 정상입니다. 워커가 모델 해시를 먼저 읽어 캐시를 데울 수 있으며 이 읽기는 워커에 속하므로 llama-bench 카운터에는 포함하지 않습니다. rchar는 mmap 접근량 전체를 나타내지 않으므로 `rchar - read_bytes`를 캐시 적중량으로 계산하면 안 됩니다. major fault 횟수는 디스크 요청 수나 `횟수 × 페이지 크기`의 읽기량과 일치하지 않습니다. 캐시 비우기, 스왑 및 자원 제한 설정은 변경하지 않습니다.

정의 참고: https://docs.kernel.org/filesystems/proc.html


## 한 줄로 결과 요약 보기

SSH 접속 후 개인 클론의 measurement 폴더에서 실행합니다.

```bash
cd ~/p-project8/measurement
./summary
```

개인 settings.yaml의 work_dir에서 최근 결과(기본 워커가 생성한 시간순 요청 ID)를 찾아 TPS, 준비 시간, CPU 평균/관측 최대, 평균 보고 클럭, RSS 평균/관측 최대, 스왑, 디스크/read 계열 읽기량, minor/major 페이지 폴트를 출력합니다. 결과를 읽기만 하며 측정을 새로 실행하지 않습니다.

특정 결과는 요청 ID를 붙입니다.

```bash
./summary 20261102-005918-exp0-baseline
```

기존 클론은 먼저 `git pull --ff-only`로 업데이트합니다. 실행 파일 권한은 Git에 포함되어 있어 별도 설치·sudo·alias가 필요 없습니다. `.venv/bin/python`이 있으면 사용하고, 없으면 python3를 사용합니다(기존 PyYAML 필요). 다른 위치의 설정은 `./summary --settings /절대경로/settings.yaml`로 선택합니다. 개인 실행에서는 기존 공용 `/usr/local/bin/pp8 result`와 구분해서 사용합니다.

최근 결과가 미완료면 이전 결과로 자동 넘어가지 않고 안내합니다. 예전 결과에서 기록하지 않은 값은 미기록으로 표시합니다. 실패 조건과 마지막 I/O 관측 여부도 함께 표시합니다.


### RAPL 전력 기록 (#97)

모니터는 조건 실행 중 1초마다 RAPL 에너지를 읽습니다.
`cpu_package_power_w`, `cpu_core_power_w`, `cpu_uncore_power_w`를 기록합니다.
각 값에는 같은 접두사의 `power_status` 열이 있습니다.
읽기 실패와 센서 부재는 빈 값으로 기록합니다. 0W로 바꾸지 않습니다.
에너지 기준값은 프로세스 시작 전에 읽습니다.
종료 행은 `process_exited`로 남기고 전력 집계에서 제외합니다.

권한이 없으면 기존 `sudo -n /bin/cat` 권한으로 재시도합니다.
여러 영역은 한 명령으로 읽습니다. 제한 시간은 전체 0.5초입니다.
일부 파일만 읽히면 영역 간 값이 바뀌지 않도록 해당 묶음을 비웁니다.
읽기 전후 시각의 중간값을 에너지 표본 시각으로 씁니다.
실제 커널 읽기 시각과는 차이가 남을 수 있습니다.
`cpu_{영역}_energy_start_s`, `energy_end_s`, `energy_j`도 기록합니다.
시각은 모니터 시작 기준 초이며, 각 차분 구간을 나타냅니다.
읽는 대상은 고정된 RAPL sysfs 에너지 파일뿐입니다.
권한을 새로 부여하거나 sysfs 파일 권한을 바꾸지 않습니다.
비대화형 권한이 없으면 `permission_denied`로 기록합니다.
`counter_reset`과 `invalid_value`도 빈 값으로 구분합니다.
카운터 감소는 최대 범위로 한 번 순환한 것으로 계산합니다.
표본 간 두 번 이상 순환하는 장시간 간격은 지원하지 않습니다.

`cpu_monitor.conditions[].power`에 조건별 요약을 저장합니다.
각 영역에 `mean_w`, `max_w`, `sampled_energy_j`를 저장합니다.
평균은 유효한 에너지 차분의 합을 유효 시간의 합으로 나눕니다.
읽기 실패 뒤에는 기준값부터 다시 잡습니다.
전력은 장비 전체 패키지 값입니다. 해당 프로세스만의 값은 아닙니다.
준비와 내부 워밍업을 포함하며 온도 기록과 같은 구간을 관측합니다.

`joules_per_token`은 본 측정 구간 평균 전력 / 처리량의 추정값입니다.
`prompt run 1/N` 또는 `generation run 1/N`으로 시작을 잡습니다.
`loading.startup_to_warmup_s`는 내부 워밍업 시작이라 쓰지 않습니다.
`measurement.start_s`는 본 측정 시작 로그를 관측한 상한 시각입니다.
각 영역의 `measurement`에는 이 경계 뒤의 완전한 구간만 더합니다.
경계를 걸친 구간과 프로세스 종료 뒤의 표본은 제외합니다.
따라서 로딩과 내부 워밍업 에너지는 이 추정에 섞이지 않습니다.
경계 관측 지연과 끝부분 누락 때문에 전체 추론 에너지는 아닙니다.
경계, 완전한 구간, 처리량 중 하나라도 없으면 `null`입니다.
기존 `mean_w`와 `max_w`는 전체 실행 구간 요약으로 유지합니다.
이전 결과는 요약에서 `미기록`으로 표시합니다.
