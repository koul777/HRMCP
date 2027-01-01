# HRMCP — NCS 기반 HR 실무용 MCP

HRMCP는 ChatGPT·Claude에서 **국가직무능력표준(NCS)을 조회해 직무기술서, 면접 질문, 교육훈련 계획을 작성**할 수 있도록 돕는 MCP 서버입니다. 직무별 수행준거와 지식·기술·태도(KSA), 훈련과정을 연결해 초안의 근거를 확인할 수 있습니다.

[연결 방법](#-hrmcp-연결-방법) · [실무 예시](#-hrmcp-사용-방법) · [검색 성능](#검색-성능) · [로컬 실행](#로컬에서-실행하기) · [DB 업데이트](#ncs-db-업데이트-빌더-사용하기) · [변경 이력](#변경-이력)

**공개 테스트 서버**를 연결하려면 다음 주소를 복사하세요. HRMCP 인증이나 로컬 설치가 필요 없습니다.

```text
https://ncs-mcp-bridge-mini2.vercel.app/api/mcp
```

> 공개 서버에는 지원자 개인정보, 평가 기록, 기관 내부자료를 보내지 마세요. 직무와 과업을 공개 가능한 표현으로 바꿔 질문하세요.

<p align="center">
  <img src="docs/hrmcp_promo.gif" alt="HRMCP에서 NCS 직무 근거를 찾아 직무기술서와 면접 질문을 만드는 과정" width="760">
</p>

[소개 영상 내려받기(MP4)](docs/hrmcp_promo.mp4) · [HR 업무별 활용 그림](docs/images/hrmcp_readme_overview.png)

## 🔌 HRMCP 연결 방법

| 설정 | 입력값 |
| --- | --- |
| 이름 | `HRMCP` |
| 연결 방식 | 원격 MCP 서버 URL · Streamable HTTP |
| 서버 URL | `https://ncs-mcp-bridge-mini2.vercel.app/api/mcp` |
| 인증 | 없음 · No authentication / No sign-in |

**ChatGPT 웹**에서 플러그인 메뉴의 **+ → 사용자 지정 MCP 서버 추가**를 선택합니다. 위 표대로 입력하고 안내 사항과 도구 권한을 확인한 뒤 플러그인을 만듭니다. 새 대화에서 `@`를 입력해 HRMCP를 선택하세요. [OpenAI 연결 안내](https://developers.openai.com/api/docs/guides/custom-mcp-server)

**Claude**에서 커넥터 목록의 **추가 → 커스텀 커넥터 추가**를 선택합니다. 서버 URL을 입력하고 이름과 로그인 방식을 확인한 뒤 연결합니다. 조직 계정에서는 관리자가 먼저 커넥터를 등록해야 할 수 있습니다. [Claude 연결 안내](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)

<details>
<summary>ChatGPT와 Claude의 설정 화면 예시 보기</summary>

메뉴와 명칭은 계정 권한과 버전에 따라 달라집니다. 이전 ChatGPT 화면의 `rmcp`는 예시 이름입니다.

**ChatGPT** · [플러그인 메뉴](docs/images/setup/1.jpg) → [추가 버튼](docs/images/setup/1_1.jpg) → 서버 URL과 인증 입력 → [안내 확인](docs/images/setup/1_3.jpg) → [연결](docs/images/setup/1_4.jpg)

![ChatGPT에서 원격 MCP 이름과 서버 URL, 인증 방식을 입력하는 화면](docs/images/setup/1_2.jpg)

이전 화면에서 개발자 모드가 필요한 경우 [프로필](docs/images/setup/0_1.jpg) → [설정](docs/images/setup/0_2.jpg) → [플러그인](docs/images/setup/0_3.jpg) → [개발자 모드](docs/images/setup/0_4.jpg) → [활성화](docs/images/setup/0_5.jpg) 순서로 표시됐습니다.

**Claude** · [프로필](docs/images/setup/claude_hrmcp_setup_01_profile.png) → [설정](docs/images/setup/claude_hrmcp_setup_02_settings.png) → [사용자 지정](docs/images/setup/claude_hrmcp_setup_03_customize.png) → [커넥터 추가](docs/images/setup/claude_hrmcp_setup_04_connectors.png) → [연결 확인](docs/images/setup/claude_hrmcp_use_01_connected.png)

![Claude에서 HRMCP의 서버 URL을 입력하는 화면](docs/images/setup/claude_hrmcp_setup_05_add_custom_connector.png)

</details>

**첫 질문**으로 다음 문장을 보내 보세요.

```text
HRMCP로 인사기획 능력단위를 찾아줘. 능력단위 코드와 요소 이름을 먼저 보여주고,
요소 하나를 골라 수행준거와 필요한 지식·기술·태도를 구분해 줘.
```

연결 후에는 답변에 **능력단위 코드와 실제 수행준거**가 있는지 확인하세요. 아래 예시는 맥에서 확인한 전체 DB의 `인사기획` 항목을 사용합니다.

연결이 안 되면 URL 끝의 `/api/mcp`와 대화에서 선택한 도구를 먼저 확인하세요. 브라우저로는 [서비스 상태](https://ncs-mcp-bridge-mini2.vercel.app/api/health)와 [DB 준비 상태](https://ncs-mcp-bridge-mini2.vercel.app/api/ready)를 확인할 수 있습니다. 두 주소는 진단용입니다.

## 💬 HRMCP 사용 방법

### 인력 수요 예측을 면접 질문으로 바꾸기

예를 들어 인사기획 담당자의 면접을 준비한다면, HRMCP에서 조회한 근거와 면접 설계자가 만든 질문을 나란히 놓고 검토할 수 있습니다.

| 구분 | 예시 |
| --- | --- |
| NCS에서 조회한 과업 | 인사기획(`0202020101_23v3`) → 인력운영계획 수립하기 |
| 수행준거 요약 | 인사전략을 바탕으로 필요한 인력 규모를 예측한다. |
| 행동면접 질문 초안 | 사업계획이 바뀌어 필요한 인원을 다시 산정했던 경험을 말씀해 주세요. 어떤 자료를 사용했나요? |
| 추가 질문 초안 | 예상 인원과 실제 필요 인원이 달랐다면, 그 차이를 다음 계획에 어떻게 반영했나요? |

### 업무별 요청 예시

질문에 **수행할 과업**과 **결과물에 남길 근거**를 함께 적어 보세요.

| 업무 | 그대로 써 볼 요청 |
| --- | --- |
| 직무기술서 | 인사기획 중 인력운영계획 수립 업무를 과업, 산출물, 수행준거로 정리해 줘. NCS 원문과 작성한 초안을 분리해 줘. |
| 구조화 면접 | 인력채용 수행준거를 바탕으로 행동면접 질문 3개를 만들어 줘. 질문마다 추가 질문과 관찰할 행동, 근거 코드를 붙여 줘. |
| 교육훈련 계획 수립 | 직원 교육훈련 계획을 세울 때 필요한 KSA를 찾고, 관련 훈련과정의 목표·수준·시간·실습 방법을 비교해 줘. 확인되지 않은 항목은 비워 둬. |
| 경력개발·배치 | 노무관리와 인사기획을 각각 조회해 공통 KSA와 인사기획에서 추가로 요구하는 KSA를 나눠 줘. |
| 신직무 설계 | HR Analytics 역할을 인사기획, 통계조사, 데이터 분석 과업으로 나눠 봐. NCS에서 찾은 근거와 우리 조직이 정할 항목을 구분해 줘. |

[ChatGPT에서 도구 선택](docs/images/setup/1_5.jpg) · [행동면접 질문 결과](docs/images/setup/1_6.jpg) · [Claude 직무기술서 문서 예시](docs/images/setup/claude_hrmcp_use_02_job_description.png) · [신직무 설계 예시](docs/images/hrmcp_new_job_ontology.png)

### 결과를 검토하는 순서

1. **직무 범위**를 확인합니다. 같은 이름이 여러 분류에 걸치면 대분류나 세분류, 능력단위 코드를 지정합니다.
2. **원천 근거**를 따라갑니다. 능력단위 → 능력단위요소 → 수행준거 → KSA 순서로 확인하고, AI가 덧붙인 질문이나 평가 기준은 따로 검토합니다.
3. **교육과정**을 비교합니다. 과정명과 함께 목표 문구, 과업과의 직접 연결, 수준, 시간, 방법, 시설을 봅니다. `required`는 필수 여부를 검토할 후보입니다.

두 직무의 KSA 차이는 학습 계획을 세울 때 참고할 정보입니다. 개인의 역량 보유 여부는 별도 근거가 필요합니다. 채용·배치·평가와 교육 이수 요건은 담당자가 확인해야 합니다.

## 검색 성능

**2027년 1월 1일 맥 스튜디오에서 측정한 로컬 검색 결과입니다.** 공개 Vercel 서버에는 이번 변경을 배포하지 않았습니다. 아래 시간에는 네트워크 왕복과 서버 기동 시간이 포함되지 않습니다.

| 같은 DB에서 비교한 두 구현 | 기준 p95 | 개선 후 p95 | 단축률 |
| --- | ---: | ---: | ---: |
| 추가 색인과 실무 표현이 없는 기존 DB | 148.27 ms | 75.48 ms | 49.09% |
| 능력단위와 과업·KSA 색인을 추가한 사본 | 141.05 ms | 21.76 ms | 84.57% |
| 실무 표현과 검색 색인을 모두 넣은 사본 | 61.74 ms | 39.24 ms | 36.45% |

p95는 호출의 95%가 이 시간 안에 끝났다는 뜻입니다. 질의 140개를 예열 후 구현마다 14회씩 실행했습니다. 각 행에서 두 구현의 응답은 감사 시각을 제외하고 같았습니다. 마지막 행은 실무 표현의 순위 규칙을 이미 반영한 코드가 기준이므로 **같은 행 안에서** 비교하세요.

### 정답이 상위에 나오는 빈도

기존 코드는 실무 표현 없이, 개선 코드는 실무 표현 107,356개를 추가한 사본으로 평가했습니다. 두 구성의 원천 DB는 동일합니다. 실무 표현은 현업 용어로 능력단위를 찾도록 돕는 기계 생성 검색어입니다. KSA 정의나 교육 추천의 직접 근거로 쓰지 않습니다.

| 개발용 질의 | 기존 1위 | 개선 후 1위 | 기존 3위 안 | 개선 후 3위 안 |
| --- | ---: | ---: | ---: | ---: |
| 일반 질의 90건 | 77/90 | 79/90 | 88/90 | 89/90 |
| 긴 문장 50건 | 21/50 | 26/50 | 29/50 | **33/50** |

- **공식 명칭·코드**를 전수 조회해 검색 대상 명칭 12,998개와 코드 13,282개 모두 1위 적중을 확인했습니다. 비활성 분류에만 속한 명칭 136개와 코드 153개는 이 집계에서 제외했습니다.
- **기존 검증셋 v2**는 40건 중 39건이 1위, 40건 모두 3위 안에 들었습니다. 과거에 일부 사례가 노출됐고 개발용 질의도 반복 측정했으므로 새 사용자 질의의 적중률은 별도로 검증해야 합니다.
- **직무 전환 추천**은 기존 시나리오 100건에서 상위 3개씩 총 300칸을 기준으로 평가했습니다. 훈련목표에 관련 개념이 명시된 추천은 15건에서 17건으로 늘었습니다. 시나리오별로 중복을 뺀 부족 KSA 수의 합은 3,364→3,359개로 줄었습니다. 직접 근거와 역량 범위를 함께 점검해야 합니다.

[측정 조건·신뢰구간·재현 명령](docs/SEARCH_PERFORMANCE_20270101.md) · [30라운드 변경 기록](docs/ACCURACY_ROUNDS_20261220.md) · [검색 평가 기준](docs/SEARCH_ACCURACY.md)

## 공개 MCP 도구

기본 설정은 아래 **읽기 전용 도구 7개**를 제공합니다. 제품 이름은 `HRMCP`, Python 패키지는 `ncs_mcp`입니다. 직접 연동할 때는 `ncs_discover_tools`가 반환하는 `query_route`로 필요한 입력과 호출 순서를 먼저 확인하세요.

| 도구 | 하는 일 |
| --- | --- |
| `ncs_discover_tools` | 자연어 요청에 맞는 도구, 직무 범위, 추가로 필요한 입력 확인 |
| `ncs_search` | 분류·능력단위·요소·수행준거·KSA 검색 |
| `ncs_unit_detail` | 능력단위 코드로 요소, 수행준거, KSA와 선택한 추가 근거 조회 |
| `ncs_training` | 훈련과정 검색 또는 과정 ID로 상세 근거 조회 |
| `recommend_training_for_task` | 과업과 KSA를 바탕으로 훈련과정 추천 |
| `ncs_analysis` | 경력개발경로, 자격, 직업기초능력, 온톨로지 관계 분석 |
| `ncs_execute_tool` | 허용 목록에 있는 읽기 전용 사용자 도구 실행 |

예를 들어 `ncs_search`에 `{"query":"인사기획","scope":"unit","limit":3}`을 전달하고, 결과의 능력단위 코드를 `ncs_unit_detail`의 `unit_code`에 넣습니다. 응답에 `next_offset` 값이 있으면 다음 검색의 `offset`으로 사용합니다.

전환 추천과 교육경로 설계 전용 도구인 `recommend_training_transition`, `plan_ncs_education_path`는 고급 설정에서 제공됩니다. 클라이언트에서 실제로 보이는 도구는 연결한 서버의 `tools/list`로 확인하세요. [기본 도구 명세](mcp/ncs-tool-contract.json)

## 로컬에서 실행하기

Git 저장소에는 전체 운영 DB, 생성된 실무 표현 파일, 배포용 ZIP이 없습니다. 아래 절차는 **테스트용 능력단위 한 건**을 넣은 임시 SQLite DB로 연결과 도구 호출을 확인합니다. NCS API 키를 발급받을 필요가 없습니다.

### 1. 새 체크아웃에서 설치

Python 3.11 이상이 필요합니다. 맥에서는 Python 3.13으로 확인했습니다. [uv](https://docs.astral.sh/uv/)를 쓰는 경우 저장소 루트에서 다음 명령으로 `uv.lock`의 버전을 설치하세요. 이미 설정한 작업 환경이 있으면 이 단계를 건너뜁니다.

```sh
uv sync --frozen --python 3.13 --extra dev
```

uv 없이 설치하려면 Python으로 `.venv`를 만들고 활성화한 다음 `python -m pip install -e ".[dev]"`를 실행하세요. uv로 설치한 뒤 패키지 설치 테스트까지 실행하려면 가상환경에서 `python -m ensurepip`로 pip를 준비하세요.

### 2. 샘플 DB를 만들고 서버 시작

`smoke_data`는 지정한 파일을 갱신할 수 있습니다. 아래 예시처럼 새 임시 폴더를 사용하세요. 예시 포트 `28766`이 이미 사용 중이면 서버와 클라이언트 양쪽에 같은 빈 포트를 지정하세요. 이미 준비한 전체 DB로 실행할 때는 `NCS_DB_PATH`에 해당 파일의 절대 경로를 지정하고 **샘플 생성 줄을 생략**합니다.

**macOS · Linux**

```bash
demo=$(mktemp -d) || exit 1
export NCS_DB_PATH="$demo/ncs.db"
export NCS_MCP_READ_ONLY=1
export NCS_MCP_ENABLE_OPERATOR_TOOLS=0
export NCS_MCP_ENABLE_ADVANCED_TOOLS=0
.venv/bin/python -m ncs_mcp.smoke_data --out "$NCS_DB_PATH"
.venv/bin/python -m ncs_mcp.server --transport streamable-http --host 127.0.0.1 --port 28766
```

**Windows PowerShell**

```powershell
$demo = Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$env:NCS_DB_PATH = Join-Path $demo 'ncs.db'
$env:NCS_MCP_PORT = '28766'
$env:NCS_MCP_HOST = '127.0.0.1'
$env:NCS_MCP_READ_ONLY = '1'
$env:NCS_MCP_ENABLE_OPERATOR_TOOLS = '0'
$env:NCS_MCP_ENABLE_ADVANCED_TOOLS = '0'
.\.venv\Scripts\python.exe -m ncs_mcp.smoke_data --out $env:NCS_DB_PATH
.\run_ncs_mcp_http.cmd
```

### 3. 연결 확인

- 서버를 켜 둔 채 [로컬 준비 상태](http://127.0.0.1:28766/ready)를 엽니다. 샘플에서는 `ready`를 확인할 수 있습니다. [상태 진단](http://127.0.0.1:28766/health)은 일부 보조 데이터가 비어 `degraded`로 표시될 수 있습니다.
- 로컬 MCP 클라이언트에 `http://127.0.0.1:28766/mcp`를 등록하고 `ncs_unit_detail`에 `{"unit_code":"0202020101_23v3"}`를 전달합니다. 샘플의 이름은 `HR planning`입니다. 실제 한글 검색이나 추천 품질 검증에는 전체 DB가 필요합니다.
- 실행 터미널에서 `Ctrl+C`로 종료합니다. stdio를 사용하는 클라이언트에는 같은 환경 변수와 가상환경의 Python으로 `-m ncs_mcp.server`를 지정합니다.

<details>
<summary>서버 URL을 JSON으로 등록하는 클라이언트 예시</summary>

`mcpServers`와 `url` 필드를 지원하는 클라이언트에서 사용할 수 있습니다. 공개 서버를 쓰려면 `url`을 [공개 서버 주소](#-hrmcp-연결-방법)로 바꾸세요.

```json
{
  "mcpServers": {
    "hrmcp": { "url": "http://127.0.0.1:28766/mcp" }
  }
}
```

</details>

## 데이터와 추천 근거

HRMCP는 **NCS 중심**으로 데이터를 구성합니다. 원천 KSA(`ksa_items.ksa_text_raw`)를 보존하고, 같은 수행준거에 필요한 지식·기술·태도와 관련 훈련목표를 별도 테이블에 연결합니다. SQF와 학습모듈은 과거 자료를 확인하는 용도로 남아 있습니다.

| 근거 | 2027-01-01에 확인한 맥 전체 사본 | 활용 |
| --- | ---: | --- |
| 능력단위 | 13,435개 | 직무와 업무 범위 확인 |
| 능력단위요소 | 47,620개 | 업무를 세부 과업으로 분해 |
| 수행준거 | 196,658개 | 면접 질문과 행동 기준의 원문 확인 |
| 원천 KSA | 574,279건 | 과업에 필요한 지식·기술·태도 조회 |
| 온톨로지 개념 | 533,909개 | 직무 간 공통·추가 역량 탐색 |
| 훈련과정 | 11,944개 | 훈련목표·수준·시간·방법·시설 비교 |

위 수치는 Builder 버전 `20261224_203043_46aa4a60`에서 만든 전체 사본 기준입니다. 경량 배포본의 수록 범위와 갱신 시점은 다를 수 있습니다.

**검토가 남은 부분**도 있습니다. 자격 수집 확인율은 78.12%입니다. 검색 결과가 비어도 관련 자격이 없다고 단정할 수 없습니다. 기존 검토 상태 789건은 승인 근거가 담긴 기록과 연결되지 않았습니다. 정형 문구로 채운 개념 정의와 검토용 초안은 사람이 확정한 정의로 취급하지 않습니다.

[온톨로지 활용 그림](docs/images/hrmcp_ontology_hr_value.jpg) · [데이터 구조와 원문 보존 원칙](ARCHITECTURE.md) · [학습 프로필 설계와 정보 공유 원칙](docs/LEARNING_ORIENTED_SKILL_PROFILE.md)

## 데이터 갱신과 운영

### NCS DB 업데이트 빌더 사용하기

**NCS DB 업데이트 빌더**에서 원본 비교부터 운영 반영까지 진행합니다. 이 빌더는 production lifecycle의 유일한 운영 진입점입니다. Windows에서 `run_ncs_builder.bat`를 실행합니다. 맥에서는 저장소 루트에서 `bash run_ncs_builder.command`로 같은 빌더를 열 수 있습니다. 두 실행 파일은 프로젝트의 `.venv`를 사용합니다.

| 단계 | 할 일 | 확인할 결과 |
| --- | --- | --- |
| ① 원본·온톨로지 | NCS 정보망 Excel **전체 파일**과 비교 기준 DB를 선택하고 변경분을 검토합니다. | 원본이 보존되고 새 후보 DB에 추가·변경·제외·유지 건수가 기록됩니다. |
| ② API 갱신 | 필요한 훈련과정·직업기초능력 API를 선택해 전체 대분류를 갱신합니다. | 응답 누락, 원천 KSA와 검토 상태의 보존 여부를 확인합니다. |
| ③ 경량 DB 생성 | 기존 MCP 프로젝트 연결 폴더를 확인하고 경량 DB를 만들어 검증합니다. | SQLite, ZIP, manifest의 일치와 용량을 확인합니다. |
| ④ Vercel 반영 | 배포 대상과 운영 URL을 확인하고 승인된 버전을 반영합니다. | 임시 배포와 운영 전환 후 MCP 응답 및 빌드 식별자를 확인합니다. |

- **코드만 바뀐 경우** ③에서 `현재 운영 DB로 코드 배포 버전 준비`를 선택합니다. 마지막으로 검증된 DB를 복사해 ③·④를 진행할 수 있습니다.
- **중단 후 재개**하려면 `버전 · 실행 기록`에서 작업 버전을 선택합니다. 버전과 실행 기록은 `.state/ncs-data-builder/`에 남습니다. 일부 시트만 담은 Excel은 누락 단위가 제외될 수 있으므로 사용하지 마세요.
- **맥 자동 갱신**은 별도로 설정한 환경에서 변경분으로 Builder 후보를 만들고 정확도 점수표를 작성합니다. 운영 배포와 자격/NCS006 수집은 자동으로 실행하지 않습니다. 자격 수집은 체크포인트·재시도 제한·수집 준비 상태를 확인하는 별도 절차를 따릅니다.
- **실무 표현과 검색 색인**은 [검색용 사본 준비 절차](docs/NCS_DATA_BUILDER.md#맥에서-검색용-사본-준비하기)를 따릅니다. 기계 생성 표현 파일이 없으면 원천 데이터만으로 색인을 만들 수 있습니다.

<details>
<summary>수집용 API 설정과 배포 구조</summary>

데이터 수집이 필요한 운영자는 공공데이터포털에서 해당 서비스의 사용 권한을 확인합니다. 서비스 키는 로컬 `.env`에 보관하고 커밋·로그·이슈에 포함하지 마세요.

| 서비스 | 환경 변수 |
| --- | --- |
| NCS 기준정보 | `NCS_SERVICE_KEY` |
| 훈련과정 | `NCS_TRAINING_COURSE_SERVICE_KEY` |
| 능력단위별 자격 | `NCS_QUALIFICATION_SERVICE_KEY` |
| 직업기초능력 | `NCS_JOB_BASE_SERVICE_KEY` |

GitHub Actions는 코드를 검사합니다. Vercel 릴리스에서는 별도로 검증한 경량 SQLite snapshot을 포함하고, 런타임이 이를 임시 경로에 풀어(materialize) 읽기 전용으로 엽니다. 공개 요청을 처리할 때 NCS API를 다시 수집하지 않습니다.

기관용 참고 UI는 Windows에서 `run_ncs_institutional_chat.cmd`로 실행합니다. 기본 주소는 `http://127.0.0.1:8780/`입니다. 기관망에 공개하기 전에는 별도의 인증과 권한 관리가 필요합니다. Neo4j Gold는 관계 탐색과 의미 검색을 위한 선택 기능입니다.

</details>

[Builder 운영·복구 안내](docs/NCS_DATA_BUILDER.md) · [Vercel 구성](docs/README_VERCEL_HTTPS.md) · [릴리스 체크리스트](docs/MCP_RELEASE_CHECKLIST.md) · [기관용 챗봇](docs/INSTITUTIONAL_CHATBOT_SELF_HOST_GUIDE.md) · [Neo4j Gold](docs/NEO4J_GOLD_LPG.md)

## 변경 이력

| 날짜 | 주요 변경과 관련 문서 |
| --- | --- |
| 2027-01-01 | [검색 속도·공식 명칭 조회·긴 문장 검색 개선, 추천 동점 정렬과 24개 대분류 진단](docs/SEARCH_PERFORMANCE_20270101.md) |
| 2026-12-20 | [Builder 자동 갱신과 16개 지표 점수표](docs/NCS_DATA_BUILDER.md), [정확도 개선 라운드 시작](docs/ACCURACY_ROUNDS_20261220.md) |
| 2026-10-23 | [전환 추천 속도 개선과 KPI 측정](docs/KPI_LOOP_20261023.md) |
| 2026-10-13 | [테스트 산출물 격리와 추천 근거 요약 개선](docs/URGENT_FIXES_20261013.md) |
| 2026-10-05 | [검색 범위와 교육 추천의 근거 검증](docs/ACCURACY_UPDATE_20261005.md) |

[2026년 10월까지의 상세 업데이트와 당시 배포 측정값](https://github.com/koul777/HRMCP/blob/0e3b4590618cfa1564519d8b3e02305bcf1d692b/README.md#변경-이력)

## 📄 코드 라이선스·데이터 출처·면책

저장소에서 작성한 코드와 문서에는 [MIT License](LICENSE)가 적용됩니다. 재배포 시 저작권 고지와 허가문을 보존하고 [NOTICE](NOTICE)와 [데이터 출처·이용조건 고지](DATA_SOURCE_NOTICE.md)를 확인하세요.

| 원천 | 사용하는 정보 |
| --- | --- |
| NCS 정보망 Excel DB | 직무 분류, 능력단위, 요소, 수행준거, KSA 원문 |
| [NCS 기준정보 API](https://www.data.go.kr/data/15128213/openapi.do) | 직무·능력단위 정의와 요소 확인 |
| [훈련과정 API](https://www.data.go.kr/data/15086447/openapi.do) | 훈련목표·시간·시설·방법 |
| [능력단위별 자격 API](https://www.data.go.kr/data/15074404/openapi.do) | 관련 자격 종목 |
| [직업기초능력 API](https://www.data.go.kr/data/15086440/openapi.do) | 직무에 공통으로 필요한 기초역량 |
| NCS 경력개발경로 CSV | 직무 간 이동과 성장 경로 |

한국산업인력공단 등 원 권리자가 제공한 데이터와 API 응답, 이를 가공한 DB·색인·snapshot에는 원천별 이용조건이 적용됩니다. API 레코드의 허락 범위를 별도 Excel·CSV·PDF에 그대로 적용할 수 없습니다. 외부 코드·모델·이미지·영상도 파일별 조건을 확인하세요. [3d-force-graph 고지](scripts/vendor/3d-force-graph-LICENSE.txt)

HRMCP의 답변은 업무 설계를 돕는 참고 자료입니다. 공식 자격 인정이나 채용 적격성, 법적 요건을 판정하지 않습니다.
