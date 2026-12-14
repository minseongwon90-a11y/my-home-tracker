# 우리집 부동산 트래커 (GitHub Pages + Actions 자동 업데이트)

동천역, 수지구청역, 성복역, 상현역, 죽전역, 오리역, 구성역 인근 **전용 84㎡ 이상** 아파트 실거래가와 용인·성남 청약 일정을 매일 아침 자동으로 수집하여 가족과 공유하는 무료 웹 대시보드입니다.

## 폴더 구조
- `index.html`: 실제 웹페이지 (모바일·PC 자동 반응형, 틀 고정 없음)
- `config/apartments.json`: 추적할 전철역 및 아파트 단지 목록 (단지 추가 시 여기만 수정)
- `config/profile.json`: 우리 가족 조건 및 대출 계산 기준 (소득·조건 변경 시 여기만 수정)
- `scripts/fetch_data.py`: 국토교통부 실거래가 API & 청약홈 API 자동 수집 스크립트
- `.github/workflows/daily_update.yml`: 매일 한국시간 오전 7:30 자동 실행 워크플로우
- `data/latest.json`: 자동 생성되는 최신 JSON 데이터

## 빠른 구축 4단계
1. **공공데이터포털(data.go.kr)**에서 아래 2개 무료 OpenAPI 활용 신청 후 `일반 인증키` 복사
   - `국토교통부_아파트 매매 실거래가 자료`
   - `한국부동산원_청약홈 분양정보 조회 서비스`
2. **GitHub 새 저장소(Public)** 생성 후 이 폴더의 파일 전체 업로드
3. 저장소 `Settings → Secrets and variables → Actions → New repository secret`에서 시크릿 등록
   - Name: `MOLIT_API_KEY` / Value: 공공데이터포털 일반 인증키
   - Name: `APPLYHOME_API_KEY` / Value: 공공데이터포털 일반 인증키 (같은 계정이면 동일 키 사용)
4. 저장소 `Settings → Pages`에서 Branch를 `main` / `/ (root)`로 설정 후 저장
   - `Actions` 탭 → `Daily Real Estate Data Update` → `Run workflow` 클릭으로 최초 1회 즉시 수집 실행
   - 배포 주소(`https://내아이디.github.io/저장소이름/`)를 아내분께 카카오톡으로 공유!
