# NCS DB 업데이트 빌더

## Gold/Neo4j 및 사내 직무 연결

선택형 `Gold · Neo4j` 탭은 검증된 SQLite 버전에서 서빙용 NDJSON을
준비하고, dry-run 검증 후 명시적 확인이 있을 때만 Neo4j에 Upsert한다.
`scripts/map_internal_roles.py`가 만든 후보 매핑 JSON을 선택하면 사내 직무
노드와 후보 `ALIGNED_TO` 관계가 같은 Gold 스트림에 포함된다. 개인/직원
필드와 사람 승인 상태는 거부되며, 입력 패킷은 canonical SHA-256과 건수로
`gold/gold-build.json`에 추적된다.

임베딩은 본문 그래프와 분리된 텍스트 비포함 패치로 생성한다. 같은 탭에서
기본 20건 smoke 또는 계획된 전체 배치를 만들고, dry-run 검증 후 명시적
확인이 있을 때만 그래프 대조가 끝난 동일 Builder 버전에 적용한다. CLI
`scripts/export_gold_embeddings.py`와 `scripts/load_gold_embeddings_neo4j.py`도
동일 계약을 사용한다.

정기적으로 갱신되는 NCS 원본의 추가·삭제·변경을 비교하고 관련 온톨로지·경량 DB·MCP까지 갱신하는 도구다. 온톨로지 편집기에 한정되지 않는다. 처음 사용하는 경우 [README의 단계별 안내](../README.md#ncs-db-업데이트-빌더-사용하기)를 먼저 읽는다.

`run_ncs_builder.bat`를 더블클릭한다. 프로젝트의 `.venv`와 기존 API 키, Vercel CLI 로그인을 사용한다.
독립 실행 EXE가 아니라 이 저장소 환경에서 실행하는 Windows 데스크톱 프로그램이다.

## 사용 흐름

1. **원본 · 변경분**: 새 NCS 정보망 Excel 전체 파일과 비교 기준 `ncs.db`를 선택한다. 처음에는 현재 로컬 원본 DB를 기준으로 한다.
2. **변경분 검토 · 온톨로지 만들기**: 전체 Excel의 내용을 비교한 뒤 추가·변경·제외된 능력단위만 정규화한다. 원본·이전 DB를 보존하고 별도 버전에 결과를 만든다.
3. **API 갱신**: 훈련과정·직업기초능력 API를 전체 NCS 대분류에 대해 수집하고 응답 완결성, 원문 KSA 보존, 검토 상태 보존을 검사한다. ① 완료 후 자동 시작하지 않으며 ② 버튼을 눌러 별도로 실행한다.
4. **③ 경량 DB 생성**: 연결 프로젝트 폴더를 확인하고 경량 DB를 만든다. 온톨로지를 포함한 DB와 ZIP·manifest를 검증한다. 자동 배포하지 않는다.
5. **④ Vercel 반영**: 별도 탭의 업데이트 버튼에서 대상 프로젝트와 운영 URL을 확인하면 임시 배포, MCP 및 빌드 식별자 검증, 운영 전환, 운영 MCP 검증 순서로 진행한다.
6. 운영 검증까지 성공한 버전만 다음 비교 기준이 된다. 기존 로컬 `data/processed/ncs.db`는 덮어쓰지 않는다.

NCS 원천·API 데이터는 그대로이고 MCP 코드만 바뀐 배포라면 ③ 탭에서
`현재 운영 DB로 코드 배포 버전 준비`를 먼저 누른다. 이 작업은 마지막으로
검증·배포된 NCS DB를 Builder의 새 불변 버전으로 로컬 복사하며, API를 다시
수집하거나 온톨로지를 재계산하지 않는다. 이어서 같은 버전에서
`경량 DB 만들기 · 검증`을 실행한다. 대용량 로컬 복사본은 일관성 검증과
compact snapshot 생성에만 쓰이며 Vercel 업로드 대상이 아니다.

③과 ④ 화면은 선택 버전의 실제 staged ZIP member와 manifest에서 경량 DB 용량을 다시 측정한다.
`release.json.snapshot_capacity`에는 DB 크기, 소프트·하드 제한, 남은 여유, 버전·빌드·원본 및
archive/manifest 식별자가 기록된다. `460,000,000 bytes`를 초과하면 경고를 표시하지만 다른 검증을
통과한 패키지는 배포할 수 있다. `480,000,000 bytes` 이상이면 Vercel 호출 전에 패키지·배포를
차단하고 실제 크기와 제한값을 보여 준다. 이 실패는 원본 후보 DB, 기존 운영 배포와 로컬 배포 포인터를
변경하지 않는다. 다른 버전이나 저장된 과거 수치만으로 현재 선택 버전의 용량 검사를 통과할 수 없다.

### 선택형 Gold · Neo4j 단계

검증된 버전을 선택하면 `Gold · Neo4j (선택)` 탭에서 별도의 서빙
프로젝션을 만들 수 있다. 이 단계는 기존 4단계 완료율이나 Vercel 배포에
포함되지 않으며 자동 시작하지 않는다.

1. **Gold 스트림 준비 · 검증**은 `gold/ncs_gold_serving_core.ndjson`을
   메모리 제한형으로 생성하고 manifest, digest, 노드 참조를 전수 검사한다.
2. **Neo4j 적재 Dry-run**은 드라이버나 네트워크 없이 같은 검사를 반복한다.
3. **Neo4j 실제 동기화 · 대조**는 확인 창과 `NCS_MCP_GOLD_*` 설정이 모두
   있을 때만 Upsert하고 노드/관계 수를 대조한다. 삭제 계획은 적용하지 않는다.
4. **임베딩 생성 · 검증**은 로컬 캐시 모델을 기본으로 사용해 Criterion,
   Element, KSAConcept 벡터 패치를 만든다. 기본 20건은 연결 확인용 스모크이며,
   데스크톱 UI에서는 단일 대용량 파일 방식의 전체 실행을 허용하지 않는다.
5. **전체 샤드 준비 · 이어하기**는 전체 대상을 고정 keyset 범위로 나눠 원문
   텍스트가 없는 원자적 NDJSON 샤드를 만든다. 이미 완료된 샤드는 digest와
   계획 결합을 확인한 뒤 건너뛰므로 중단 후 같은 버튼으로 재개할 수 있다.
6. **전체 샤드 적재 Dry-run/실제 적용**은 최종 manifest와 모든 샤드를 다시
   검사한다. 실제 적용은 같은 버전의 Gold 그래프 대조와 records digest 일치가
   필요하다. 완료 판단은 로컬 파일이 아니라 Neo4j 서버 측 샤드 영수증을
   기준으로 하며, 모든 샤드가 확인된 뒤에만 세 개의 고정 코사인 인덱스를 만든다.

증거는 버전 폴더의 `gold/gold-build.json`, `gold/gold-load.json`,
`gold/gold-load-checkpoint.json`, `gold/gold-embeddings.json`,
`gold/gold-embeddings-shards.json`, `gold/embeddings-shards/`,
`gold/gold-embedding-load.json`에 남는다. 이전 버전과 비교할 때 생성되는
tombstone은 운영자 승인 전까지 계획일 뿐이다. Gold 준비나 연결 실패는 이미
검증된 SQLite 후보의 `status=ready`를 바꾸지 않는다.

데스크톱을 열지 않는 로컬 운영에서는 아래처럼 같은 Builder 계약을 사용한다.
첫 명령은 쓰기 없는 전수 검증이며, 두 번째 명령만 고정 로컬 Neo4j 컨테이너의
자격증명을 메모리에서 읽어 실제 적용한다.

```powershell
python scripts\sync_local_gold_embedding_shards.py --version <builder-version>
python scripts\sync_local_gold_embedding_shards.py --version <builder-version> --apply
```

프로젝트 루트와 `deploy/vercel_mcp_app`에는 서로 다른 Vercel 프로젝트 연결이 있을 수 있다. 마지막 성공 배포 폴더, `deploy/vercel_mcp_app` 순서로 유효한 `.vercel/project.json`과 `vercel.json`을 찾아 폴더·운영 URL을 자동 입력한다. `기존 연결 자동 찾기`로 다시 탐색하고, 없을 때만 수동으로 선택한다. 현재 배포 기능은 선택 프로젝트의 기본 `https://<projectName>.vercel.app/api/mcp` 주소를 지원한다. 사용자 정의 도메인은 자동 검증 대상에 포함하지 않는다.

## 누적 진행과 재개

`session.json`에는 단계별 시도·성공·실패·마지막 진행 상황을 저장한다. 창을 다시 열면 재개 가능한 중단 작업을 우선 선택한다. **중단한 작업 이어하기** 또는 버전 기록의 **선택 작업 이어하기**를 누른다. 선택된 중단 버전에서 API 갱신 버튼을 눌러도 새 수집 대신 재개 경로를 사용한다. 다른 작업은 버전 기록에서 선택한다. 미완료 기록은 성공으로 간주하지 않는다.

| 중단 위치 | 이어하기 동작 |
| --- | --- |
| API 수집 | `api-checkpoint/api_checkpoint.json`에 완료가 증명된 API·대분류는 건너뛴다. 중단된 대분류만 다시 조회하며 이후 미완료 범위로 진행한다. 완료한 개별 페이지 단위의 재개는 아니다. |
| API 완료 후 결과 검증 | 저장된 `api-refresh.json`과 후보 DB를 확인하고 API 재수집 없이 검증을 재개한다. 기존 버전의 완료 보고서도 조건을 만족하면 사용할 수 있다. |
| 최종 검증 | `validation-checkpoint.json`에 온톨로지 검사·참조 무결성·각 테이블 건수를 저장한다. 후보 DB 해시가 같을 때만 완료 검사를 재사용한다. 중단된 SQL 문장 하나는 처음부터 재실행한다. |
| Excel 변경 처리 완료 후 검증 | 성공한 `delta.json`이 있으면 Excel 재처리 없이 검증을 재개한다. Excel 변경 처리 도중에는 아직 내부 재개를 지원하지 않는다. |
| 경량 패키지 검증 완료 후 배포 실패 | 기존 패키지를 다시 검사하고 배포만 재시도한다. 경량 DB 생성 자체가 중단되면 해당 생성은 다시 실행한다. |

API 재개는 동일 원본·수집 설정·작업 DB 식별자·원문 및 검토 상태를 확인한다. 원본이나 작업 DB가 바뀌었으면 무조건 이어서 쓰지 않는다. 해시·보존 확인은 다시 수행하므로 재개에도 검사 시간이 든다. API 연결 관계 계산은 재개 시 다시 확인한다. 실행 중인 프로세스가 있으면 먼저 완료 여부를 확인한다. 강제 종료로 잠금 파일이 남으면 프로세스 종료를 확인한 후에만 정리한다. Tkinter 화면과 별개 스레드에서 긴 작업을 실행한다.

## 변경분의 정확한 의미

진행률은 두 가지로 구분한다. **현재 작업 진행률**은 해시 검사 바이트, SQLite 복사 페이지, API가 알려준 페이지 수, 원천 비교 행·시트 또는 변경 능력단위 처리량을 사용한다. 작업이 바뀌면 분모와 퍼센트도 새 작업 기준으로 전환된다. 미리 전체량을 알 수 없는 SQL 계산·원격 배포 대기에서는 작업명과 경과시간을 표시한다. 남은 시간이나 전체 소요시간 비율을 추정해 표시하지 않는다.

하단 **전체 진행률**은 선택된 버전의 완료 단계 수를 4로 나눈 값이다. 1/4은 25%, 2/4는 50%다. 단계별 소요시간이 같다는 뜻은 아니다. 실패한 단계는 완료로 계산하지 않는다. 단계가 생략된 경우 전체 진행률에 완료로 추가하지 않는다. 버전 기록에서 다른 버전을 선택하면 해당 버전의 완료 근거로 표시를 갱신한다.

- 파일명·행 순서·시트 위치·수집 시각 대신 능력단위별 원천 내용으로 비교한다.
- 업로드는 **전체 원본 스냅샷**이다. 일부 시트만 담은 파일을 올리면 빠진 능력단위는 제외 대상으로 계산된다. 배포 전에 변경 건수와 `delta.json`을 확인한다.
- 바뀌지 않은 원천 레코드와 식별자를 보존한다. 변경·제외된 원문은 이전 DB와 후보 DB의 보관 테이블에 남긴다. `ksa_text_raw` 값을 UPDATE하지 않는다.
- 신규·변경 원천에 필요한 온톨로지 노드를 구성한다. 현재 과업 간 유사도·교육 연결·개념 관계 요약은 전체 관계를 재계산한다. **모든 계산과 파일 쓰기가 변경된 행에만 국한되는 완전 증분 엔진은 아니다.**
- 경량 DB는 변경분을 반영한 전체 일관 스냅샷으로 재생성한다. SQLite 파일에 바이너리 패치만 적용하는 방식은 아니다.
- 사람 검토된 관계가 변경 영향 범위에 있으면 자동 처리를 중단한다. 기존 검토를 새로운 원천에 자동 전이하거나 새 승인 상태를 쓰지 않는다.
- 이전 개념 노드는 참조·검토 기록 보존을 위해 남을 수 있다. 이름이 남아 있다는 사실을 현재 직무에 연결된 근거로 해석하지 않는다.

## 자동 갱신(맥 스튜디오, 2026-12-20부터)

`scripts/ncs_auto_update.py`는 Builder 화면을 누르지 않아도 원천 변경을 확인하고, 바뀐 것이 있으면
Builder와 같은 엔진(`DataBuilder`)으로 새 버전을 만든다. 맥에서는 `local.hrmcp.ncs-auto-update`
예약 작업이 매일 05:30에 `run`을 실행한다(설치: `ops/macos/install_ncs_auto_update.sh`).

| 확인 대상 | 방법 | 바뀌었을 때 |
|---|---|---|
| NCS 정보망 DB Excel | ncs.go.kr 일반자료실 목록에서 "NCS 정보망 DB" 최신 게시물 번호를 비교하고, 새 글이면 첨부를 받아 기존 원본과 해시를 비교 | `data/raw/ncs_info_network_db_YYYY_MM.xlsx`로 저장, ① 변경분 반영, 이어서 ② API 갱신 |
| 훈련과정 API | 전체 대분류 응답 내용 지문(약 40회 호출) | ② API 갱신 |
| 직업기초능력 API | 대분류별 건수와 첫 페이지 내용 지문(24회 호출) | ② API 갱신 |

- 새 버전은 `.state/ncs-data-builder/versions/`에만 생긴다. `data/processed/ncs.db`를 덮어쓰지 않고,
  배포하지 않으며, 자격·NCS006 API는 수집하지 않고, 검토 상태를 쓰지 않는다.
- 기준 DB는 자동 갱신이 마지막으로 만든 버전이고, 없으면 `data/processed/ncs.db`다. `--base-db`로 바꿀 수 있다.
  운영 배포 버전과 다를 수 있으니 배포 전에 Builder 이력에서 부모 버전을 확인한다.
- 마지막 버전의 DB가 없거나 해시가 맞지 않으면, 또는 `data/processed/ncs.db`가 그 사이 바뀌었으면(예: 자격 API 수집)
  `data/processed/ncs.db`로 다시 기준을 잡는다(rebase). 이때 이전 체인에 반영했던 Excel이 없거나 해시가 다르면
  버전을 만들지 않고 오류로 끝낸다(`chain_blocked`). 새 원본에 옛 Excel 변경분을 빼먹은 버전이 생기지 않게 하려는 것이다.
  그 Excel을 원래 자리에 되돌리거나 게시판에 새 DB 글이 올라오면 다음 실행에서 풀린다.
- 실행 잠금은 `.state/ncs-auto-update/run.lock`의 OS 파일 잠금(맥 `flock`, Windows `msvcrt.locking`)이다.
  실행이 끝나거나 죽으면 OS가 풀어 주므로, 남은 잠금 파일을 지울 필요가 없다.
- API 갱신 지문은 대분류 집합, 보고 건수, 실제 적재 행 수(`rows_upserted` 또는 `rows_processed`)가 모두
  탐지 결과와 맞을 때만 저장한다. 하나라도 다르거나 없으면 다음 실행이 다시 받는다.
- 확인 기록은 `.state/ncs-auto-update/state.json`, 실행 기록은 `.state/ncs-auto-update/logs/`와 `last_run.json`에 남는다.
- ncs.go.kr은 OpenSSL 3 기본 보안 수준에서 거절되는 암호군만 제공해서, 이 사이트 요청에만 `SECLEVEL=1`을 쓴다. 인증서 검증은 그대로 한다.

```bash
.venv/bin/python scripts/ncs_auto_update.py check          # 읽기 전용 확인(파일을 만들지 않음)
.venv/bin/python scripts/ncs_auto_update.py run            # 바뀐 것만 반영
.venv/bin/python scripts/ncs_auto_update.py run --force-api  # API를 강제로 다시 받기
open run_ncs_auto_update.command                           # 맥 화면의 터미널 창에서 실행
```

## 정확도 점수표

① 또는 ②로 새 버전이 생기면 Builder 창과 자동 갱신 모두 `scripts/ncs_accuracy_scorecard.py`로 그 버전 DB를
읽기 전용으로 측정한다. 결과는 `reports/accuracy/<버전>/scorecard.md`에 남고, 한 줄씩
`reports/accuracy/history.jsonl`에 쌓여 직전 값, 지금까지 최고값과 비교된다.

- 검색: 능력단위명·코드 조회, 자연어 회귀셋(40), 개발셋(90), 긴 문장 질의(50)의 1위·3위 안 적중률과 MRR.
- 추천: 교육체계 산출 계약 충족, 기대 과정과 검토 상태가 기록된 전환 표본의 상위 5개 과정 재현율(표본 작음).
- 근거 데이터: 훈련과정 능력단위 연결률, 훈련목표 직접 근거 과정 비율, 자격 수집 커버리지, KSA 개념 실질 정의율,
  전환 시나리오 검토 상태 기록률. 검토 상태의 승인 근거는 별도로 확인한다.
- 숨겨 둔 검증셋(`ncs_search_eval_nl_holdout_v2.json`)은 읽지 않는다. 릴리스 판단 때만 따로 잰다.
  개발·회귀셋은 개선에 쓰는 셋이라 오른 수치가 일반화 성능을 뜻하지 않는다.
- 측정 실패는 빌드를 실패시키지 않는다. 점수표는 사람 승인이나 릴리스 준비 완료 근거가 아니다.

```bash
.venv/bin/python scripts/ncs_accuracy_scorecard.py --db data/processed/ncs.db --label manual_YYYYMMDD
```

### 맥에서 검색용 사본 준비하기

완성된 Builder 버전을 기준으로 별도 검색 DB를 만들 수 있다. 아래 예시는 맥의 APFS와
기존 로컬 실무 표현 파일을 사용한다. 자동 갱신과 서비스의 DB 경로는 그대로 유지된다.
실무 표현은 기계 생성 검색 보조 자료이며 KSA 정의나 추천 근거로 쓰지 않는다.

먼저 Builder의 쓰기가 끝난 버전을 고른다. 실행 중인 DB나 WAL에 미반영 변경이 있는 DB를
파일 단위로 복사하면 안 된다. 예시의 기준 버전은 2027-01-01 측정에 사용한 버전이다.

```bash
set -eu
export PYTHONPATH="$PWD/src"
py=.venv/bin/python
base=.state/ncs-data-builder/versions/20261224_203043_46aa4a60/ncs.db
phrases=data/derived/unit_practitioner_phrases_qwen38_27b.jsonl
test -s "$base" && test ! -s "$base-wal" && test ! -s "$base-journal" || exit 1
mkdir -p data/derived
work=$(mktemp -d "$PWD/data/derived/search.XXXXXXXX")
db="$work/ncs.db"
cp -c "$base" "$db"

# 실무 표현 파일이 있으면 이 단계에서 함께 적재한다.
if test -s "$phrases"; then
  "$py" scripts/load_unit_search_phrases.py --db "$db" --phrases "$phrases"
else
  echo "실무 표현 없이 원천 검색 색인만 만듭니다."
fi
"$py" scripts/build_ncs_unit_search_index.py --db "$db" --with-task-evidence
"$py" scripts/ncs_accuracy_scorecard.py --db "$db" --label search_copy \
  --out-dir "$work/scorecard" --no-history
"$py" scripts/audit_ncs_source_probes.py --db "$db" --out "$work/probes.json"
printf '검증한 사본 %s\n' "$db"
```

- 실무 표현 파일과 DB는 저장소에 포함되지 않는다. 표현 파일이 없으면 원천 검색 색인의
  비용과 결과만 비교한다. 경량 DB에는 별도 경량 원본의 새 사본을 사용하고 적재 명령에
  `--compact`를 붙인다. 추천 테이블이 없는 사본은 전체 점수표를 생략하고 진단 명령에
  `--only search`를 붙인다.
- 실무 표현을 먼저 적재한 다음 능력단위와 과업·KSA 색인을 만든다. 분류나 근거가 바뀌면
  기존 색인 사용이 중단될 수 있다. 새 버전으로 사본을 다시 만들고 같은 진단을 실행한다.
- 해당 셸의 개별 검색 명령 앞에 `NCS_DB_PATH="$db" NCS_MCP_READ_ONLY=1`을 붙이면
  이 사본을 사용한다. 환경 설정을 생략하면 기존 DB 선택 규칙이 적용된다.

## API 검토 범위

자동 점검은 형식·페이지 완결성·원천 보존·연결 무결성 검사다. LLM의 의미 검토나 사람의 정의 승인과 다르다.
훈련과정·직업기초능력 수집 실패 또는 완결성 미확인은 배포 가능한 버전을 만들지 않는다. API에서 누락된 항목을 삭제 근거로 쓰지 않는다.
자격·NCS006 API는 기존 retry-hygiene, checkpoint, operator-ready 조건이 필요하여 이 UI의 자동 수집에 포함하지 않는다. 기존 운영 하네스로 관리한다.

## 보관·실패 처리

산출물은 `.state/ncs-data-builder/versions/<버전>/`에 저장한다.

- `source.xlsx`: 입력 원본 사본(Excel 갱신 버전).
- `delta.json`: 변경 범위·관계 재계산·원문 보관 근거.
- `ncs.db`, `build.json`: 검증된 후보 DB, 건수·해시·상태.
- `api-refresh.json`: API 실행 근거(API 갱신 버전).
- `release.json`, `release/`: 경량 패키지·배포·원격 검증 근거.
- `gold/`: 선택형 Gold NDJSON, 증분 계획, 임베딩 패치, Neo4j 적재·대조 근거.

원본·대용량 DB는 배포 폴더 밖에 남고, Vercel에는 허용된 애플리케이션 코드와 경량 ZIP·manifest만 업로드한다. 패키지 생성 후 파일이 변경되면 배포를 차단한다.
임시 배포 검증에 실패하면 운영 전환을 하지 않는다. 운영 전환 후 최종 검증이 실패한 경우에는 운영이 이미 전환되었을 수 있으므로 `promotion_performed`와 `failed_phase`를 확인하고 Vercel의 이전 배포 복귀 기능을 사용한다. 실패했다고 자동으로 롤백된 것으로 간주하면 안 된다.

동시에 하나의 Builder 작업만 허용한다. 작업 중 창을 닫으면 확인 후 창을 숨기고 안전한 중단 지점에서 작업을 정리한다. 현재 SQL·API 응답·하위 프로세스가 끝나야 중단 지점에 도달할 수 있으며, 그동안 잠금은 유지된다. ④ 배포 중에는 운영 전환과 검증을 백그라운드에서 마무리한다. 비정상 종료 시 실행 중인 Builder 프로세스가 없는지 확인한 후 `.state/ncs-data-builder/operation.lock`을 정리한다. 재생성 가능한 데이터도 자동 삭제하지 않으므로 충분한 디스크 공간과 별도 보관 정책이 필요하다.

배포 흐름: [Vercel CLI 공식 문서](https://vercel.com/docs/cli/deploying-from-cli).

## 갱신 실패 확인

`failed_no_reconcile`은 실패한 갱신 결과를 배포용으로 반영하지 않았다는 결과 코드다. 원인은 해당 버전의 `api-refresh.json`에서 확인한다. Builder는 실패 단계·로컬 오류 분류·API별 실패 대분류를 오류창에 표시한다.

2026-09-09 수정: 기존 DB에 SQLite `dbstat` 진단 가상 테이블이 있을 때 일부 Python SQLite 빌드에서 `no such module: dbstat`이 발생했다. 원천·검토 데이터가 없는 해당 진단 테이블만 검토 상태 검사와 변경 영향 탐색에서 제외한다. 원본 DB나 진단 테이블을 삭제할 필요는 없다. 실행 중이던 Builder는 종료 후 다시 실행해야 수정된 코드가 로드된다.
