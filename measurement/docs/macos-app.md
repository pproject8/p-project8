# Mac 데스크톱 앱

받은 ZIP을 압축 해제하고 ThreadGuide.app을 실행하세요.
Python이나 WSL을 설치할 필요가 없습니다.
Apple Silicon은 arm64, Intel Mac은 x86_64 ZIP을 사용하세요.

1. CPU 정보 사용 안내를 읽으세요.
2. 자동으로 읽기 또는 직접 입력하기를 선택하세요.
3. 원하는 성능 비율을 입력하고 추천 계산을 누르세요.

자동 읽기는 버튼을 누른 뒤에만 sysctl 정보를 읽습니다.
Apple Silicon은 이름이 Performance, Efficiency인 등급을 구분합니다.
Intel Mac은 물리 코어를 P로, 추가 논리 CPU를 HT로 집계합니다.
탐지 실패 시 직접 입력을 사용할 수 있습니다.

공식과 계수는 PR #96 기준을 그대로 유지합니다.
Intel의 모델, 입력 512, 출력 128 조건에서 얻은 경험식입니다.
Mac에서 실제 최적 성능으로 검증한 추천이 아닙니다.
벤치마크, 설정 변경, CPU 정보 저장 및 외부 전송을 하지 않습니다.

이 빌드는 Apple Developer ID 서명 및 공증을 하지 않았습니다.
빌드 시 내부 ad-hoc 서명 검사는 배포 신뢰 검증과 다릅니다.
Gatekeeper가 차단하면 보안 설정을 해제하지 말고 담당자에게 알려주세요.
공증 배포에는 Apple 개발자 계정과 별도 서명 절차가 필요합니다.

빌드 담당자는 macOS와 Python 3.13 및 Tk가 필요합니다.
저장소에서 `bash measurement/build-macos.sh`를 실행하세요.
일반 사용자에게는 빌드 환경이 필요하지 않습니다.
