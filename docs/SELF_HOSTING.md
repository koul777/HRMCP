# HRMCP 직접 운영하기

[README로 돌아가기](../README.md)

> 운영 원칙(2026-09-11): production DB/API 갱신, 온톨로지 재구축, 경량
> 패키지 생성, Vercel 반영, 기준본 승격은 Windows NCS Data Builder
> (`run_ncs_builder.bat`) 한 경로로만 수행합니다. GitHub Actions는 CI
> 검증만 수행하며, 별도 snapshot refresh/deploy workflow와 self-hosted
> runner는 운영하지 않습니다. 자격/NCS006 수집만 기존 운영자 승인·재시도
> 가드를 따르는 별도 예외이며 자동 Builder 단계가 아닙니다.

---

### NCS DB 업데이트 빌더 사용하기

이 빌더는 정기적으로 새로 제공되는 NCS 정보망 Excel을 기존 데이터와 비교해 **추가·삭제·변경된 능력단위를 반영하고, 관련 온톨로지와 배포용 경량 DB를 다시 구성하는 Windows 관리 도구**입니다. 온톨로지 편집만을 위한 도구가 아니므로 표시 이름을 **NCS DB 업데이트 빌더**로 정리했습니다.

**실행:** 저장소의 `run_ncs_builder.bat`를 더블클릭합니다. 기존 프로젝트의 Python `.venv`와 설치된 의존성이 필요하며, 독립 설치형 EXE는 아닙니다. API 갱신에는 프로젝트에 설정된 해당 API 키가, Vercel 반영에는 Vercel CLI 로그인과 기존 MCP 프로젝트 연결 권한이 필요합니다. 키는 화면이나 보고서에 붙여 넣지 않습니다.

이 실행 파일이 production lifecycle의 유일한 운영 진입점입니다. 개별 Python
Builder/Publisher 스크립트와 Vercel CLI는 구현 구성요소이지 운영자가 우회 실행할
두 번째 경로가 아닙니다. Preview 생성과 원격 상태 조회도 Builder가 선택 버전의
검증·복구 기록 안에서 수행하며, 읽기 전용 상태 조회는 장애 진단용 비운영 작업으로만
사용합니다.

| 단계 | 사용자가 할 일 | 완료 결과 |
| --- | --- | --- |
| ① 원본 · 온톨로지 | 새 **전체** Excel을 선택하고 구조를 확인합니다. 비교 기준 DB를 확인한 뒤 전체 원본 체크 → `변경분 검토 · 온톨로지 만들기`를 누릅니다. | 추가·변경·제외·유지 건수와 검증된 후보 DB가 저장됩니다. |
| ② API 갱신 | 필요한 API를 선택하고 `선택 API 점검 · 갱신`을 누릅니다. | 선택 버전에 전체 NCS 범위의 API 근거와 연결 관계를 갱신합니다. |
| ③ 경량 DB 생성 | 자동으로 표시된 MCP 프로젝트 이름을 확인하고 `경량 DB 만들기 · 검증`을 누릅니다. | 온톨로지를 포함한 경량 DB·ZIP과 검증 결과가 저장됩니다. 아직 운영 반영 전입니다. |
| ④ Vercel 반영 | 선택 버전·대상 프로젝트·운영 URL을 확인하고 `Vercel MCP 업데이트`를 누릅니다. | 검증용 배포 → 연결 검사 → 운영 전환 → 운영 MCP 검사까지 수행합니다. |

**NCS 데이터는 그대로이고 MCP 코드만 바뀐 경우**에는 ③ 탭에서
`현재 운영 DB로 코드 배포 버전 준비`를 먼저 누릅니다. 마지막 성공 배포의
검증된 DB를 새 Builder 버전으로 로컬 복사하므로 API 재수집이나 온톨로지
재계산은 하지 않습니다. 이어서 ③·④를 실행합니다. 이 대용량 로컬 복사본은
compact snapshot 생성·검증용이며 Vercel에는 업로드되지 않습니다.

**3·4단계 폴더는 자동 입력됩니다.** 마지막 성공 배포의 연결 폴더를 먼저 확인하고, 없거나 유효하지 않으면 이 저장소의 `deploy/vercel_mcp_app/.vercel/project.json`을 확인합니다. 프로젝트 이름으로 운영 MCP URL도 채웁니다. `기존 연결 자동 찾기`로 다시 탐색할 수 있습니다. 찾지 못할 때만 `찾아보기`에서 기존 MCP 연결 폴더를 선택하세요. 저장소 루트는 별도 Vercel 프로젝트일 수 있으므로 임의 선택하지 않습니다. 현재는 기본 `https://<projectName>.vercel.app/api/mcp` 주소를 지원합니다.

**여러 번에 나누어 진행할 수 있습니다.** 각 단계는 별도 버튼으로 실행하며 다음 단계가 자동 시작되지 않습니다. 완료한 버전·실패 시도·마지막 진행 상황은 `.state/ncs-data-builder/`에 누적됩니다. 창을 다시 열면 재개 가능한 중단 작업을 우선 불러옵니다. `버전 · 실행 기록`에서 필요한 버전을 선택하고 남은 단계만 실행하세요. 예를 들어 ③까지 완료했다면 다음 실행에서 ④부터 진행할 수 있습니다. **중단한 작업 이어하기**를 누르면 API 수집은 완료한 API·대분류를 건너뛰고, 수집 완료 후에는 API를 다시 호출하지 않고 후보 DB 검증부터 재개합니다. 최종 검증은 완료한 검사와 테이블 건수를 저장해 재사용합니다. 재개 전에 원본·후보 DB 동일성을 확인합니다. 중단된 대분류의 개별 페이지, 실행 중이던 SQL 문장, Excel 변경 처리 도중, 경량 DB 생성 도중은 각각의 작업을 다시 실행합니다. 실패 시도와 미확정 실행은 완료로 계산하지 않습니다.

**진행률 읽기:** 현재 작업의 바이트·페이지·행·능력단위·완료 공정 수를 측정하며, 작업이 바뀌면 해당 작업 기준으로 퍼센트가 바뀝니다. 전체량이 확인되지 않은 작업은 작업명과 경과시간을 보여줍니다. 아래의 전체 진행률은 선택 버전의 **완료 단계 수 ÷ 4**입니다(`3/4 = 75%`). 남은 시간의 비율이 아니며, 생략한 단계는 완료로 계산하지 않습니다.

**업데이트 범위:** 이전 Excel·DB를 보존하고 별도 후보를 만듭니다. 원천의 변경 능력단위만 갱신하되 과업 유사도·훈련 연결 등 공통 관계는 정합성을 위해 전체 재계산하고, 경량 DB도 전체 스냅샷으로 재생성합니다. 일부 시트만 업로드하면 누락된 단위를 제외 대상으로 판단하므로 반드시 전체 파일을 사용하세요. 성공한 운영 배포 버전이 다음 비교 기준이며, 기존 `data/processed/ncs.db` 파일 자체를 덮어쓰는 방식은 아닙니다.

오류가 나면 `선택 버전 보고서 열기`와 실패 버전의 `build.json`·`api-refresh.json`·`release.json`을 확인합니다. `failed_no_reconcile`은 실패한 API 결과가 배포용으로 반영되지 않았다는 뜻입니다. 진행 중인 기존 Builder는 작업 종료 후 다시 열어야 이번 UI 변경을 사용할 수 있습니다. 자세한 보관·복구·API 수집 제한은 [빌더 운영 가이드](NCS_DATA_BUILDER.md)를 참고하세요.

---

## 🖥️ 셀프 호스팅 / 배포 (관리자용)

### 로컬 실행 (읽기 전용 기본값)

로컬 런처는 기본적으로 읽기 전용 SQLite 서빙으로 동작하며 운영자 MCP 도구를 감춥니다.

```powershell
.\run_ncs_mcp_http.cmd     # 로컬 HTTP MCP 서버
.\run_ncs_institutional_chat.cmd   # 기관 챗봇 참고 UI/API
```

- 로컬 HTTP: `http://127.0.0.1:8766/mcp` / health `http://127.0.0.1:8766/health`
- 참고 챗 UI: `http://127.0.0.1:8780/`

기본적으로 루프백 외 바인딩은 거부됩니다. 강화된 컨테이너 예시는
`deploy/compose.internal.yml`에 있으며, 신원·TLS·사용자 권한은 기관 게이트웨이
(`docs/INSTITUTIONAL_CHATBOT_SELF_HOST_GUIDE.md`)에서 처리해야 합니다.

### Vercel 배포 (Streamable HTTP)

ChatGPT 연결은 주소 한 줄(`/api/mcp`)만 넣으면 됩니다. 전체 배포 가이드는
`docs/README_VERCEL_HTTPS.md`를 참고하세요.

- 기준 입력은 운영자가 준비한 단일 canonical DB `data/processed/ncs.db`
  (12,680,593,408 bytes)입니다. Publisher가 이를 stage·verify한 뒤 compact SQLite
  (478,756,864 bytes)와 `api/ncs_ontology_compact.zip`(128,894,654 bytes), manifest
  쌍을 원자적으로 publish합니다. 실패하면 기존 쌍을 rollback합니다.
- `deploy/vercel_mcp_app/vercel.json`은 함수 진입점(`api/index.py`)과 ZIP/manifest
  포함 규칙을 정의합니다. 측정된 production function file mapping은 178,567,716 bytes,
  1,848개 파일이며 500,000,000 bytes 상한 검사를 통과했습니다.
- `api/mcp.py`는 시작 시 ZIP과 manifest를 검증한 뒤 `/tmp/ncs_ontology_compact.db`에
  DB를 materialize하여 read-only로 엽니다. 요청 시 NCS API를 수집하거나 AI 모델을
  호출하지 않습니다. `NCS_DB_URL`은 표준 배포 의존성이 아닙니다.
- 현재 production MCP URL은 `https://ncs-mcp-bridge-mini2.vercel.app/api/mcp`입니다. 배포별
  식별자와 서버 빌드 식별자는 릴리스마다 달라지므로 원격 `initialize` 및 배포 검증 보고서에서 확인합니다.

Vercel 런타임 설정은 `deploy/vercel_mcp_app/vercel.json`에 포함되어 있습니다.

```text
NCS_MCP_READ_ONLY=1
NCS_MCP_ENABLE_OPERATOR_TOOLS=0
NCS_MCP_DISABLE_DNS_REBINDING_PROTECTION=1
NCS_MCP_STREAMABLE_HTTP_PATH=/mcp
NCS_MCP_MAX_CONCURRENT_RECOMMENDATIONS=2
NCS_MCP_READINESS_EXTRA_TABLES=ontology_concepts,...,ncs_unit_standard_training
```

production 반영은 아래 단일 진입점에서 선택 버전의 ① 원본·온톨로지 → ② API
갱신 → ③ 경량 DB 생성·검증 → ④ Vercel 반영을 순서대로 수행합니다.

```powershell
.\run_ncs_builder.bat
```

새 원천 DB도 Builder에서 전체 Excel과 비교 기준 DB를 선택해 별도 후보로 만듭니다.
검증된 후보의 source identity, compact ZIP/manifest, preview MCP, production MCP가 모두
일치할 때만 기준본을 승격합니다. Publisher와 low-level snapshot 스크립트는 이 단계의
내부 구현이며 별도 운영 명령으로 실행하지 않습니다. 자격/NCS006 API는 Builder 자동
갱신에 포함하지 않고 기존 retry-hygiene, coverage-plan, checkpoint, operator-ready
조건을 만족한 경우에만 별도 운영자 절차로 다룹니다.

### API 키 발급

NCS API 키는 이 저장소 외부에서 발급합니다. 공공데이터포털(HRDK/NCS API 호스팅)에서 필요한
서비스에 접근을 신청하고, 발급된 서비스 키를 로컬 `.env`에 넣습니다.

- `NCS_SERVICE_KEY` — NCS 참조 API 키
- `NCS_TRAINING_COURSE_SERVICE_KEY` — NCS 교육과정 API 키
- `NCS_QUALIFICATION_SERVICE_KEY` — NCS 단위 자격항목 API 키
- `NCS_JOB_BASE_SERVICE_KEY` — NCS 직무기초능력 API 키

> `.env`는 커밋하지 마세요. 실제 키를 보고서·로그·이슈·스크린샷에 붙여넣지 마세요.
